"""USB Wi-Fi adapter support: detection, the watchdog's interface rules and the portal's binding."""

import json
import os

import pytest

import wifi_interfaces as wi
import wifi_pinning as wp
import openeo_wifi_watchdog as wd
import portal
from conftest import FakeRunner, ok, fail
from lib import logviewer

real = wi.list_interfaces

MMC = "devices/platform/soc/3f300000.mmcnr/mmc_host/mmc1/mmc1:0001/mmc1:0001:1"
USB = "devices/platform/soc/3f980000.usb/usb1/1-1/1-1.3/1-1.3:1.0"


def make_sysfs(root, ifaces):
    """ifaces: {name: (bus_path or None, phy or None)}. Builds /sys/class/net-like symlinks."""
    net = root / "class" / "net"
    net.mkdir(parents=True)
    for name, (bus, phy) in ifaces.items():
        d = net / name
        d.mkdir()
        if bus:
            dev = root / bus
            dev.mkdir(parents=True, exist_ok=True)
            os.symlink(dev, d / "device")
            if phy:
                p = dev / "ieee80211" / phy
                p.mkdir(parents=True, exist_ok=True)
                (p / "name").write_text(phy + "\n")
                os.symlink(p, d / "phy80211")
    return str(net)


@pytest.fixture
def pi_with_usb(tmp_path):
    return make_sysfs(tmp_path, {"wlan0": (MMC, "phy0"), "wlan1": (USB, "phy1"),
                                 "uap0": (MMC, "phy0"), "eth0": ("devices/eth", None), "lo": (None, None)})


# =========================
# Detection
# =========================

def test_detects_onboard_and_usb_and_skips_ap_and_wired(pi_with_usb):
    ifaces = wi.list_interfaces(pi_with_usb)
    assert [(i.name, i.phy, i.usb) for i in ifaces] == [("wlan0", "phy0", False), ("wlan1", "phy1", True)]
    assert wi.onboard_interface(ifaces) == "wlan0"
    assert wi.usb_interface(ifaces) == "wlan1"
    assert wi.client_interface(ifaces) == "wlan1"
    assert wi.is_usb(ifaces, "wlan1") and not wi.is_usb(ifaces, "wlan0")


def test_classifies_by_bus_not_name(tmp_path):
    """The USB adapter probed first and took wlan0."""
    ifaces = wi.list_interfaces(make_sysfs(tmp_path, {"wlan0": (USB, "phy1"), "wlan1": (MMC, "phy0")}))
    assert wi.onboard_interface(ifaces) == "wlan1"
    assert wi.client_interface(ifaces) == "wlan0"


def test_no_usb_adapter_keeps_onboard_as_client(tmp_path):
    ifaces = wi.list_interfaces(make_sysfs(tmp_path, {"wlan0": (MMC, "phy0")}))
    assert wi.usb_interface(ifaces) is None
    assert wi.client_interface(ifaces) == "wlan0"


def test_extra_virtual_interface_on_a_radio_is_ignored(tmp_path):
    ifaces = wi.list_interfaces(make_sysfs(tmp_path, {"wlan0": (MMC, "phy0"), "wlan9": (MMC, "phy0")}))
    assert wi.onboard_interface(ifaces) == "wlan0" and wi.usb_interface(ifaces) is None


def test_missing_sysfs_falls_back_to_wlan0(tmp_path):
    ifaces = wi.list_interfaces(str(tmp_path / "nope"))
    assert ifaces == [] and wi.client_interface(ifaces) == "wlan0"


def test_cli(pi_with_usb, monkeypatch, capsys):
    monkeypatch.setattr(wi, "SYSFS_NET", pi_with_usb)
    assert wi.main(["x", "onboard"]) == 0 and capsys.readouterr().out == "wlan0\n"
    assert wi.main(["x", "usb"]) == 0 and capsys.readouterr().out == "wlan1\n"
    assert wi.main(["x", "bogus"]) == 2


def test_cli_without_usb(tmp_path, monkeypatch, capsys):
    sysfs = make_sysfs(tmp_path, {"wlan0": (MMC, "phy0")})
    monkeypatch.setattr(wi, "list_interfaces", lambda sysfs_=None: real(sysfs))
    assert wi.main(["x", "usb"]) == 1 and capsys.readouterr().out == ""
    assert wi.main(["x", "client"]) == 0 and capsys.readouterr().out == "wlan0\n"


