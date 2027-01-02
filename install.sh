#!/bin/bash
# Installs or updates HomeNetwork (Debian, Ubuntu). Run it as root.
# It also installs the missing packages, dnsmasq included. Starting from an empty machine: see INSTALLATION.md.
set -euo pipefail
export PATH="/usr/local/sbin:/usr/sbin:/sbin:$PATH"      # missing after a plain “su”
cd "$(dirname "$(readlink -f "$0")")"

die() { echo "Error: $*" >&2; exit 1; }
[ "$(id -u)" = 0 ] || die "run this script as root."
command -v apt-get >/dev/null || die "this script is made for Debian or Ubuntu."
command -v systemctl >/dev/null || die "systemd is required."

# Packages: only the missing ones. A dnsmasq already in place is neither replaced nor restarted.
missing=() fresh=""
# The program can be there without its service: that is the case with the dnsmasq-base package.
if ! command -v dnsmasq >/dev/null || { [ ! -d /etc/homenetwork ] && ! systemctl cat dnsmasq.service >/dev/null 2>&1; }; then missing+=(dnsmasq) fresh=1; fi
/usr/bin/python3 -c 'import flask, waitress' 2>/dev/null || missing+=(python3-flask python3-waitress)
command -v ip >/dev/null || missing+=(iproute2)               # addresses and network cards
command -v openssl >/dev/null || missing+=(openssl)           # encrypted export
command -v ssh >/dev/null || missing+=(openssh-client)        # the interface's SSH terminals
if [ ${#missing[@]} -gt 0 ]; then
  echo "Installing: ${missing[*]} (one to two minutes)"
  log=$(mktemp)
  export DEBIAN_FRONTEND=noninteractive
  { apt-get update -qq && apt-get install -y -qq -o DPkg::Lock::Timeout=300 "${missing[@]}"; } >"$log" 2>&1 || {
    tail -n 15 "$log" >&2
    # Without openssl or ssh, the interface still works.
    { command -v dnsmasq && /usr/bin/python3 -c 'import flask, waitress'; } >/dev/null 2>&1 || die "the packages could not be installed. Full log: $log"
    echo "Warning: some packages could not be installed. Part of the interface may be missing (export, SSH terminals)."
  }
  rm -f "$log"
fi

if systemctl is-active --quiet isc-dhcp-server 2>/dev/null; then
  echo "Warning: isc-dhcp-server is still running here. dnsmasq cannot serve DHCP until it is stopped."
fi

# A beta may have changed the format of the data: an older version is not put over it by accident.
if [ -z "${HOMENETWORK_OLDER:-}" ] && [ -e /opt/homenetwork/homenetwork/__init__.py ]; then
  older=$(/usr/bin/python3 -B -c '
import re
from homenetwork.update import is_beta, version_tuple
here, new = (re.search(r"^VERSION = \"(.+)\"", open(p).read(), re.M)[1] for p in ("/opt/homenetwork/homenetwork/__init__.py", "homenetwork/__init__.py"))
if is_beta(here) and version_tuple(new) < version_tuple(here): print(here, "is installed here, and it is newer than", new)') || older=""
  [ -z "$older" ] || die "$older. To leave the beta: homenetwork stable"
fi

# Safety copy of the original configuration, only once.
install -d -m 700 /var/lib/homenetwork /etc/homenetwork
backup=/var/lib/homenetwork/configuration-origine.tar.gz
if [ ! -e "$backup" ]; then
  files=()
  for f in etc/dnsmasq.conf etc/dnsmasq.d etc/hosts etc/default/dnsmasq; do [ -e "/$f" ] && files+=("$f"); done
  tar -C / -czf "$backup.new" "${files[@]}" || { rm -f "$backup.new"; die "the safety copy could not be written (is the disk full?). Nothing has changed."; }
  chmod 600 "$backup.new"
  mv "$backup.new" "$backup"
fi

# The new code is complete before the old one goes: a full disk leaves the interface as it was.
install -d /opt/homenetwork
rm -rf /opt/homenetwork/homenetwork.new
cp -r homenetwork /opt/homenetwork/homenetwork.new || { rm -rf /opt/homenetwork/homenetwork.new; die "the copy failed (is the disk full?). Nothing has changed."; }
rm -rf /opt/homenetwork/homenetwork
mv /opt/homenetwork/homenetwork.new /opt/homenetwork/homenetwork
find /opt/homenetwork -name __pycache__ -prune -exec rm -rf {} +
install -m 644 homenetwork/systemd.service /etc/systemd/system/homenetwork.service
cat > /usr/local/sbin/homenetwork <<'X'
#!/bin/sh
cd /opt/homenetwork && exec /usr/bin/python3 -m homenetwork "$@"
X
chmod 755 /usr/local/sbin/homenetwork

[ -e /etc/homenetwork/config.json ] || printf '{\n  "listen": "0.0.0.0",\n  "port": 8053\n}\n' > /etc/homenetwork/config.json

if [ ! -e /var/lib/homenetwork/users.json ] && ! grep -qs '"password": "..*"' /etc/homenetwork/config.json; then
  echo "Choose the password of the “admin” account (at least 12 characters)."
  until /usr/local/sbin/homenetwork passwd; do [ -t 0 ] || die "no password set."; done
fi

systemctl daemon-reload
systemctl enable --quiet homenetwork
systemctl restart homenetwork
sleep 1
systemctl is-active --quiet homenetwork || { journalctl -u homenetwork -n 20 --no-pager; die "the interface did not start."; }
port=$(sed -n 's/.*"port": *\([0-9]*\).*/\1/p' /etc/homenetwork/config.json)
echo "Ready: http://$(hostname -I | awk '{print $1}'):${port:-8053} (account: admin)"

# A new dnsmasq answers DNS and hands out no address: nothing changes on the network yet.
if [ -n "$fresh" ]; then
  if systemctl is-active --quiet dnsmasq; then
    echo "dnsmasq has just been installed. It does not hand out addresses yet: a guided setup opens in the interface."
    echo "The setup starts by asking for your language (English, French, Spanish, Italian, German, Portuguese)."
    echo "It can also take over the configuration of another server."
  else
    echo "Warning: dnsmasq is installed but does not start. On Ubuntu, systemd-resolved often holds port 53: see “Troubleshooting” in INSTALLATION.md."
  fi
fi
