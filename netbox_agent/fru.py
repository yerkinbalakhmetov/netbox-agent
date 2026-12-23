"""
Serial number of a PCIe card that its own CLI does not report: the BMC keeps
a FRU record per PCIe slot ("PCIe2"), readable in-band with ipmitool, and
dmidecode tells which slot a PCI address sits in.
"""

import logging
import re
import subprocess


def _run(cmd):
    try:
        return subprocess.run(
            cmd,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            timeout=60,
            encoding="utf8",
            errors="replace",
        ).stdout
    except (OSError, subprocess.TimeoutExpired):
        return ""


def slot_number(pci_address):
    """Slot number whose Bus Address is `pci_address`, from `dmidecode -t slot`."""
    wanted = pci_address.lower()
    for block in _run(["dmidecode", "-t", "slot"]).split("\n\n"):
        designation = re.search(r"Designation:\s*Slot\s+(\d+)", block)
        bus = re.search(r"Bus Address:\s*(\S+)", block)
        if designation and bus and bus.group(1).lower() == wanted:
            return designation.group(1)
    return None


def pcie_slot_serial(slot):
    """Board Serial of the FRU entry for PCIe slot `slot`, from `ipmitool fru`."""
    current = None
    for line in _run(["ipmitool", "fru"]).splitlines():
        header = re.match(r"\s*FRU Device Description\s*:\s*(\S+)", line)
        if header:
            current = header.group(1)
            continue
        if current == "PCIe{}".format(slot):
            serial = re.match(r"\s*Board Serial\s*:\s*(\S+)", line)
            if serial:
                return serial.group(1)
    return None


def card_serial(pci_address):
    slot = slot_number(pci_address)
    if slot is None:
        logging.warning("No PCIe slot found for %s in dmidecode", pci_address)
        return None
    serial = pcie_slot_serial(slot)
    if serial is None:
        logging.warning("No FRU serial for PCIe slot %s (%s)", slot, pci_address)
    return serial