def test_cli_without_onboard_radio_hosts_ap_on_the_client(tmp_path, monkeypatch, capsys):
    sysfs = make_sysfs(tmp_path, {"wlan0": (USB, "phy0")})
    monkeypatch.setattr(wi, "list_interfaces", lambda sysfs_=None: real(sysfs))
    assert wi.main(["x", "onboard"]) == 0 and capsys.readouterr().out == "wlan0\n"


# =========================
# Per-interface helpers in wifi_pinning
# =========================

def test_helpers_use_the_given_interface():
    run = FakeRunner([])
    wp.link_state(run, "wlan1")
    wp.health_check(run, "wlan1")
    wp.station_info(run, "wlan1")
    wp.scan_samples(run, lambda s: None, "wlan1")
    assert all("wlan0" not in c for c in run.calls)
    assert ["iw", "dev", "wlan1", "link"] in run.calls


def test_drops_counted_only_on_the_client_interface():
    lines = [json.dumps({"__CURSOR": f"c{i}", "__MONOTONIC_TIMESTAMP": str(i * 10**6), "MESSAGE": m})
             for i, m in enumerate(["wlan0: CTRL-EVENT-DISCONNECTED bssid=02:ec:da:fd:20:a6 reason=3",
                                    "wlan1: CTRL-EVENT-DISCONNECTED bssid=02:ec:da:fd:20:a7 reason=3",
                                    "uap0: CTRL-EVENT-DISCONNECTED bssid=02:ec:da:fd:20:a8 reason=3"])]
    events, _ = wp.parse_wpa_journal("\n".join(lines), iface="wlan1")
    assert [e.bssid for e in events] == ["02:EC:DA:FD:20:A7"]


def test_profile_interface_round_trip():
    run = FakeRunner([(("nmcli", "-g", "connection.interface-name"), ok("wlan1\n"))])
    assert wp.profile_interface(run) == "wlan1"
    assert wp.set_profile_interface(run, "wlan0")
    assert run.calls[-1] == ["nmcli", "connection", "modify", "custom-wifi", "connection.interface-name", "wlan0"]
    assert wp.profile_interface(FakeRunner([(("nmcli",), fail(10))])) == ""


# =========================
# decide_interface()
# =========================

def di(state, now, bound, usb="wlan1", onboard="wlan0", up=True, present=None, profile=True, lock_age=None):
    if present is None:
        present = {n for n in (usb, onboard) if n}
    return wd.decide_interface(state, now, bound=bound, present=present, usb=usb, onboard=onboard,
                               link_up=up, profile_exists=profile, lock_age=lock_age)


def test_moves_to_usb_once_it_has_settled():
    s = wd.default_state()
    target, _, s = di(s, 0, "wlan0")
    assert target is None and s["usb_since"] == 0
    target, reason, s = di(s, 59, "wlan0")
    assert target is None
    target, reason, s = di(s, 60, "wlan0")
    assert (target, reason) == ("wlan1", "usb_attached")


def test_unplugged_usb_falls_back_to_onboard_at_once():
    target, reason, s = di(wd.default_state() | {"usb_since": 0}, 100, "wlan1", usb=None)
    assert (target, reason) == ("wlan0", "missing") and s["usb_since"] is None


def test_replugged_usb_restarts_the_settle_time():
    s = wd.default_state()
    _, _, s = di(s, 0, "wlan0")
    _, _, s = di(s, 30, "wlan0", usb=None)
    _, _, s = di(s, 60, "wlan0")
    assert s["usb_since"] == 60 and di(s, 90, "wlan0")[0] is None


def test_unbound_profile_is_bound_to_usb():
    assert di(wd.default_state(), 0, "")[:2] == ("wlan1", "missing")


def test_usb_that_cannot_hold_a_link_gives_way_to_onboard():
    s = wd.default_state() | {"down_since": 0}
    assert di(s, wp.USB_GIVEUP_AFTER - 1, "wlan1", up=False)[0] is None
    target, reason, s = di(s, wp.USB_GIVEUP_AFTER, "wlan1", up=False)
    assert (target, reason) == ("wlan0", "usb_down") and s["usb_failed"]
    # and stays on onboard for the rest of the boot
    assert di(s | {"usb_since": 0}, 10_000, "wlan0")[0] is None


