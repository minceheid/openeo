#!/usr/bin/env python3

import http.server
import socketserver
import urllib.parse
import os
import threading
import time
import argparse
import pwd
import sys
import json
import subprocess
import socket
import fcntl,struct,re
from urllib.parse import parse_qs
import wifi_pinning
import wifi_interfaces


PORT = 81
DEFAULT_TIMEOUT = 30*60
CONNECTION_NAME = "custom-wifi"
DRYRUN=False
SSH_DIR="/home/pi/.ssh"
auth_keys_file = os.path.join(SSH_DIR, "authorized_keys")


def redact(text):
    """Mask Wi-Fi passwords in a log line (the setup page sends them in the query string)."""
    return re.sub(r'(password=)[^&\s"]*', r"\1***", text, flags=re.IGNORECASE)


shutdown_event = threading.Event()
start_time = time.time()

# =========================
# Startup / Shutdown hooks
# =========================

def client_interface():
    """(name, usb) of the interface that joins the owner's network: a USB Wi-Fi adapter
    when one is plugged in, otherwise the onboard radio, which also hosts the access point."""
    interfaces = wifi_interfaces.list_interfaces()
    name = wifi_interfaces.client_interface(interfaces)
    return name, wifi_interfaces.is_usb(interfaces, name)


def on_startup():
    interfaces = wifi_interfaces.list_interfaces()
    usb = wifi_interfaces.usb_interface(interfaces)
    print(f"[STARTUP] Network startup: access point on {wifi_interfaces.onboard_interface(interfaces)}, "
          f"client Wi-Fi on {usb + ' (USB adapter)' if usb else 'the onboard radio'}")
    subprocess.run(['sudo','/home/pi/openeo/portal/tools/openeo_portal.bash', 'start'], check=False)
    print("[STARTUP] Webserver starting")


def on_shutdown():
    print("[SHUTDOWN] Network stopping")
    subprocess.run(['sudo','/home/pi/openeo/portal/tools/openeo_portal.bash', 'stop'], check=False)
    print("[SHUTDOWN] Webserver stopping")

# =========================
# API function definitions
# =========================

def api_get_wifi(params):
    iface, usb = client_interface()
    data=get_wifi_data(iface)
    data["INTERNET"]=can_access_internet()
    data["SSH"]=get_ssh_public_key()
    # Show the address of whatever carries the default route: on a wired charger the
    # Wi-Fi client has no address, so it would show as null
    route = wifi_interfaces.default_route_interface()
    link = route or iface
    data["IP"]=get_ip_address(link)
    data["INTERFACE"]=link
    data["LINK"]=wifi_interfaces.link_kind(link) if route else ("usb_wifi" if usb else "wifi")
    data["USB"]=data["LINK"] == "usb_wifi"
    data["PINNED"]=wifi_pinning.get_pin(wifi_pinning.make_runner(sudo=True))
    return data



def api_set_wifi(params):
    ssid = params.get("ssid", [None])
    password = params.get("password", [None])

    # Input validation
    if not is_valid_ssid(ssid):
        return({"error": "Invalid SSID"})
    if not is_valid_password(password):
        return({"error": "Invalid Password"})

    connected, message, pinned_bssid, pinned_signal = setup_wifi_connection(ssid, password)

    return({
        "connected_to_wifi": connected,
        "nmcli_message": message,
        "internet_access": can_access_internet(),
        "pinned_bssid": pinned_bssid,
        "pinned_signal": pinned_signal
    })



def api_set_ssh(params, post_data):
    key = post_data.get("key", [None])  # get first element from list

    if is_valid_key(key):
        # Ensure SSH directory exists
        if not os.path.isdir(SSH_DIR):
            os.makedirs(SSH_DIR, mode=0o700, exist_ok=True)
        os.chmod(SSH_DIR, 0o700)

        # Get uid/gid for pi user
        try:
            pi_uid = pwd.getpwnam("pi").pw_uid
            pi_gid = pwd.getpwnam("pi").pw_gid
        except KeyError:
            return {"error": "User 'pi' does not exist"}

        # Set ownership of SSH directory
        os.chown(SSH_DIR, pi_uid, pi_gid)

        # Write authorized_keys
        with open(auth_keys_file, "w", encoding="utf-8") as f:
            f.write(key.rstrip() + "\n")
        os.chmod(auth_keys_file, 0o600)
        os.chown(auth_keys_file, pi_uid, pi_gid)

        return get_ssh_public_key()
    else:
        return {"error": "Invalid Key"}


