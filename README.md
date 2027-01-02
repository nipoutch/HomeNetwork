# HomeNetwork

**English** | [Français](README.fr.md)

A web interface for dnsmasq and Nginx Proxy Manager, for the home or a small office: DHCP leases, static leases, DNS records, a map of the network, published services,
a home page, alerts and SSH terminals. It is installed on the machine that runs dnsmasq (Debian or Ubuntu with systemd) and works directly on its files, without a
database. It speaks English, French, Spanish, Italian, German and Portuguese.

## Install

On a Debian or an Ubuntu, even an empty one, as root:

    apt update && apt install -y curl
    curl -fsSL https://raw.githubusercontent.com/nipoutch/HomeNetwork/main/installer.sh | bash

The script installs git, fetches the sources, then installs dnsmasq, the interface and their packages. A dnsmasq already in place is kept, with its configuration.
**Full guide: [INSTALLATION.md](INSTALLATION.md)** (Proxmox container, first settings, moving the house to dnsmasq, updates, export, troubleshooting, uninstalling).
`install.sh` can also be run on its own, from a copy of the repository.

Then open `http://IP-ADDRESS:8053` and sign in with the `admin` account, whose password is asked for during the installation. A guided setup opens: it first asks for your
language, then offers a simple or an advanced mode; every step can be skipped. These scripts can be run again without risk: accounts, history and settings are kept.

| Where | What |
|---|---|
| `/opt/homenetwork` | the program |
| `/etc/homenetwork/config.json` | address, port and locations |
| `/var/lib/homenetwork` | accounts, history, pending changes, reverse proxies, SSH connections |
| `homenetwork` service | `systemctl status homenetwork`, `journalctl -u homenetwork` |
| `homenetwork` command | `passwd`, `otp-reset`, `export`, `import` |

## Update