def test_no_onboard_radio_never_gives_up_on_usb():
    s = wd.default_state() | {"down_since": 0}
    assert di(s, 10_000, "wlan1", onboard=None, up=False)[0] is None


def test_no_usb_and_bound_to_onboard_is_left_alone():
    assert di(wd.default_state(), 0, "wlan0", usb=None)[0] is None


def test_interface_rules_stand_down_for_setup_and_unconfigured():
    s = wd.default_state()
    assert di(s, 0, "", lock_age=10) == (None, None, s)
    assert di(s, 0, "", profile=False) == (None, None, s)


def test_no_interfaces_found_does_nothing():
    assert di(wd.default_state(), 0, "wlan0", usb=None, onboard=None, present=set())[0] is None


# =========================
# run_once with a USB adapter
# =========================

UP = (("nmcli", "-g", "GENERAL.STATE,GENERAL.CONNECTION"), ok("100 (connected)\ncustom-wifi\n"))
NOPIN = (("nmcli", "-g", "802-11-wireless.bssid"), ok("\n"))


def bound_to(name):
    return (("nmcli", "-g", "connection.interface-name"), ok(name + "\n"))


@pytest.fixture
def wd_paths(tmp_path, monkeypatch):
    monkeypatch.setattr(wd.wp, "STATUS_FILE", str(tmp_path / "status.json"))
    monkeypatch.setattr(wd.wp, "PIN_MARKER", str(tmp_path / "pinning.json"))
    return tmp_path / "s.json", tmp_path / "lock", tmp_path / "status.json"


def test_run_once_moves_profile_to_usb(wd_paths, pi_with_usb):
    st, lock, sp = wd_paths
    run = FakeRunner([UP, NOPIN, bound_to("wlan0")])
    assert wd.run_once(run, 0, 1e9, st, lock, sysfs=pi_with_usb) == []
    lines = wd.run_once(run, 60, 1e9 + 60, st, lock, sysfs=pi_with_usb)
    assert lines == ["IFACE from=wlan0 to=wlan1 usb=yes reason=usb_attached rc=0"]
    assert ["nmcli", "connection", "modify", "custom-wifi", "connection.interface-name", "wlan1"] in run.calls
    assert any(c[:3] == ["nmcli", "connection", "up"] for c in run.calls)
    status = json.loads(sp.read_text())
    assert status["interface"] == "wlan1" and status["usb"] is True
    assert wd.load_state(st)["last_reconnect"] == 60


def test_run_once_watches_the_bound_usb_interface(wd_paths, pi_with_usb):
    st, lock, sp = wd_paths
    run = FakeRunner([UP, NOPIN, bound_to("wlan1")])
    assert wd.run_once(run, 0, 1e9, st, lock, sysfs=pi_with_usb) == []
    assert ["nmcli", "-g", "GENERAL.STATE,GENERAL.CONNECTION", "device", "show", "wlan1"] in run.calls
    assert ["iw", "dev", "wlan1", "link"] in run.calls
    assert not any("wlan0" in c for c in run.calls)


def test_run_once_usb_refuses_connection_goes_back_to_onboard(wd_paths, pi_with_usb):
    st, lock, _ = wd_paths
    run = FakeRunner([UP, NOPIN, bound_to("wlan0"), (("nmcli", "connection", "up"), [fail(4), ok()])])
    wd.run_once(run, 0, 1e9, st, lock, sysfs=pi_with_usb)
    lines = wd.run_once(run, 60, 1e9 + 60, st, lock, sysfs=pi_with_usb)
    assert lines == ["IFACE from=wlan0 to=wlan1 usb=yes reason=usb_attached rc=4",
                     "IFACE from=wlan1 to=wlan0 usb=no reason=usb_failed rc=0"]
    assert wd.load_state(st)["usb_failed"] is True