def api_get_timezones(params):
    """Return the list of valid timezones and the currently active one."""
    try:
        result = subprocess.run(
            ['timedatectl', 'list-timezones'],
            capture_output=True, text=True, check=True
        )
        timezones = [tz for tz in result.stdout.splitlines() if tz.strip()]
        return {
            "timezones": timezones,
            "current": get_current_timezone()
        }
    except subprocess.CalledProcessError as e:
        return {"error": f"Failed to list timezones: {e.stderr.strip()}"}
    except Exception as e:
        return {"error": str(e)}


def api_set_timezone(params):
    """Set the system timezone. Expects ?timezone=Region/City in the query string."""
    timezone = params.get("timezone", None)

    if not timezone or not isinstance(timezone, str):
        return {"error": "Missing or invalid 'timezone' parameter"}

    if not is_valid_timezone(timezone):
        return {"error": f"Unknown timezone: '{timezone}'"}

    try:
        if DRYRUN:
            print(f"api_set_timezone {timezone} - dryrun - not executed")
            return {"timezone": timezone, "dryrun": True}

        result=subprocess.run(['sudo', 'rm', '-f', '/etc/localtime'])
        if result.returncode != 0:
            return {"error": f"rm error: {result.stderr.strip()}"}
        result=subprocess.run(
            ["sudo", "tee", "/etc/timezone"],
            input=timezone + "\n",
            text=True,
            check=True
        )
        if result.returncode != 0:
            return {"error": f"tee error: {result.stderr.strip()}"}

        result = subprocess.run(
            ['sudo', 'dpkg-reconfigure', '-f', 'noninteractive', 'tzdata'],
            capture_output=True, text=True
        )
        if result.returncode != 0:
            return {"error": f"timedatectl error: {result.stderr.strip()}"}

        return {"timezone": get_current_timezone()}

    except Exception as e:
        return {"error": str(e)}


# =========================
# API supporting functions
# =========================

def get_current_timezone():
    """Return the currently configured timezone string, or None on failure."""
    try:
        with open("/etc/timezone", "r") as f:
            timezone = f.read().strip()
        return timezone if timezone else None
    except Exception:
        return None


def is_valid_timezone(timezone):
    """Check that the given string is present in timedatectl's timezone list."""
    try:
        result = subprocess.run(
            ['timedatectl', 'list-timezones'],
            capture_output=True, text=True, check=True
        )
        valid_timezones = set(result.stdout.splitlines())
        return timezone in valid_timezones
    except Exception:
        return False


def get_ip_address(ifname):
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        ip_addr = fcntl.ioctl(
            s.fileno(),
            0x8915,  # SIOCGIFADDR
            struct.pack('256s', ifname[:15].encode('utf-8'))
        )
        return socket.inet_ntoa(ip_addr[20:24])
    except IOError:
        return None

def can_access_internet(host="8.8.8.8", port=53, timeout=3):
    """
    Attempts to open a socket to a known public DNS server (Google's 8.8.8.8).
    Returns True if successful, False otherwise.
    """
    try:
        socket.setdefaulttimeout(timeout)
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
            sock.connect((host, port))
        return True
    except Exception:
        return False


def get_wifi_data(iface):
    active_network=""
    try:
        result = subprocess.run(
            ['sudo','nmcli', '--get-values=SSID,IN-USE', 'dev', 'wifi', 'list', 'ifname', iface],
            capture_output=True, text=True, check=True
        )
        ssids = []
        banned_ssids = ["openeo",""]
        for line in result.stdout.splitlines():
                row=line.split(':')
                if row[0] not in ssids and row[0] not in banned_ssids:
                    ssids.append(row[0])
                if (row[1]=="*"):
                    active_network=row[0]



        return {"SSID": sorted(ssids), "CONNECTED":active_network}

    except subprocess.CalledProcessError as e:
        return {"error": f"Command failed: {e}"}
    except Exception as e:
        return {"error": str(e)}

def get_ssh_public_key():
    try:
        with open(auth_keys_file, "r", encoding="utf-8") as f:
            return f.readline()
    except FileNotFoundError:
        return ""
    except Exception as e:
        return f"Error reading file: {e}"



