"""The daily version report, sent to a small local web server."""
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
    with mock.patch.object(vr, "globalState", types.SimpleNamespace(stateDict=values)):
        yield values


def poll(plugin):
    """Polls, then waits for any report to finish"""
    before = set(threading.enumerate())
    assert plugin.poll() == 0
    for thread in set(threading.enumerate()) - before:
        thread.join(5)


def test_reports_once_a_day(server, state):
    plugin = vr.versionreportClassPlugin({"server": server.url})
    poll(plugin)
    poll(plugin)
    assert server.received == [("/api/telemetry/0000AB12", {"version": "v0.9.5"}, "OpenEO")]
    assert plugin.next_report - time.monotonic() == pytest.approx(24 * 60 * 60, abs=5)
    plugin.next_report = 0
    poll(plugin)
    assert len(server.received) == 2


def test_tries_again_in_an_hour(server, state):
    server.handler.status = 500
    plugin = vr.versionreportClassPlugin({"server": server.url})
    poll(plugin)
    assert plugin.next_report - time.monotonic() == pytest.approx(60 * 60, abs=5)


@pytest.mark.parametrize("change", [
    {"eo_serial_number": ""},
    {"eo_serial_number": None},
    {"_moduleDict": {"cloud": types.SimpleNamespace(connected=True)}},
])
def test_waits_for_the_charger_id_and_leaves_cloud_chargers_alone(server, state, change):
    normal = dict(state)
    plugin = vr.versionreportClassPlugin({"server": server.url})
    state.update(change)
    poll(plugin)
    assert server.received == []
    state.update(normal)
    poll(plugin)
    assert len(server.received) == 1


def test_on_by_default_with_an_off_switch():
    assert vr.versionreportClassPlugin({}).get_config("enabled") is True
    # Settings saved from the web page arrive as text or numbers
    for off in (False, "False", "false", 0):
        assert vr.versionreportClassPlugin({"enabled": off}).get_user_settings()[0]["default"] is False
