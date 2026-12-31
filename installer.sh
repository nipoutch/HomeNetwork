#!/bin/bash
# HomeNetwork: full installation from GitHub.
#
# Run it as root on a Debian or an Ubuntu, even an empty one:   bash installer.sh
#
# It installs git, fetches the sources, then runs install.sh, which installs dnsmasq, the web interface and all their packages.
# Run again later, it updates without losing anything.
set -euo pipefail
export PATH="/usr/local/sbin:/usr/sbin:/sbin:$PATH"      # missing after a plain “su”

repo=${HOMENETWORK_REPO:-https://github.com/nipoutch/HomeNetwork.git}
branch=${HOMENETWORK_BRANCH:-main}
file=${BASH_SOURCE[0]:-}                                 # empty when the script comes through “curl … | bash”

die() { echo "Error: $*" >&2; exit 1; }

main() {
  [ "$(id -u)" = 0 ] || die "run this script as root."
  command -v apt-get >/dev/null || die "this script is made for Debian or Ubuntu."
  # Run through “curl … | bash”, the input is the script itself: the password must be read from the keyboard.
  if [ -z "$file" ] && { : </dev/tty; } 2>/dev/null; then exec </dev/tty; fi
  work=$(mktemp -d)
  trap 'rm -rf "$work"' EXIT

  if ! command -v git >/dev/null || [ ! -e /etc/ssl/certs/ca-certificates.crt ]; then
    echo "Installing git..."
    export DEBIAN_FRONTEND=noninteractive
    { apt-get update -qq && apt-get install -y -qq -o DPkg::Lock::Timeout=300 git ca-certificates; } >"$work/apt" 2>&1 || {
      tail -n 15 "$work/apt" >&2
      die "git could not be installed. Does this machine have Internet access and a DNS server?"
    }
  fi

  echo "Fetching HomeNetwork..."
  GIT_TERMINAL_PROMPT=0 git -c credential.helper= clone -q --depth 1 --branch "$branch" "$repo" "$work/HomeNetwork" 2>"$work/error" || {
    grep -qiE 'could not read (username|password)|authentication failed|repository .*not found' "$work/error" && die "GitHub does not let anyone read $repo."
    cat "$work/error" >&2
    die "GitHub is unreachable from this machine."
  }

  bash "$work/HomeNetwork/install.sh"
}

main "$@"; exit