def is_valid_ssid(ssid):
    return (
        isinstance(ssid, str) and
        1 <= len(ssid) <= 32 and
        re.match(r"^[\w\s\-\.]+$", ssid)
    )

def is_valid_password(password):
    return (
        isinstance(password, str) and
        8 <= len(password) <= 64 and
        re.match(r"^[\x21-\x7E]+$", password)  # Printable ASCII without spaces
    )

def setup_wifi_connection(ssid, password, run=None, sleep=time.sleep, interface=None):
    """Create the custom-wifi profile and connect. On a multi-AP network, pin the strongest
    BSSID, and keep the pin only if the connection and the gateway health check succeed.
    The profile is bound to a USB Wi-Fi adapter when one is plugged in, leaving the onboard
    radio to the access point; interface overrides the choice, as (name, usb).
    Returns (success, message, pinned_bssid, pinned_signal)."""
    if DRYRUN:
        print(f"setup_wifi_connection {ssid} - dryrun - not executed\n")
        return False, "dryrun - not executed", None, None

    if run is None:
        run = wifi_pinning.make_runner(sudo=True)
    iface, usb = interface or client_interface()

    def connect():
        # Refresh the lock first: a slow connect must not let it look stale to the watchdog
        run(['touch', wifi_pinning.SETUP_LOCK])
        return wifi_pinning.con_up(run)

    # The watchdog stands down while this lock exists
    run(['touch', wifi_pinning.SETUP_LOCK])
    try:
        # Delete any existing connection with this name
        run(['nmcli', 'connection', 'delete', CONNECTION_NAME])

        # Add new connection profile
        result = run([
            'nmcli', 'connection', 'add',
            'type', 'wifi',
            'ifname', iface,
            'con-name', CONNECTION_NAME,
            'ssid', ssid
        ])
        if result.returncode != 0:
            return False, f"nmcli error: {result.stderr.strip()}", None, None
        print(wifi_pinning.format_event("IFACE", {
            "iface": iface, "usb": "yes" if usb else "no", "source": "setup"}), flush=True)

        # The watchdog keeps re-pinning only profiles named in this marker, even after a reboot
        uuid = wifi_pinning.profile_uuid(run)
        if not uuid or not wifi_pinning.save_pin_marker(run, uuid):
            print(wifi_pinning.format_event("PIN_MARKER_FAILED", {"uuid": uuid}), flush=True)

        # Set security and password. psk-flags 0 stores the PSK in the profile,
        # so NM never needs a secret agent for it
        result = run([
            'nmcli', 'connection', 'modify', CONNECTION_NAME,
            'wifi-sec.key-mgmt', 'wpa-psk',
            'wifi-sec.psk', password,
            'wifi-sec.psk-flags', '0'
        ])
        if result.returncode != 0:
            return False, f"nmcli error: {result.stderr.strip()}", None, None

        # Pin the strongest node if several share this SSID
        selection = wifi_pinning.choose_pin(run, ssid, sleep, iface=iface)
        pinned = selection.bssid if selection.bssid and wifi_pinning.set_pin(run, selection.bssid) else None

        # Bring up the connection
        result = connect()

        if pinned and result.returncode != 0:
            # The pinned node may have rejected us. Never leave the profile pinned to it
            print(wifi_pinning.format_event("PIN_REJECTED", {
                "bssid": pinned, "signal": selection.signal, "source": "setup"}), flush=True)
            wifi_pinning.clear_pin(run)
            pinned = None
            result = connect()
        elif pinned:
            health = wifi_pinning.health_check(run, iface)
            loss = None if health.skipped else f"{health.loss}%"
            if health.passed:
                print(wifi_pinning.format_event("PIN", {
                    "bssid": pinned, "signal": selection.signal, "runner_up": selection.runner_up,
                    "samples": selection.samples, "loss": loss, **wifi_pinning.station_info(run, iface)}), flush=True)
            else:
                print(wifi_pinning.format_event("PIN_REJECTED", {
                    "bssid": pinned, "signal": selection.signal, "loss": loss, "source": "setup"}), flush=True)
                wifi_pinning.clear_pin(run)
                pinned = None
                result = connect()

        success = result.returncode == 0
        message = result.stdout.strip() if success else result.stderr.strip()
        if success and pinned:
            return True, message, pinned, selection.signal
        return success, message, None, None

    except Exception as e:
        return False, f"Exception: {str(e)}", None, None
    finally:
        # Mark when setup ended, so the watchdog doesn't count its reconnects as drops
        run(['touch', wifi_pinning.SETUP_DONE])
        run(['rm', '-f', wifi_pinning.SETUP_LOCK])
    
