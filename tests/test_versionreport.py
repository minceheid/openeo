"""The weekly version report, sent to a small local web server."""
import http.server
import json
import os
import sys
import threading
import time
import types
from unittest import mock

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))

# globalState builds the live config under /home/pi on import; the plugin only needs the name.
sys.modules.setdefault("globalState", mock.MagicMock())

from lib import versionreport as vr  # noqa: E402


@pytest.fixture
def server():
    received = []

    class Handler(http.server.BaseHTTPRequestHandler):
        status = 200

        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            received.append((self.path, body, self.headers["User-Agent"]))
            self.send_response(Handler.status)
            self.end_headers()

        def log_message(self, *args):
            pass

    web = http.server.HTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=web.serve_forever, daemon=True).start()
    yield types.SimpleNamespace(url=f"http://127.0.0.1:{web.server_port}", received=received, handler=Handler)
    web.shutdown()


@pytest.fixture
def state():
    values = {"eo_serial_number": "0000AB12", "app_version": "v0.9.5", "_moduleDict": {}}
    with mock.patch.object(vr, "globalState", types.SimpleNamespace(stateDict=values, configDB=FakeDB())):
        yield values


class FakeDB(dict):
    """The saved settings, by module"""

    def set(self, module, key, value, triggerModuleReonfigure=True):
        self.setdefault(module, {})[key] = value


def poll(plugin):
    """Polls, then waits for any report to finish"""
    before = set(threading.enumerate())
    assert plugin.poll() == 0
    for thread in set(threading.enumerate()) - before:
        thread.join(5)


def test_reports_once_a_week_even_after_restarts_and_updates(server, state):
    settings = {"server": server.url, "agreed": True}
    poll(vr.versionreportClassPlugin(settings))
    assert server.received == [("/api/telemetry", {"version": "v0.9.5"}, "OpenEO")]

    state["app_version"] = "v0.9.6"
    saved = vr.globalState.configDB["versionreport"]["_last_report"]
    assert saved == pytest.approx(time.time(), abs=5)
    week = 7 * 24 * 60 * 60
    poll(vr.versionreportClassPlugin({**settings, "_last_report": saved}))
    poll(vr.versionreportClassPlugin({**settings, "_last_report": saved - week + 60}))
    assert len(server.received) == 1
    poll(vr.versionreportClassPlugin({**settings, "_last_report": saved - week}))
    assert server.received[1][1] == {"version": "v0.9.6"}


def test_tries_again_in_an_hour(server, state):
    server.handler.status = 500
    plugin = vr.versionreportClassPlugin({"server": server.url, "agreed": True})
    poll(plugin)
    poll(plugin)
    assert len(server.received) == 1
    assert plugin.next_try - time.monotonic() == pytest.approx(60 * 60, abs=5)
    server.handler.status = 200
    plugin.next_try = 0
    poll(plugin)
    poll(plugin)
    assert len(server.received) == 2


@pytest.mark.parametrize("change", [
    {"eo_serial_number": ""},
    {"eo_serial_number": None},
    {"_moduleDict": {"cloud": types.SimpleNamespace(connected=True)}},
])
def test_waits_for_the_charger_and_leaves_cloud_chargers_alone(server, state, change):
    normal = dict(state)
    plugin = vr.versionreportClassPlugin({"server": server.url, "agreed": True})
    state.update(change)
    poll(plugin)
    assert server.received == []
    state.update(normal)
    poll(plugin)
    assert len(server.received) == 1


@pytest.mark.parametrize("saved", [
    {},
    {"enabled": True},  # saved for everyone by an earlier development version
    # Settings saved from the web page arrive as text
    {"agreed": "false"},
    {"declined_version": "v0.9.5"},
])
def test_sends_nothing_without_consent(server, state, saved):
    plugin = vr.versionreportClassPlugin({"server": server.url, **saved})
    poll(plugin)
    assert server.received == []
    assert plugin.get_user_settings()[0]["default"] is False


def test_agreeing_starts_reports_even_if_the_module_was_off(server, state):
    plugin = vr.versionreportClassPlugin({"server": server.url, "enabled": False})
    plugin.configure({"server": server.url, "enabled": False, "agreed": "true"})
    assert plugin.get_config("enabled") is True
    poll(plugin)
    assert len(server.received) == 1


def test_asks_until_answered_and_again_after_an_update_if_declined(state):
    def asks(**saved):
        return vr.versionreportClassPlugin(saved).get_config("ask")

    assert asks()
    assert not asks(agreed="true")
    assert not asks(agreed="false", declined_version="v0.9.5")
    state["app_version"] = "v0.9.6"
    assert asks(agreed="false", declined_version="v0.9.5")
    assert not asks(agreed="true", declined_version="v0.9.5")


def test_turning_it_off_in_the_settings_counts_as_declining(state):
    plugin = vr.versionreportClassPlugin({"agreed": "true"})
    plugin.configure({"agreed": "false"})
    assert plugin.get_config("ask") is False
    assert vr.globalState.configDB["versionreport"] == {"declined_version": "v0.9.5"}


@pytest.mark.parametrize("cloud, asks", [
    ({"enabled": 1, "authtoken": "abcde"}, False),
    ({"enabled": "true", "authtoken": "abcde"}, False),
    ({"enabled": 0, "authtoken": "abcde"}, True),
    ({"enabled": 1, "authtoken": ""}, True),
])
def test_does_not_ask_cloud_users(state, cloud, asks):
    vr.globalState.configDB["cloud"] = cloud
    assert vr.versionreportClassPlugin({}).get_config("ask") is asks
