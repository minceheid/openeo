#!/bin/bash

# The access point always runs as a virtual interface on the onboard radio. When a USB Wi-Fi
# adapter is plugged in, it joins the owner's network instead (see portal/wifi_interfaces.py),
# so the onboard radio is left to the access point. AP_IF must match interface= in
# /etc/dnsmasq.d/openeo_portal.conf and AP_INTERFACE in wifi_interfaces.py
AP_IF=uap0
MYDIR=$(dirname "$(realpath "$0")")

if [ "$1" = "stop" ] ; then
	######
	# Shuts down Capitive portal
	nmcli conn del openeo-AP
	iw dev $AP_IF del
	service dnsmasq stop
else
	############
	# Take a precaution and wait for the network to settle
	sleep 15

	# Find the onboard radio by its bus, not its name: with a USB adapter plugged in,
	# the kernel may call either of them wlan0
	ONBOARD_IF=$(python3 "$MYDIR/../wifi_interfaces.py" onboard)
	ONBOARD_IF=${ONBOARD_IF:-wlan0}
	echo "Creating virtual network interface $AP_IF on $ONBOARD_IF"

	iw dev $AP_IF del 2>/dev/null
	iw dev $ONBOARD_IF interface add $AP_IF type __ap

	echo "NM Connections"
	nmcli conn del openeo-AP 2>/dev/null
	echo "Add and configure new connection"
	nmcli radio wifi on
	nmcli con add type wifi ifname $AP_IF mode ap con-name openeo-AP ssid OpenEO autoconnect false
	nmcli connection modify openeo-AP remove wifi-sec
	nmcli con modify openeo-AP ipv6.method disabled
	nmcli con modify openeo-AP ipv4.method manual ipv4.address 192.168.4.1/24
	nmcli con up id openeo-AP

	sleep 5
	service dnsmasq start

	####
	# portal.py is listening on port 81 on all interfaces for the captive portal, deliberately
	# to avoid clashing with tcp/80 on the main user interface. We can't fix the main interface
	# to a known IP adress, because we don't know what the IP address will be, but we definately
	# want to access the captive portal through tcp/80, so probably easiest to use some iptables 
	# natting to fix this on the access point interface
	# iptables usually saves its ruleset on server shutdown, and we may want to change this through
	# a deploy in the future, so no harm in flushing the ruleset and creating afresh at boot time

	iptables -t nat -L --line-numbers | \
		awk '/REDIRECT.*ports 81$/ {print $1}' | \
		sort -rn | \
		xargs -r -L 1 -t iptables -t nat -D PREROUTING

	iptables -t nat -A PREROUTING -i $AP_IF -p tcp --dport 80 -j REDIRECT --to-ports 81

fi