def test_run_once_unplugged_usb_rebinds_to_onboard(wd_paths, tmp_path):
    st, lock, sp = wd_paths
    sysfs = make_sysfs(tmp_path / "sys", {"wlan0": (MMC, "phy0")})
    run = FakeRunner([UP, NOPIN, bound_to("wlan1")])
    lines = wd.run_once(run, 0, 1e9, st, lock, sysfs=sysfs)
    assert lines == ["IFACE from=wlan1 to=wlan0 usb=no reason=missing rc=0"]
    status = json.loads(sp.read_text())
    assert status["interface"] == "wlan0" and status["usb"] is False


def test_run_once_rebind_respects_setup_lock(wd_paths, pi_with_usb):
    st, lock, _ = wd_paths
    lock.touch()
    run = FakeRunner([UP, NOPIN, bound_to("wlan0")])
    wd.run_once(run, 0, 1e9, st, lock, sysfs=pi_with_usb)
    assert wd.run_once(run, 60, 1e9, st, lock, sysfs=pi_with_usb) == []
    assert not any("connection.interface-name" in c and "modify" in c for c in run.calls)


# =========================
# Portal setup
# =========================

def test_setup_binds_profile_to_usb_adapter(monkeypatch, capsys):
    seen = {}

    def choose(run, ssid, sleep=None, exclude=None, iface=None):
        seen["scan"] = iface
        return wp.Selection(reason="single")

    monkeypatch.setattr(portal.wifi_pinning, "choose_pin", choose)
    run = FakeRunner([])
    ok_, _, _, _ = portal.setup_wifi_connection("Home", "password1", run=run, sleep=lambda s: None,
                                                interface=("wlan1", True))
    assert ok_
    add = next(c for c in run.calls if c[:3] == ["nmcli", "connection", "add"])
    assert add[add.index("ifname") + 1] == "wlan1"
    assert seen["scan"] == "wlan1"
    assert "IFACE iface=wlan1 usb=yes source=setup" in capsys.readouterr().out


def test_setup_detects_usb_adapter(monkeypatch, pi_with_usb):
    monkeypatch.setattr(portal.wifi_interfaces, "list_interfaces", lambda: real(pi_with_usb))
    monkeypatch.setattr(portal.wifi_pinning, "choose_pin", lambda *a, **k: wp.Selection(reason="single"))
    run = FakeRunner([])
    portal.setup_wifi_connection("Home", "password1", run=run, sleep=lambda s: None)
    add = next(c for c in run.calls if c[:3] == ["nmcli", "connection", "add"])
    assert add[add.index("ifname") + 1] == "wlan1"


def test_setup_without_usb_uses_onboard(monkeypatch, tmp_path):
    sysfs = make_sysfs(tmp_path, {"wlan0": (MMC, "phy0")})
    monkeypatch.setattr(portal.wifi_interfaces, "list_interfaces", lambda: real(sysfs))
    monkeypatch.setattr(portal.wifi_pinning, "choose_pin", lambda *a, **k: wp.Selection(reason="single"))
    run = FakeRunner([])
    portal.setup_wifi_connection("Home", "password1", run=run, sleep=lambda s: None)
    add = next(c for c in run.calls if c[:3] == ["nmcli", "connection", "add"])
    assert add[add.index("ifname") + 1] == "wlan0"


def test_get_wifi_scans_and_reports_the_client_interface(monkeypatch, pi_with_usb):
    monkeypatch.setattr(portal.wifi_interfaces, "list_interfaces", lambda: real(pi_with_usb))
    monkeypatch.setattr(portal.wifi_interfaces, "default_route_interface", lambda: "wlan1")
    monkeypatch.setattr(portal.wifi_interfaces, "SYSFS_NET", pi_with_usb)
    seen = {}
    monkeypatch.setattr(portal, "get_wifi_data", lambda iface: seen.setdefault("scan", iface) and {"SSID": []})
    monkeypatch.setattr(portal, "can_access_internet", lambda: False)
    monkeypatch.setattr(portal, "get_ssh_public_key", lambda: "")
    monkeypatch.setattr(portal, "get_ip_address", lambda ifname: seen.setdefault("ip", ifname))
    monkeypatch.setattr(portal.wifi_pinning, "get_pin", lambda run: "")
    data = portal.api_get_wifi({})
    assert seen == {"scan": "wlan1", "ip": "wlan1"}
    assert data["INTERFACE"] == "wlan1" and data["USB"] is True


