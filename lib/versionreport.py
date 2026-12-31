#################################################################################
"""
OpenEO Module: Version Report
If the owner has agreed, tells openeo.uk this charger's OpenEO version once a week, so that the
project knows how many chargers use each version. Nothing else is sent, and nothing that could tell
one charger from another. It does nothing while the charger is connected to OpenEO Cloud, which
knows the version anyway.

openeo.uk can't recognise a charger that reports twice, so it adds up a week of reports and relies
on each charger sending exactly one a week, even if it restarts or is updated.

The home page asks the owner to agree. If they decline, it asks again only once the version changes.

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
    pluginParamSpec={   "agreed":       {"type": "bool","default": False},
                        "declined_version": {"type": "str","default":""},
                        "_last_report":  {"type": "int","default":0},
                        "server":       {"type": "str","default":"https://openeo.uk"},
                    }

    pollfrequency = 60/5  # About once a minute, although most polls find nothing to do
    REPORT_INTERVAL = 7*24*60*60 # openeo-cloud counts the same number of days
    RETRY_INTERVAL = 60*60

    next_try = 0

    def configure(self, configParam):
        had_agreed = self.pluginConfig.get("agreed")
        super().configure(configParam)
        config = self.pluginConfig
        version = globalState.stateDict["app_version"]

        # Consent is only ever "agreed". A development version of this module saved "enabled" for
        # everyone without asking, and the main loop would skip poll() if it were off.
        config["enabled"] = True

        if had_agreed and not config["agreed"] and config["declined_version"] != version:
            # Turned off in the settings, so don't ask again straight away
            config["declined_version"] = version
            globalState.configDB.set("versionreport", "declined_version", version)

        # Tells the home page to ask. Not saved.
        config["ask"] = (not config["agreed"] and config["declined_version"] != version
                         and not self._uses_cloud())

    def _uses_cloud(self):
        # From the database, as the cloud module may not have loaded yet
        cloud = globalState.configDB.get("cloud") or {}
        return bool(cloud.get("authtoken")) and self._convertType("enabled", cloud.get("enabled"), "bool", True)

    def poll(self):
        if not self.pluginConfig["agreed"]:
            return 0

        cloud = globalState.stateDict["_moduleDict"].get("cloud")
        due = time.time() - self.pluginConfig["_last_report"] >= self.REPORT_INTERVAL

        # Without an ID, OpenEO isn't running on a charger, or hasn't found it yet
        if (due and time.monotonic() >= self.next_try and globalState.stateDict["eo_serial_number"]
                and not (cloud and cloud.connected)):
            self.next_try = time.monotonic() + self.RETRY_INTERVAL
            # In a thread, as the main loop controls charging and must not wait for the internet
            threading.Thread(target=self._send, daemon=True).start()

        return 0

    def _send(self):
        version = globalState.stateDict["app_version"]
        request = Request(
            f"{self.pluginConfig['server']}/api/telemetry",
            data=json.dumps({"version": version}).encode(),
            # Some web firewalls refuse Python's own User-Agent
            headers={"Content-Type": "application/json", "User-Agent": "OpenEO"},
        )
        try:
            with urlopen(request, timeout=30):
                pass
            now = int(time.time())
            globalState.configDB.set("versionreport", "_last_report", now, triggerModuleReonfigure=False)
            self.pluginConfig["_last_report"] = now
            _LOGGER.info("Reported version %s to %s", version, self.pluginConfig["server"])
        except Exception as e:
            _LOGGER.warning("Could not report version, will try again in an hour: %s", e)

    def get_user_settings(self):
        return [{"type": "boolean", "name": "agreed", "label": "Send Version Reports", "default": self.pluginConfig["agreed"],
                 "note": "Once a week, sends this charger's OpenEO version to openeo.uk, so that the project knows how many chargers use each version. Nothing else is sent or stored. Off unless you agree to it."}]
