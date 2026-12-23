"""
Drives that the OS cannot see (e.g. M.2 members of a hardware RAID1 behind a
Marvell controller) are only known to the BMC. Ask its Redfish service for
them. Everything here is read-only and talks to the BMC, never to the disks.
"""

import logging

import requests

from netbox_agent.config import config
from netbox_agent.ipmi import IPMI
from netbox_agent.misc import get_vendor

TIMEOUT = 15


class RedfishError(Exception):
    pass


def _opt(name):
    section = getattr(config, "redfish", None)
    return getattr(section, name, None) if section else None


def enabled():
    return bool(_opt("user") and _opt("password"))


def _host():
    host = _opt("host")
    if host:
        return host
    ips = IPMI().parse().get("ip") or []
    if not ips:
        raise RedfishError("BMC address is unknown: set redfish.host or enable IPMI")
    return ips[0].split("/")[0]


def _drive_to_disk(drive):
    serial = (drive.get("SerialNumber") or "").strip()
    if not serial:
        return None
    model = (drive.get("Model") or "").strip()
    manufacturer = (drive.get("Manufacturer") or "").strip()
    capacity = drive.get("CapacityBytes")
    size = round(int(capacity) / 1073741824, 1) if capacity else 0
    location = (drive.get("Location") or [{}])[0].get("Info")
    kind = " ".join(x for x in (drive.get("MediaType"), drive.get("Protocol")) if x)
    return {
        "name": "",
        "Size": "{} GB".format(size),
        "logicalname": None,
        "description": kind,
        "SN": serial,
        "Model": model or drive.get("Name") or "Unknown",
        "Type": kind or "Disk",
        "Vendor": get_vendor(manufacturer) if manufacturer else get_vendor(model),
        "Slot": location,
        "_src": "Redfish",
    }


def get_drives():
    host = _host()
    base = "https://{}".format(host)
    verify = bool(_opt("ssl_verify"))
    if not verify:
        requests.packages.urllib3.disable_warnings()
    session = requests.Session()
    session.auth = (_opt("user"), _opt("password"))
    session.verify = verify

    def get(path):
        try:
            r = session.get(base + path, timeout=TIMEOUT)
            r.raise_for_status()
            return r.json()
        except (requests.RequestException, ValueError) as e:
            raise RedfishError("GET {}{} failed: {}".format(host, path, e))

    disks = []
    for chassis in get("/redfish/v1/Chassis").get("Members", []):
        doc = get(chassis["@odata.id"])
        link = (doc.get("Drives") or {}).get("@odata.id")
        if not link:
            continue
        for member in get(link).get("Members", []):
            disk = _drive_to_disk(get(member["@odata.id"]))
            if disk:
                disks.append(disk)
    return disks