# =========================
# Log viewer
# =========================

PFX = "2026-10-31T15:30:57+0000 openeo-test"


def test_log_viewer_shows_usb_events_and_rebinds():
    assert logviewer.is_wifi_event(PFX + " openeo-wifi-watchdog[1]: IFACE from=wlan0 to=wlan1 usb=yes reason=usb_attached rc=0")
    assert logviewer.is_wifi_event(PFX + " wpa_supplicant[1]: wlan1: CTRL-EVENT-DISCONNECTED bssid=02:ec:da:fd:20:a6 reason=3")
    assert not logviewer.is_wifi_event(PFX + " wpa_supplicant[1]: uap0: CTRL-EVENT-DISCONNECTED bssid=02:ec:da:fd:20:a6")


# =========================
# The link the portal reports (wired chargers showed "(null)")
# =========================

ROUTE_HDR = "Iface\tDestination\tGateway \tFlags\tRefCnt\tUse\tMetric\tMask\t\tMTU\tWindow\tIRTT\n"


def route_file(tmp_path, *rows):
    p = tmp_path / "route"
    p.write_text(ROUTE_HDR + "".join(f"{i}\t{d}\t017BA8C0\t{f}\t0\t0\t{m}\t{mask}\t0\t0\t0\n"
                                     for i, d, f, m, mask in rows))
    return str(p)


def test_default_route_picks_lowest_metric(tmp_path):
    p = route_file(tmp_path, ("wlan0", "00000000", "0003", 600, "00000000"),
                   ("eth0", "00000000", "0003", 100, "00000000"),
                   ("eth0", "007BA8C0", "0001", 100, "00FFFFFF"))
    assert wi.default_route_interface(p) == "eth0"


def test_default_route_none_when_missing(tmp_path):
    assert wi.default_route_interface(route_file(tmp_path, ("uap0", "0004A8C0", "0001", 0, "00FFFFFF"))) is None
    assert wi.default_route_interface(str(tmp_path / "nope")) is None


def test_link_kind(pi_with_usb):
    assert wi.link_kind("wlan0", pi_with_usb) == "wifi"
    assert wi.link_kind("wlan1", pi_with_usb) == "usb_wifi"
    assert wi.link_kind("eth0", pi_with_usb) == "wired"


def get_wifi(monkeypatch, sysfs, route, ips):
    monkeypatch.setattr(portal.wifi_interfaces, "list_interfaces", lambda: real(sysfs))
    monkeypatch.setattr(portal.wifi_interfaces, "default_route_interface", lambda: route)
    monkeypatch.setattr(portal.wifi_interfaces, "SYSFS_NET", sysfs)
    monkeypatch.setattr(portal, "get_wifi_data", lambda iface: {"SSID": []})
    monkeypatch.setattr(portal, "can_access_internet", lambda: True)
    monkeypatch.setattr(portal, "get_ssh_public_key", lambda: "")
    monkeypatch.setattr(portal, "get_ip_address", lambda ifname: ips.get(ifname))
    monkeypatch.setattr(portal.wifi_pinning, "get_pin", lambda run: "")
    return portal.api_get_wifi({})


def test_wired_charger_reports_its_wired_address(monkeypatch, tmp_path):
    sysfs = make_sysfs(tmp_path, {"wlan0": (MMC, "phy0"), "eth0": ("devices/usb1/1-1/1-1.1/eth", None)})
    data = get_wifi(monkeypatch, sysfs, "eth0", {"eth0": "192.168.1.20"})
    assert (data["IP"], data["INTERFACE"], data["LINK"], data["USB"]) == ("192.168.1.20", "eth0", "wired", False)


def test_usb_wifi_charger_reports_the_adapter(monkeypatch, pi_with_usb):
    data = get_wifi(monkeypatch, pi_with_usb, "wlan1", {"wlan1": "192.168.1.51"})
    assert (data["IP"], data["LINK"], data["USB"]) == ("192.168.1.51", "usb_wifi", True)


def test_no_default_route_falls_back_to_the_wifi_client(monkeypatch, pi_with_usb):
    data = get_wifi(monkeypatch, pi_with_usb, None, {})
    assert (data["IP"], data["INTERFACE"], data["LINK"]) == (None, "wlan1", "usb_wifi")
