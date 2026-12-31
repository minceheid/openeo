#################################################################################
"""
OpenEO Module: Version Report
Once a day, tells openeo.uk this charger's ID and OpenEO version, so that the project knows
how many chargers use each version. Nothing else is sent. It can be turned off in the settings,
and does nothing while the charger is connected to OpenEO Cloud, which knows the version anyway.

"""
#################################################################################

import json, logging, threading, time
from urllib.request import Request, urlopen

import globalState
from lib.PluginSuperClass import PluginSuperClass

# logging for use in this module
_LOGGER = logging.getLogger(__name__)

#################################################################################
class versionreportClassPlugin(PluginSuperClass):
    PRETTY_NAME = "Version Reporting"
    CORE_PLUGIN = True  # Has its own on/off setting below, which says what is sent
    pluginParamSpec={   "enabled":      {"type": "bool","default": True},
                        "server":       {"type": "str","default":"https://openeo.uk"},
                    }

    pollfrequency = 60/5  # About once a minute, although most polls find nothing to do
    REPORT_INTERVAL = 24*60*60
    RETRY_INTERVAL = 60*60

    next_report = 0

    def poll(self):
        serial = globalState.stateDict["eo_serial_number"]
        cloud = globalState.stateDict["_moduleDict"].get("cloud")

        if serial and time.monotonic() >= self.next_report and not (cloud and cloud.connected):
            self.next_report = time.monotonic() + self.RETRY_INTERVAL
            # In a thread, as the main loop controls charging and must not wait for the internet
            threading.Thread(target=self._send, args=(serial,), daemon=True).start()

        return 0

    def _send(self, serial):
        version = globalState.stateDict["app_version"]
        request = Request(
            f"{self.pluginConfig['server']}/api/telemetry/{serial}",
            data=json.dumps({"version": version}).encode(),
            # Some web firewalls refuse Python's own User-Agent
            headers={"Content-Type": "application/json", "User-Agent": "OpenEO"},
        )
        try:
            with urlopen(request, timeout=30):
                pass
            self.next_report = time.monotonic() + self.REPORT_INTERVAL
            _LOGGER.info("Reported version %s to %s", version, self.pluginConfig["server"])
        except Exception as e:
            _LOGGER.warning("Could not report version, will try again in an hour: %s", e)

    def get_user_settings(self):
        return [{"type": "boolean", "name": "enabled", "label": "Send Version Reports", "default": self.pluginConfig["enabled"],
                 "note": "Once a day, sends this charger's ID and OpenEO version to openeo.uk, so that the project knows how many chargers use each version. Nothing else is sent."}]