From the interface: “Service” page, “HomeNetwork update”. A new version is looked for once a day and is only installed if you ask. If it does not start, the old one is
restored automatically. By hand: run the installation command again. Details: [Updating](INSTALLATION.md#updating).

In the same place, “Early adopter” also offers the beta versions, with new features ahead of time. Your data is saved before the first one, so that you can go back to the stable version.

**dnsmasq itself**: “Service” page, “dnsmasq version”. Once a day, HomeNetwork runs `apt-get update` and checks whether the system's repositories have a newer package. If
so, it downloads it apart and has it read the configuration in use. “Update dnsmasq” downloads everything, runs that trial again, then installs: DNS and DHCP stop for a
few seconds. Configuration files are not replaced. If dnsmasq does not come back, the old package is restored, provided the repositories still have it. Debian fixes
security flaws without changing the main number: dnsmasq 2.91 comes with Debian 13. dnsmasq must come from a Debian or Ubuntu package.

To publish a version: change `VERSION` in `homenetwork/__init__.py`, add its section to `CHANGELOG.md` and `CHANGELOG.fr.md`, then push to `main`. GitHub Actions runs the
checks this change needs ([outils/CONTROLES.md](outils/CONTROLES.md), in French), then creates the Release. Anyone who can publish on this repository can therefore run
code as root on the servers: protect the GitHub account with two-factor authentication.

## Languages and colours

Menu under your name, “Language and colours”: six languages and six colour themes, each in light or dark. The choice belongs to the account. An administrator can also make
it the server's default: sign-in page, home page without an account, alerts, log, and accounts that have chosen nothing. The sign-in page has its own language menu.

**Correcting a translation.** One language, one file: `homenetwork/static/lang/en.json`, `fr.json`, `es.json`, `it.json`, `de.json` and `pt.json`. Each line gives the French
text from the code, which is the key, then what is displayed:

    "Appliquer et redémarrer": "Apply and restart",

Change the right-hand part only, and keep markers such as `{0}`. To try it on a server, edit the file in `/opt/homenetwork/homenetwork/static/lang`, then
`systemctl restart homenetwork`. The next update will replace it, so please also offer the correction on GitHub.

`python3 outils/langues.py` checks that nothing is missing. After adding a text to the code (`_("…")` in JavaScript, `T("…")` in Python), `--ajouter` writes it into every
file, ready to translate. A new language needs a file, plus an entry in `LANGS` (`lang.py` and `static/lang.js`). A new theme is declared in `static/themes.css`, `look.py`
and `app.js`.

## Accounts

Everyone manages their own (display name, password) in the menu under their name, at the top right. The “Accounts” page, “Administration” menu, adds others, with two roles:

- **Administrator**: everything, including managing accounts.
- **Read only**: sees everything, changes nothing (except their own password).

A password has at least 12 characters. It is asked for again (or a code, with two-factor authentication), if it was not typed in the last ten minutes, before anything that
gives lasting access or lets secrets out: accounts, export and import, SSH connections, credentials and keys, the identity of a machine that changed, the address of Nginx
Proxy Manager. Opening a terminal does not ask for it again. After five failed attempts, an address waits 30 seconds, then twice as long after each new failure, up to
fifteen minutes. Sign-ins and refusals are in `journalctl -u homenetwork`. “My account” shows the other open sessions and can close them.

`admin` password lost: `homenetwork passwd` on the server. For another account: `homenetwork passwd NAME` (if it does not exist, it is created as an administrator).
Passwords are stored hashed in `/var/lib/homenetwork/users.json`.

**Two-factor authentication.** Menu under your name, “Two-factor authentication”: a QR code to scan with an app (Aegis, Google Authenticator, Bitwarden…), then a first code
to check. After that, a six-digit code is asked for at each sign-in, and in place of the password before sensitive actions. The codes depend on the time: the server's and
the phone's clocks must be right, within 30 seconds. The secret is in `users.json`, readable by root only, and goes with the full export.

Phone lost: `homenetwork otp-reset` on the server, as root, removes two-factor authentication from the `admin` account and closes its sessions. For another account:
`homenetwork otp-reset NAME`. Then sign in with the password alone, and turn it on again with the new phone.

## What happens when you change something

1. The change is put on hold. Nothing changes in `/etc`, and `dnsmasq --test` checks it at once.
2. “Apply and restart” writes the files and restarts dnsmasq.
3. If dnsmasq does not restart, the old files are put back and the service is started again.

Only the lines concerned are rewritten: comments and order are kept. A new directive goes next to its kind; if there is none, it goes into `90-interface.conf` (or
`dnsmasq.conf` without a conf-dir).

## Home page

It is optional: “Administration” menu, “Turn on the home page”. HomeNetwork then opens on it, and a click on “HomeNetwork”, at the top left, returns to it.

One tile per active Nginx Proxy Manager host; a new service appears by itself. “Administration” menu, “Customise the home page” arranges, renames, removes and adds tiles, and
chooses whether a tile goes through the reverse proxy or opens the service directly. The layout is the same for every account; only an administrator changes it.

The home page is visible without an account: anyone who can open HomeNetwork reads the name, address and state of the services shown. The other pages ask for a sign-in. So
do not publish HomeNetwork on the Internet without an access list.

For icons, the server opens each service's page once, without signing in, to recognise the software. If it does, it downloads the icon from the
[dashboard-icons](https://github.com/homarr-labs/dashboard-icons) library (on GitHub, which therefore sees the software's name). Otherwise it takes the site's own.

The home page has several pages. The basic one shows every service, “Down” those that do not respond. You can add more, with a rule of your choice: down, picked by hand, or
containing a word. A tile removed from the basic page stays on the pages where it was picked.

The light on a tile says whether the service responds. Every minute, the server opens the direct address of each service shown: any answer will do, even “please sign in”; a
5xx error or silence, twice in a row, is a failure.

With “Customise the home page”, a tile is moved with the mouse, and enlarged by its bottom right corner, over several columns and rows. Tiles arrange themselves without
gaps. “Layout” sets the number of columns and rows, and their size in pixels. With limited rows, extra tiles move to another sheet. A phone keeps a single column.

“Add”, in the same bar, offers:

- **a service on your network**, checked every minute like the others;
- **a link to a site**, with no light and no alert. The server opens the page once, to find its icon;
- **the time and date**: either or both, with their format, seconds, week number and time zone. The time is that of the device showing the page. You can have several;
- **a group of tiles**: a frame, with or without a title. Drag tiles into it, or pick them in “Edit”. It is moved by its title and enlarged by its corner; it is always tall
  enough for its tiles. A group belongs to one page, and a tile to a single group per page. No groups on automatic pages.

A tile has a title and a line below. “Layout” says what they show by default: the DNS name (`photo`), the full name (`photo.home.lan`), the product (`Immich`), or nothing
for the line below. A tile's pencil gives it its own choice, a text of yours, the name of a product HomeNetwork did not recognise, and a background colour. Groups have
theirs too. The suggested tints follow the theme; a free colour stays the same in both.

“Turn off the home page”, same menu: HomeNetwork opens on Network and everything needs an account. Tiles are kept. Their services are no longer tested, unless an alert
alert channel is set.

## The /etc/hosts file and Proxmox

In a container, Proxmox rewrites the lines of `/etc/hosts` between `BEGIN PVE` and `END PVE` at each start. dnsmasq reads this file and therefore answers the names in it, with
no lasting way to change them. Settings page, “Bring these names into dnsmasq and stop reading the file” adds `no-hosts` and one `host-record` per machine. Names set on 127.x
stay with the machine. The file is not modified; “Read it again” goes back.

## Monitored ports

Right-click an address on the map, “Monitor ports”: by hand (`22, 8080, 5000-5003`) or from a ready-made list, from which you then remove what is not needed. “Port lists”,
“Administration” menu, manages these lists; changing one does not affect machines already set.

Every minute, this server opens a TCP connection to each port, and closes it:

| State | What it means |
|---|---|
| open | the service accepts the connection |
| closed | the machine is online but refuses the connection: the service is probably stopped |
| not responding | nothing comes back: a stuck service, a firewall, or a machine that is offline |

UDP is not tested: an open UDP port usually says nothing. 50 ports per address, 1000 in all. Ports are tied to the IP address: for a machine on a dynamic lease, fix its address
first.

A failure is checked again fifteen seconds later. If it is confirmed, it is an outage: a red banner appears on every page and, if the bell of the port is lit, the alert leaves at the same
moment. The map, the details of an address, the banner and the alerts read the same measurement, and an open page updates itself within a few seconds. On the map, a plain red square is a
machine that is online with a port not responding; a striped red square is a machine that is entirely offline, and then speaks for its ports. “Hide” removes the banner in this browser until
this outage ends. Neither a channel nor a bell is needed for the banner.

A service declared in NPM only counts as an outage, in the banner as in the alerts, if at least one port of its machine is monitored. A machine you switch off on purpose therefore says
nothing as long as you monitor none of its ports; only the tile of the service shows that it does not respond.

## Notifications

“Administration” menu, “Notifications”. The page follows four questions:

- **How**: three channels, to be used alone or together. Each one can be tried before it is saved, and a failure of one does not hold the others. Its switch cuts everything sent
  through it, without losing its settings;
- **About what**: a table, one row per event and one column per channel. It covers dnsmasq, the Internet DNS servers, a DHCP range almost full, another DHCP server, address conflicts,
  the disk, the memory and the restart of this server, new versions, machines, ports, services, reverse proxies and certificates;
- **After how long**: the common delay before an outage is announced. A shorter interruption goes unreported, and so does its end;
- **For which machines**: one bell per machine, per monitored port and per service. Next to it, the clock sets an individual delay; without its own, a port follows its machine, then the
  common delay. Bells and clocks are also in the details of an address and in its right-click menu.

The chosen machines and ports are tested every minute, whatever the frequency set under the map, and an outage is only announced after the second failure. The delay is counted from the first
one. It does not apply to a dnsmasq stop, announced right away, nor to measurements such as the disk. A machine is online as soon as it answers a ping, an ARP request, or on one of its
monitored ports. Offline, it gives rise to a single alert, not one per port; when it comes back, its ports have three minutes to start again. Looking for another DHCP server sends a real request on the network, once an hour, without ever taking an address;
unticking its row stops it.

**ntfy**, for a notification on your phone without an outside service: the address of your server, the topic, and if needed an access token or an account allowed to write to it.

**Email**: the outgoing server (SMTP) of your provider, or your own. “Provider” fills in the server, the port and the encryption of the most common ones; “Other server” lets you
enter everything.

| Encryption | Usual port | Note |
|---|---|---|
| TLS | 465 | encrypted from the start |
| STARTTLS | 587 | nothing is sent if the server does not offer it |
| None | 25 | only for a server on your own network |

HomeNetwork signs in with PLAIN, LOGIN or CRAM-MD5, depending on what the server offers, or without an account if the username is empty. Gmail, Yahoo and iCloud require an “app
password”, to be created in your account. OAuth2 is not supported: Microsoft (Outlook.com, Microsoft 365) is giving up password sign-in and is therefore not recommended.

Passwords and tokens never leave the server: the interface only says whether there is one. They are written in clear text in `/var/lib/homenetwork/alerts.json`, readable by root
only, and are part of the encrypted export.

**Webhook**: HomeNetwork sends a JSON message by POST to the given address. With n8n: a “Webhook” node in POST, “Production URL”, workflow active, then the
node of your choice (Telegram, e-mail…) with `{{ $json.body.title }}` and `{{ $json.body.message }}`.

    {"source": "HomeNetwork", "host": "dns", "time": "2026-12-23T20:00:00+00:00", "level": "alerte",
     "title": "photo is no longer responding", "message": "photo is no longer responding: the machine is not responding.",
     "events": [{"type": "service", "ok": false, "id": "tile:photo.home.lan", "name": "photo", "url": "https://photo.home.lan", …}]}

`title` and `message` are in the server's language. The other values are the same in every language: `level` is `alerte` (a problem) or `info` (back to normal), and `type` is
`dnsmasq`, `amont` (Internet DNS), `plage` (DHCP range almost full), `dhcp` (another DHCP server), `conflit` (address conflict), `disque` (disk), `memoire` (memory), `redemarrage`
(restart), `version`, `connexion` (password attempts), `machine`, `port`, `appareil` (new device), `service`, `proxy` or `certificat` (about to expire). A message that cannot be sent is retried
for a day. HomeNetwork obviously cannot report its own failure: an outside tool can query `/api/health`, without an account, which answers `{"ok": true, "dnsmasq": true}`.

## SSH connections

“Connections” page: credentials (an account, with a password, a key, or both), and the machines that use them. A machine can also be added from its address's card. The terminal
opens from there, from the Network page or from a service's tile, in a new tab; the server's own `ssh` client makes the connection. Administrators only. A saved password is
kept in clear in `/var/lib/homenetwork` (`logins.json` and `ssh.json`), readable by root only: an administrator account of HomeNetwork then gives access to these machines.
Without a saved password, it is asked for at each connection.

### SSH keys

Same page. “Add a key” creates one (ed25519) or imports an OpenSSH private key; its passphrase, if any, is removed, because HomeNetwork must be able to use it on its own.
Private keys are in `/var/lib/homenetwork/ssh-cles`, readable by root only, and are never sent back to the browser.

“Install on machines” asks for an account, then enters each ticked machine with its current credential, which must be root or able to become root through `sudo`. The script
`homenetwork/preparer-ssh.sh` creates the account there or takes over the existing one (files, keys, groups and password kept), adds the key and allows `sudo` without a
password for that account (`/etc/sudoers.d/zz-ssh-ACCOUNT`). For `root`, only the key is added. HomeNetwork then checks that the key does open the door, and only then changes
the machine's credential. Otherwise the old one is kept.

By default, the key is only accepted from this server's address (`from=` in `~/.ssh/authorized_keys`): if that address changes, install it again. For a machine HomeNetwork
cannot enter, “View the script” gives the same script, to run as root in its console. TrueNAS manages its own accounts: paste the public key in its interface.

### Terminal

In the terminal, selecting copies and right-click pastes; Shift + right-click opens the browser's menu. Browsers only let a page read the clipboard over `https`: over `http`,
right-click pastes what was just copied in the terminal, otherwise it opens the menu, where you can choose “Paste”.

Each machine's identity is remembered at the first connection. If it changes, the connection is refused until you accept it.

## Export and import the configuration

Service page, “Export the configuration”: a `homenetwork-….json` file with dnsmasq's configuration, the leases, accounts, history, reverse proxies, home page and SSH
connections. Its first lines say where it comes from; the rest is encrypted with your passphrase (scrypt, AES-256, HMAC).

“Import a configuration” puts it in place, on this server or on another one where HomeNetwork is installed. The whole configuration is replaced, accounts included. The
interface first shows what the file contains and asks the useful questions:

- **The address has changed**: take the old server's (dnsmasq then starts by itself as soon as the machine receives it), or keep the new one and adapt the configuration.
- **The network card has another name**: it is adapted.
- **The old server still responds**: dnsmasq does not start, because two DHCP servers on the same network would get in each other's way.

What was there before is kept in `/var/lib/homenetwork.avant-DATE`, dnsmasq's files included (`avant-import.tar.gz`). If the import fails on the way, everything is put back.

On the command line: `homenetwork export FOLDER` and `homenetwork import FILE` (`--keep-address` to keep this machine's address, `--yes` to be asked nothing).
Step by step: [INSTALLATION.md](INSTALLATION.md#starting-from-an-export).

## Changing the server's address

Change it on the machine first (in Proxmox for a container), staying on the same network and outside the DHCP range, then open the interface at the new address. A banner
reports the change; “Adapt the configuration” replaces the old address everywhere and puts it all on hold. Static leases, ranges and the block of `/etc/hosts` managed by
Proxmox are not touched. It also lists what is left to change elsewhere.

Between the change of address and “Apply”, devices have no DNS: do one right after the other.

## Presence of machines

The server queries every address of the DHCP networks (1024 at most), every minute by default. “Map addresses”, “Administration” menu, chooses others, or only some of
them, without touching DHCP: 2048 private addresses at most, which are also those on the map. The interval is changed under the map on the “Network” page, where an arrow runs a
check at once, and applies to everyone. It first asks over ARP who holds each address, then pings the machines found. A machine that ignores pings is therefore seen all the
same, except on a network the server is not directly connected to: there, only ping works. A sleeping phone may not answer. Machines that have a bell or monitored ports are checked every minute in any case, even with “on
demand”.

This check also spots:

- **machines outside DHCP**, which use an address with neither lease nor reservation. They stay on display 30 days after their last answer, and their address is not offered as
  free. “Delete this entry” removes them earlier, if they no longer respond. Their DNS names, monitored ports and the published services that lead there can go with them;
- **new devices**, reported until an administrator clicks “I know it”. A phone that changes its MAC address (“private address”) is seen as a new device;
- **address conflicts**. A machine connected over both Ethernet and Wi-Fi can trigger the same warning.

MAC addresses already seen are kept in `/var/lib/homenetwork/devices.json` and forgotten after 180 days of absence. To start over, stop `homenetwork`, delete this file, then
start it again.

## One address, one card

A click on an address opens its card: DHCP lease, DNS names and services behind the reverse proxy. A right-click gives the actions directly (long press on Android, “⋯” button in
the list everywhere else).

## Reverse proxies and Nginx Proxy Manager

The “Proxy” page lists the reverse proxies and their services. At first there is one, whose DNS name is `reverse`; you can add others. Each one's settings:

- **DNS name and IP address.** Services point to this name. Changing it updates all their CNAMEs; changing the address can also carry along the other records that had it. It is
  a single pending change, applied like the others.
- **Nginx Proxy Manager** (optional): administration address (port 81) and account. The best is to create a user there just for HomeNetwork: “Proxy Hosts: Manage”,
  “Certificates: View Only”, “Access Lists: Manage”, visibility “All Items”. The password is not saved: HomeNetwork keeps a 30-day token, renewed every day, in
  `/var/lib/homenetwork/proxies.json`. If it stays off for more than 30 days, the password must be entered again.

Good to know:

- **The direct access** of a service leads to the machine itself, without going through the reverse proxy. It is called `name.ip` by default. Under another name, the link is
  noted as a comment on the service's CNAME: `# direct access: nas`.
- **Publishing a service** creates the host in NPM at once, and puts the DNS on hold. If NPM or nginx refuses, nothing is created on either side.
- **Moving services** to another NPM recreates the missing hosts there. Those on the old one stay, to be removed when everything works. An access list is reused if the other
  NPM has one of the same name, or recreated if it only has addresses; NPM does not give passwords back. Without that, or without an equivalent certificate, or if the host
  points to a container name, the service does not move.
- **An access list** restricts a service by password, by address, or both. It is shared by all the services that use it.
- **HomeNetwork's history does not cover NPM**: a deleted host is recreated by hand.
- HomeNetwork chooses among the certificates already in NPM, it does not request new ones. When it changes a host, it does not touch the advanced configuration.

## Diagnostic

“Service” page, “Prepare a diagnostic”: gathers dnsmasq's files, the state of the service, the reverse proxies, the pending changes and a check of each declared name. Nothing is
sent: you read the folder, then download it as a ZIP or as a single text file. Accounts, passwords, tokens and DNS queries are never in it. MAC addresses are replaced with fake
ones, unless you ask otherwise. Your comments, on the other hand, are there as they are.

## Good to know

- **Deleting a lease** restarts dnsmasq (one second), because it keeps its leases in memory. The device keeps its address until its next renewal.
- **Use the IP address** when dnsmasq is stopped: the interface's name no longer resolves.
- **An administrator account controls the network, and the machines on the “Connections” page.** The interface runs as root. Do not expose it to the Internet.
- **Some dnsmasq lines can only be added over SSH**: those that run a program (`dhcp-script`, `dhcp-luascript`, `conf-script`), that change its account (`user`, `group`), or that
  read and write outside its usual folders (`/etc/dnsmasq*`, `/srv`, `/var/log`, `/var/lib/misc`…). Once in the file, the interface keeps them.
- **Over HTTP, the password travels in clear on the local network.** Behind a reverse proxy with HTTPS, it no longer does.
- **The home page without an account** answers on the server's IP address, on local names and on the names declared by dnsmasq or Nginx Proxy Manager. Under another domain name, it
  asks for a sign-in.
- Options passed in `DNSMASQ_OPTS` (`/etc/default/dnsmasq`) are not shown.

## Interface settings

`/etc/homenetwork/config.json`, then `systemctl restart homenetwork`. The defaults:

| Key | Default | Purpose |
|---|---|---|
| `listen`, `port` | `0.0.0.0`, `8053` | Address and port of the interface |
| `reverse_name` | `reverse` | DNS name of the first reverse proxy; after that, “Proxy” page |
| `direct_label` | `ip` | Label of the direct access: `name.ip.domain` |
| `managed_file` | `auto` | File for directives without a neighbour |
| `lease_file` | `auto` | Lease file |

## Uninstall

HomeNetwork can be removed on its own: dnsmasq then goes on with the same configuration. Step by step, with the return to the original configuration and what to check first:
[Uninstalling](INSTALLATION.md#uninstalling).

## Code

Comments are in French, names in English.

- `conf.py`: reading and editing dnsmasq's files (text only)
- `system.py`: everything asked of systemd (services, logs, separate programs); no other module calls it
- `store.py`: pending changes, applying, history, service, leases
- `dnsquery.py`: small DNS client for “Test”
- `diagnostic.py`: explanation of a test, diagnostic folder
- `users.py`, `otp.py`, `security.py`: accounts and roles, two-factor authentication, protection of the interface
- `setup.py`: guided setup
- `lang.py`, `look.py`: languages, default theme
- `presence.py`: looking for machines, over ARP then ping
- `devices.py`: record of devices already seen, machines outside DHCP, conflicts
- `ports.py`: monitored ports
- `dashboard.py`: home page tiles and icons
- `watch.py`: monitoring of services, and alerts
- `health.py`: disk, memory, DHCP range, upstream DNS, other DHCP server
- `notify.py`: sending of alerts through ntfy, email or a webhook
- `package.py`: dnsmasq version, search and update through apt
- `shell.py`, `preparer-ssh.sh`: SSH connections, keys and terminals
- `backup.py`: full export and import
- `address.py`: change of the server's address
- `npm.py`: reverse proxies and Nginx Proxy Manager API
- `services.py`: services behind the reverse proxy, DNS and NPM compared
- `update.py`: update from GitHub
- `credits.py`: dependencies, versions and licences
- `systemd.service`: the systemd unit
- `web.py`: API; `static/`: the page (JavaScript without dependencies), `static/lang/`: the translations, `static/themes.css`: the colours, `static/icons.js`: Lucide icons
  (ISC licence), reduced to those in use
- `tests/`: `python3 -m pytest` (dnsmasq must be installed); `tests/installation.sh debian:13` follows the installation guide in real empty machines (Docker)

## Dependencies

“About”, at the bottom of every page, lists them with the versions in place, their licences and a link.

**Provided by the system.** Python, Flask (with Werkzeug, Jinja2 and their libraries), Waitress, dnsmasq, OpenSSL, OpenSSH and iproute2 are Debian or Ubuntu packages. Their versions
are not pinned: `apt upgrade` fixes their security flaws without waiting for a new HomeNetwork. A stable Debian keeps the same main versions all its life. Each HomeNetwork version is
tested with those of Debian 12, and those that touch the installation, updates or export with Debian 13 as well:

| | Python | Flask | Werkzeug | Waitress | dnsmasq |
|---|---|---|---|---|---|
| Debian 12 | 3.11 | 2.2.2 | 2.2.2 | 2.1.2 | 2.90 |
| Debian 13 | 3.13 | 3.1.1 | 3.1.3 | 3.0.2 | 2.91 |

If a library ever prevented the interface from starting, dnsmasq would go on: it is a separate service. The diagnostic folder gives the versions.

**Shipped with HomeNetwork**, so that it works without the Internet: xterm.js (MIT), the Lucide icons (ISC, and MIT for those from Feather) and the Atkinson Hyperlegible fonts (OFL).
Their licence texts are in [licences.txt](homenetwork/static/licences.txt). To replace one of these files, also change its version in `credits.py` and its text there.

Service icons are not shipped: the server downloads the ones it needs from [dashboard-icons](https://github.com/homarr-labs/dashboard-icons). Logos belong to their owners.

## Licence

HomeNetwork is free software, under the [GNU GPL version 3 licence](LICENSE). Copyright (C) 2026 nipoutch.
It comes with no warranty at all. A modified version that you distribute must stay under the same licence, with its source code.
The [dependencies](#dependencies) keep their own. dnsmasq and Nginx Proxy Manager are independent projects.
