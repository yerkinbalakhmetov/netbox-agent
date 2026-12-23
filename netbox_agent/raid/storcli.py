from netbox_agent.raid.base import Raid, RaidController
from netbox_agent.misc import get_vendor, get_mount_points
from netbox_agent.config import config
import subprocess
import logging
import json
import re
import os


# What storcli says (with Status "Success" and no Response Data) when there is
# simply nothing to list, e.g. "No drive found!", "No VD's have been configured."
EMPTY_REPLY = re.compile(
    r"^no (drive|vd|virtual drive|enclosure|configuration)", re.IGNORECASE
)


class StorcliControllerError(Exception):
    pass


def storecli(sub_command):
    command = ["storcli"]
    command.extend(sub_command.split())
    command.append("J")
    p = subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)

    stdout, stderr = p.communicate()
    if stderr:
        mesg = "Failed to execute command '{}':\n{}".format(" ".join(command), stdout)
        raise StorcliControllerError(mesg)

    stdout = stdout.decode("utf-8")
    data = json.loads(stdout)

    controllers = {}
    for c in data["Controllers"]:
        status = c["Command Status"]
        if status["Status"] != "Success":
            continue
        if "Response Data" in c:
            controllers[status["Controller"]] = c["Response Data"]
        elif EMPTY_REPLY.match(str(status.get("Description", "")).strip()):
            # e.g. a MegaRAID in HBA mode with nothing behind it: really empty
            controllers[status["Controller"]] = {}
        else:
            # Success without data and without a known reason: do not treat
            # it as "no disks", that would delete them from NetBox
            raise StorcliControllerError(
                "Unexpected reply to '{}': {}".format(" ".join(command), status)
            )
    if not controllers:
        logging.error("Failed to execute command '{}'. Ignoring data.".format(" ".join(command)))
        return {}
    return controllers


class StorcliController(RaidController):
    def __init__(self, controller_index, data):
        self.data = data
        self.controller_index = controller_index

    def get_product_name(self):
        return self.data["Product Name"]

    def get_manufacturer(self):
        # storcli only ever manages Broadcom/LSI MegaRAID silicon, regardless
        # of server brand (H3C/Supermicro/HPE/Dell all confirmed the same
        # underlying chip this session) - there's no vendor field in storcli's
        # own output to read this from, same pattern as HPRaid hardcoding "HP".
        return "Broadcom"

    def get_serial_number(self):
        return self.data["Serial Number"]

    def get_firmware_version(self):
        return self.data["FW Package Build"]

    def _get_physical_disks(self):
        pds = {}
        cmd = "/c{}/eall/sall show all".format(self.controller_index)
        controllers = storecli(cmd)
        pd_info = controllers.get(self.controller_index, {})
        pd_re = re.compile(r"^Drive (/c\d+/e\d+/s\d+)$")

        for section, attrs in pd_info.items():
            reg = pd_re.search(section)
            if reg is None:
                continue
            pd_name = reg.group(1)
            pd_attr = attrs[0]
            pd_identifier = pd_attr["EID:Slt"]
            size = pd_attr.get("Size", "").strip()
            media_type = pd_attr.get("Med", "").strip()
            pd_details = pd_info["{} - Detailed Information".format(section)]
            pd_dev_attr = pd_details["{} Device attributes".format(section)]
            # SAS/SATA drives report "Model Number", NVMe drives behind a
            # tri-mode controller (e.g. HPE MR416i-a) report "Model" instead.
            model = (pd_dev_attr.get("Model Number") or pd_dev_attr.get("Model") or "").strip()
            pd = {
                "Model": model,
                "Vendor": get_vendor(model),
                "SN": pd_dev_attr.get("SN", "").strip(),
                "Size": size,
                "Type": media_type,
                "Slot": pd_identifier,
                "_src": self.__class__.__name__,
            }
            if config.process_virtual_drives:
                pd.setdefault("custom_fields", {})["pd_identifier"] = pd_name
            pds[pd_identifier] = pd
        return pds

    def _get_virtual_drives_map(self):
        vds = {}
        cmd = "/c{}/vall show all".format(self.controller_index)
        controllers = storecli(cmd)
        vd_info = controllers.get(self.controller_index, {})
        mount_points = get_mount_points()

        for vd_identifier, vd_attrs in vd_info.items():
            if not vd_identifier.startswith("/c{}/v".format(self.controller_index)):
                continue
            volume = vd_identifier.split("/")[-1].lstrip("v")
            vd_attr = vd_attrs[0]
            vd_pd_identifier = "PDs for VD {}".format(volume)
            vd_pds = vd_info[vd_pd_identifier]
            vd_prop_identifier = "VD{} Properties".format(volume)
            vd_properties = vd_info[vd_prop_identifier]
            for pd in vd_pds:
                pd_identifier = pd["EID:Slt"]
                wwn = vd_properties["SCSI NAA Id"]
                wwn_path = "/dev/disk/by-id/wwn-0x{}".format(wwn)
                device = os.path.realpath(wwn_path)
                mp = mount_points.get(device, "n/a")
                vds[pd_identifier] = {
                    "vd_array": vd_identifier,
                    "vd_size": vd_attr["Size"],
                    "vd_consistency": vd_attr["Consist"],
                    "vd_raid_type": vd_attr["TYPE"],
                    "vd_device": device,
                    "mount_point": ", ".join(sorted(mp)),
                }
        return vds

    def get_physical_disks(self):
        # Parses physical disks information
        pds = self._get_physical_disks()

        # Parses virtual drives information and maps them to physical disks
        vds = self._get_virtual_drives_map()
        for pd_identifier, vd in vds.items():
            if pd_identifier not in pds:
                logging.error(
                    "Physical drive {} listed in virtual drive {} not found in drives list".format(
                        pd_identifier, vd["vd_array"]
                    )
                )
                continue
            pds[pd_identifier].setdefault("custom_fields", {}).update(vd)

        return list(pds.values())


class StorcliRaid(Raid):
    def __init__(self):
        self.controllers = []
        controllers = storecli("/call show")
        for controller_id, controller_data in controllers.items():
            self.controllers.append(StorcliController(controller_id, controller_data))

    def get_controllers(self):
        return self.controllers
