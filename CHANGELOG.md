# Versions

**English** | [Français](CHANGELOG.fr.md)

## 2.10.0-beta.4
Beta version.

- Notifications: a delay before an outage is announced, common, then individual for a machine, a port or a service (the clock next to the bell).
- A monitored port stops responding: its cell turns red on the map, and a red banner appears on every page. A monitored machine that is silent has stripes.
- Bells and delays can also be set in the details of an address.
- Update on a full disk: the interface could stay stopped, and going back to the stable version could lose data. Everything is now copied before it is replaced.
- Alerts: the length of an outage is counted from the first failure, and a DNS resolver installed on this server, such as Unbound, is monitored too.
- Deleting a free address also removes its bell. Alerts name a device after its fixed lease, even if it has not shown up yet.
- Notifications page: a “false” was displayed when there was no machine left to add.

## 2.10.0-beta.3
Beta version.

- ntfy: the access token is shown in clear while you enter it, and password managers no longer fill it with the HomeNetwork password. An incomplete token is refused at once.
- ntfy: three messages instead of one, for an unknown token, a missing write permission or a reverse proxy that blocks access.

## 2.10.0-beta.2
Beta version.

- New “Notifications” page, “Administration” menu: how, about what, and for which machines.
- Each channel has its switch, which cuts everything without losing its settings, and only receives what you tick.
- A bell per machine and per monitored port, on this page and in the right-click menu of an address. A silent machine is announced once, not port by port.
- New monitoring: upstream DNS servers, DHCP range almost full, other DHCP server, address conflict, disk, memory, server restart. It is on by default for the channels already
  set up.
- Services are chosen in the same place, without going through their tile.

## 2.10.0-beta.1
Beta version.

- Alerts through ntfy: server, topic, access token or account, priority. A notification on your phone, without an outside service.
- Alerts by email: TLS, STARTTLS or no encryption, with or without an account, and the settings of common providers already filled in.
- ntfy, email and webhook can be used alone or together. A failure of one does not hold the others, and each error is explained.
- A dnsmasq stop is announced even when names no longer resolve: HomeNetwork remembers the last address of your sending servers.
- Your webhook is kept as it is.
- Spanish and Italian: the texts of 2.9.0 now use the same form of address as the rest.

## 2.9.0
- Service page, “Versions offered”: “Stable”, or “Early adopter” to also receive the beta versions. Nothing changes for those who leave it alone.
- Before the first beta, HomeNetwork keeps its stable version and its data. “Go back to stable”, or `homenetwork stable` from the keyboard, restores both. The dnsmasq configuration is not touched.
- A beta that does not start is removed by itself, and the previous data is put back.
- `install.sh` refuses to replace a beta with an older version, and says what to do.
- Internal: everything asked of systemd is gathered in `system.py`.

## 2.8.2
- “About” lists the dependencies, with the versions in place, their licences and links.
- `static/licences.txt` gathers the licence texts of the files shipped with HomeNetwork. The notices of the Feather icons and of the Atkinson Hyperlegible Mono font were incomplete.
- The diagnostic folder gives the versions of the libraries.
- README: which dependencies, which versions are tested, what happens when they are updated.
- “User guide”, in “About”, opens the French one when the interface is in French.

## 2.8.1
- Full guide for updating and uninstalling, in `INSTALLATION.md`: remove HomeNetwork and keep dnsmasq, put the original configuration back, erase everything.
- Fixed: a server updated from version 2.7.0 or earlier could switch to English. It now always keeps French, until another language is chosen.
- Fixed: a new server where no language was chosen could switch to French after a restart.
- Importing an export from an earlier version keeps the language chosen on the new machine.

## 2.8.0
First public version, under the GPL version 3 licence.

- The interface speaks six languages: English, French, Spanish, Italian, German and Portuguese. Each account chooses its own in the menu under its name, “Language and
  colours”; the sign-in page has its menu too. Alerts, log, `homenetwork` command and SSH script follow the server's language.
- One file per language in `homenetwork/static/lang`: a translation is corrected without touching the code. `outils/langues.py` checks that nothing is missing.
- Six colour themes, in light and dark: orange, blue, turquoise, green, purple and slate. Per account, and as a default for the whole server.
- Guided setup: on a new installation, a walk-through opens at the first sign-in, in English, and first asks for the language. Simple mode (names and Internet, addresses,
  reverse proxy, home page, account, going live) or advanced, which adds listening interfaces, monitoring, alerts, lease time, second DNS server and cache.
- Every step can be skipped, and so can the whole. Left halfway, it resumes. Nothing changes on the network before the last step.
- The address range, gateway and DNS server are suggested from the machine's network. Before going live, HomeNetwork checks whether another DHCP server still answers, most often
  the router's, and says so.
- A server already in use keeps French and does not see the setup open.
- Installation takes one command, and updates are looked for without a GitHub token. A token saved earlier is erased from the server.
- The diagnostic's files have English names.
- Removed: the move from versions 1.x (`dnsfask`), and the import of their `.sh` exports. Version 2 imports exports from version 2.