def is_valid_key(key):
    return (
        isinstance(key, str) and
        re.match(r"^(ssh-dss AAAAB3NzaC1kc3|ecdsa-sha2-nistp256 AAAAE2VjZHNhLXNoYTItbmlzdHAyNT|sk-ecdsa-sha2-nistp256@openssh.com AAAAInNrLWVjZHNhLXNoYTItbmlzdHAyNTZAb3BlbnNzaC5jb2|ssh-ed25519 AAAAC3NzaC1lZDI1NTE5|sk-ssh-ed25519@openssh.com AAAAGnNrLXNzaC1lZDI1NTE5QG9wZW5zc2guY29t|ssh-rsa AAAAB3NzaC1yc2)[0-9A-Za-z+/]+[=]{0,3}(\s.*)?$", key)
    )


# =========================
# API whitelist
# =========================

API_HANDLERS_GET = {
    "get_wifi": api_get_wifi,
    "set_wifi": api_set_wifi,
    "get_timezones": api_get_timezones,
    "set_timezone": api_set_timezone,
}
API_HANDLERS_POST = {
    "set_ssh": api_set_ssh,
}

# =========================
# HTTP Handler
# =========================

class APIServerHandler(http.server.SimpleHTTPRequestHandler):
    api_prefix = "/api/"

    def do_GET(self):
        if self.path.startswith(self.api_prefix):
            self.handle_api(API_HANDLERS_GET)
        else:
            super().do_GET()

    def do_POST(self):
        if self.path.startswith(self.api_prefix):
            self.handle_api(API_HANDLERS_POST)
        else:
            super().do_POST()

    def handle_api(self,API_HANDLERS):
        parsed = urllib.parse.urlparse(self.path)
        api_name = parsed.path[len(self.api_prefix):].strip("/")
        params = urllib.parse.parse_qs(parsed.query)
        # Flatten params: key -> single value or list
        params = {k: v[0] if len(v) == 1 else v for k, v in params.items()}



        if api_name not in API_HANDLERS:
            self.send_error(404, "Unknown API endpoint")
            return

        try:

            if self.command=="POST":
                content_length = int(self.headers['Content-Length'])
                post_data = self.rfile.read(content_length).decode('utf-8')
                post_data = urllib.parse.parse_qs(post_data)
                post_data = {k: v[0] if len(v) == 1 else v for k, v in post_data.items()}
                result = API_HANDLERS[api_name](params,post_data)
            else:   
                result = API_HANDLERS[api_name](params)

            if "error" in result:
                response = 500
            else:
                response = 200
            print(f"response={response} result={result}")
            
            self.send_response(response)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(json.dumps(result, indent=2).encode())

        except Exception as e:
            self.send_error(500, str(e))

    def log_message(self, fmt, *args):
        sys.stdout.write(redact("%s - %s\n" %
                                (self.client_address[0], fmt % args)))
        sys.stdout.flush()


# =========================
# Main
# =========================


class ThreadedServer(socketserver.ThreadingMixIn, http.server.HTTPServer):
    """This child class allows us to set the REUSEADDR and REUSEPORT options on the socket
    which means the Python task can be started and stopped without breaking the config server
    due to the previous socket being in TIME_WAIT.
    
    """
    def server_bind(self):
        # Set socket options before binding
        self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEPORT, 1)
        super().server_bind()

def webserver():
    socketserver.TCPServer.allow_reuse_address = True
    with ThreadedServer(("", PORT), APIServerHandler) as httpd:
        print(f"[INFO] Serving {os.getcwd()} on port {PORT}")
        try:
            httpd.serve_forever()
        except KeyboardInterrupt:
            httpd.shutdown()

def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--dir", default="/home/pi/openeo/portal/html", help="Directory to serve")
    parser.add_argument("--timeout", type=int, default=DEFAULT_TIMEOUT)
    args = parser.parse_args()

    os.chdir(args.dir)
    print(f"Serving directory: {args.dir}")
    on_startup()

    serverthread = threading.Thread(target=webserver, name='serverthread', daemon=True)
    serverthread.start()

    time.sleep(args.timeout)
    on_shutdown()
    sys.exit(0)


if __name__ == "__main__":
    main()