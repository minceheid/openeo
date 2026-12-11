"""Find the Raspberry Pi's Wi-Fi interfaces and decide which one joins the owner's network.

The onboard radio (SDIO on every Pi with Wi-Fi) always hosts the setup portal's access
point. When a USB Wi-Fi adapter is plugged in it becomes the client, the charger's link
to the owner's network; without one, the onboard radio does both jobs, as it always has.

Interface names are not a reliable guide: with kernel naming (the Raspberry Pi OS default)
the onboard radio is usually wlan0 and a USB adapter wlan1, but the order depends on which
driver probes first. So each interface is classified by the bus its device sits on.

Run as a script, it prints one interface name for the shell scripts:
    wifi_interfaces.py onboard|usb|client
"""

import os
import sys
from dataclasses import dataclass

SYSFS_NET = "/sys/class/net"
# The access point's virtual interface on the onboard radio. Deliberately not wlanN, so it
# can never clash with the name the kernel gives a USB adapter
AP_INTERFACE = "uap0"
# Used when sysfs shows no Wi-Fi interface at all (or isn't readable)
DEFAULT_INTERFACE = "wlan0"


@dataclass(frozen=True)
class WifiInterface:
    name: str
    phy: str
    usb: bool


def _read(path):
    try:
        with open(path) as f:
            return f.read().strip()
    except OSError:
        return ""


def list_interfaces(sysfs=None):
    """Wi-Fi interfaces sorted by name, leaving out the portal's own access point."""
    sysfs = sysfs or SYSFS_NET
    try:
        names = sorted(os.listdir(sysfs))
    except OSError:
        return []
    found = []
    for name in names:
        base = os.path.join(sysfs, name)
        phy_link = os.path.join(base, "phy80211")
        if name == AP_INTERFACE or not os.path.exists(phy_link):
            continue    # not Wi-Fi, or the access point
        phy = _read(os.path.join(phy_link, "name")) or os.path.basename(os.path.realpath(phy_link))
        # e.g. .../usb1/1-1/1-1:1.0 for an adapter, .../mmc_host/mmc1/mmc1:0001/mmc1:0001:1 onboard
        device = os.path.realpath(os.path.join(base, "device"))
        usb = "/usb" in device
        found.append(WifiInterface(name, phy, usb))
    return found


def _first_per_phy(interfaces):
    """One interface per radio: the first by name, so any extra virtual interface is skipped."""
    seen, out = set(), []
    for iface in interfaces:
        if iface.phy not in seen:
            seen.add(iface.phy)
            out.append(iface)
    return out


def onboard_interface(interfaces):
    """The onboard radio's interface, or None if there isn't one (a Pi without Wi-Fi)."""
    return next((i.name for i in _first_per_phy(interfaces) if not i.usb), None)


def usb_interface(interfaces):
    """The first USB adapter's interface, or None when none is plugged in."""
    return next((i.name for i in _first_per_phy(interfaces) if i.usb), None)


def client_interface(interfaces):
    """The interface that should join the owner's network: a USB adapter if one is plugged in."""
    return usb_interface(interfaces) or onboard_interface(interfaces) or DEFAULT_INTERFACE


def is_usb(interfaces, name):
    return any(i.name == name and i.usb for i in interfaces)


def default_route_interface(proc_route="/proc/net/route"):
    """The interface carrying the IPv4 default route (lowest metric), or None. This is the
    charger's link to the owner's network, whether Wi-Fi or a cable."""
    try:
        with open(proc_route) as f:
            rows = f.read().splitlines()[1:]
    except OSError:
        return None
    best = None
    for row in rows:
        fields = row.split()
        if len(fields) < 8 or fields[1] != "00000000" or fields[7] != "00000000":
            continue
        try:
            flags, metric = int(fields[3], 16), int(fields[6])
        except ValueError:
            continue
        if flags & 0x1 and (best is None or metric < best[0]):    # RTF_UP
            best = (metric, fields[0])
    return best[1] if best else None


def link_kind(name, sysfs=None):
    """How an interface connects: "usb_wifi", "wifi" (onboard) or "wired"."""
    sysfs = sysfs or SYSFS_NET
    base = os.path.join(sysfs, name)
    if not os.path.exists(os.path.join(base, "phy80211")):
        return "wired"
    return "usb_wifi" if "/usb" in os.path.realpath(os.path.join(base, "device")) else "wifi"


def main(argv):
    choices = {"onboard": onboard_interface, "usb": usb_interface, "client": client_interface}
    if len(argv) != 2 or argv[1] not in choices:
        print(f"usage: {argv[0]} {'|'.join(choices)}", file=sys.stderr)
        return 2
    name = choices[argv[1]](list_interfaces())
    if argv[1] == "onboard" and not name:
        # No onboard radio (a Pi without Wi-Fi): host the access point wherever the client is
        name = client_interface(list_interfaces())
    if not name:
        return 1
    print(name)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
