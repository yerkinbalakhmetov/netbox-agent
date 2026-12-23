"""
Marvell 88SE92xx hardware RAID (H3C RAID-MARVELL-M.2). The OS only sees the
logical volume ("MARVELL Raid VD"); the member drives are known to the
controller and are listed by its `mvcli`.

mvcli is interactive when started without arguments and keeps printing its
prompt forever once stdin hits EOF, so it is always run with arguments, with
stdin closed and with a timeout.
"""

import logging
import re
import subprocess

from netbox_agent.fru import card_serial
from netbox_agent.misc import get_vendor
from netbox_agent.raid.base import Raid, RaidController

TIMEOUT = 60


class MarvellControllerError(Exception):
    pass


def mvcli(*args):
    cmd = ["mvcli"] + list(args)
    try:
        p = subprocess.run(
            cmd,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            timeout=TIMEOUT,
            encoding="utf8",
            errors="replace",
        )
    except (OSError, subprocess.TimeoutExpired) as e:
        raise MarvellControllerError("Failed to execute '{}': {}".format(" ".join(cmd), e))
    return p.stdout


def parse_blocks(text, first_key):
    """Split mvcli output into one dict per entry, an entry starts at first_key."""
    blocks = []
    current = None
    for line in text.splitlines():
        if ":" not in line:
            continue
        key, _, value = line.partition(":")
        key = key.strip()
        value = value.strip()
        if key == first_key:
            current = {}
            blocks.append(current)
        if current is not None and key:
            current[key] = value
    return blocks


class MarvellController(RaidController):
    def __init__(self, adapter_id, hba):
        self.adapter_id = adapter_id
        self.hba = hba

    def get_product_name(self):
        product = self.hba.get("Product", "")
        if product.lower() == "1b4b-9230":
            return "Marvell 88SE9230 (RAID-MARVELL-M.2)"
        return "Marvell {}".format(product).strip()

    def get_manufacturer(self):
        return "Marvell"

    def _pci_address(self):
        out = subprocess.getoutput("lspci -D -d 1b4b: 2>/dev/null")
        for line in out.splitlines():
            if "raid" in line.lower() or "sata" in line.lower():
                return line.split()[0]
        return None

    def get_serial_number(self):
        # mvcli does not report the card's own serial. The BMC has it in the
        # FRU record of the card's PCIe slot; a stand-in like the PCI address
        # would hide a replaced card, so it is only used (with a warning)
        # when the real serial cannot be found.
        if getattr(self, "_serial", None):
            return self._serial
        for key in ("Serial", "Serial number", "Serial Number"):
            if self.hba.get(key):
                self._serial = self.hba[key]
                return self._serial
        address = self._pci_address()
        serial = card_serial(address) if address else None
        if not serial:
            logging.warning("Serial of the Marvell RAID card is unknown, using its PCI address")
            serial = "PCI {}".format(address)
        self._serial = serial
        return serial

    def get_firmware_version(self):
        for key, value in self.hba.items():
            if "firmware" in key.lower():
                return value
        return ""

    def get_physical_disks(self):
        from netbox_agent.config import config

        disks = []
        out = mvcli("info", "-o", "pd")
        for pd in parse_blocks(out, "Adapter"):
            if pd.get("Adapter") != str(self.adapter_id) or not pd.get("Serial"):
                continue
            size = re.match(r"(\d+)\s*K", pd.get("Size", ""))
            gb = round(int(size.group(1)) * 1024 / 1073741824, 1) if size else 0
            port = re.search(r"(\d+)", pd.get("Linked at", ""))
            slot = "Port {}".format(port.group(1)) if port else pd.get("PD ID")
            model = pd.get("model", "")
            disk = {
                "Model": model,
                "Vendor": get_vendor(model),
                "SN": pd["Serial"],
                "Size": "{} GB".format(gb),
                "Type": "SSD" if "ssd" in pd.get("SSD Type", "").lower() else "HDD",
                "Slot": slot,
                "_src": self.__class__.__name__,
            }
            if config.process_virtual_drives:
                disk.setdefault("custom_fields", {})["pd_identifier"] = "{}:{}".format(
                    self.adapter_id, pd.get("PD ID")
                )
            disks.append(disk)
        return disks


class MarvellRaid(Raid):
    def __init__(self):
        self.controllers = []
        try:
            out = mvcli("info", "-o", "hba")
        except MarvellControllerError as e:
            logging.warning("%s", e)
            return
        for hba in parse_blocks(out, "Adapter ID"):
            self.controllers.append(MarvellController(hba["Adapter ID"], hba))

    def get_controllers(self):
        return self.controllers
