# Installing, updating and removing HomeNetwork

**English** | [Français](INSTALLATION.fr.md)

| I want to | Go to |
|---|---|
| install from an empty machine | [Prepare the machine](#1-prepare-the-machine), then follow the steps |
| update an installed HomeNetwork | [Updating](#updating) |
| save, or move to another machine | [Backup](#5-backup), [Starting from an export](#starting-from-an-export) |
| change the server's address | [Changing the address later](#changing-the-address-later) |
| solve a problem | [Troubleshooting](#troubleshooting) |
| remove it | [Uninstalling](#uninstalling) |

From an empty machine to a running network, in about half an hour. Everything is done as root on a Debian 12 or 13 (13 is recommended). Ubuntu works too, with
[one more step](#port-53-in-use-on-ubuntu).

**Do you have a HomeNetwork export?** Do steps 1 and 2, then go to [Starting from an export](#starting-from-an-export).

The examples use these values. Replace them with your own:

| Example | What it is |
|---|---|
| `192.168.1.2` | address of the HomeNetwork machine, static and outside the DHCP range |
| `192.168.1.1` | your router, the network's gateway |
| `192.168.1.50` to `192.168.1.199` | addresses handed out to devices |
| `home.lan` | your local domain |

## 1. Prepare the machine

### A Proxmox container (LXC)

1. Storage `local`, “CT Templates”, “Templates”: download `debian-13-standard`.
2. “Create CT”, with these settings:

| Setting | Value |
|---|---|
| Unprivileged container | ticked |
| Nesting | ticked: Debian 13 needs it, otherwise the console may stay black |
| Disk, processor, memory | 4 GB, 1 core, 512 MB |
| IPv4 | Static, `192.168.1.2/24`, gateway `192.168.1.1` |
| DNS server | a public DNS server, for example `1.1.1.1` |

3. In “Options”, turn on “Start at boot”: without this machine, the house has no DNS.
4. Start it and open its console, as root.

The public DNS server is only for this machine. It can then update itself even when dnsmasq is stopped.

If Proxmox answers “unsupported debian version”, update it: you need `pve-container` 5.3.1 on Proxmox 8, or 6.0.10 on Proxmox 9.

### A virtual machine or a PC

Install Debian without a desktop, give it a static address, then become root with `su -` or `sudo -i`.

## 2. Install everything

In the machine's console, as root:

    apt update && apt install -y curl
    curl -fsSL https://raw.githubusercontent.com/nipoutch/HomeNetwork/main/installer.sh | bash

It asks for the password of the `admin` account and does the rest: git, the sources, dnsmasq, the interface and their packages.
Would you rather read before running? Download [installer.sh](installer.sh), then `bash installer.sh`.

It only installs what is missing:

| Package | Purpose |
|---|---|
| `git`, `ca-certificates` | fetch the sources |
| `dnsmasq` | DNS and DHCP server |
| `python3-flask`, `python3-waitress` | the web interface (Python comes with them) |
| `iproute2` | read the addresses and network cards |
| `openssl` | encrypted export |
| `openssh-client` | SSH terminals in the browser |

It then copies the program to `/opt/homenetwork`, creates the `homenetwork` service and keeps a copy of the original dnsmasq configuration. At the end, it
prints the address:

    Ready: http://192.168.1.2:8053 (account: admin)

At this point nothing has changed for the house: dnsmasq answers DNS, but hands out no address.

You can run the script again later without risk: it updates, and keeps accounts, settings and history.

## 3. First settings

Open `http://192.168.1.2:8053` and sign in. The **guided setup** opens by itself, in English. It first asks for your language, then for the mode (you can also
choose the colours there):

| Mode | Steps |
|---|---|
| Simple | names and Internet, addresses (DHCP), reverse proxy, home page, your account, going live |
| Advanced | the same, plus listening interfaces, monitoring, alerts and more DNS and DHCP options |

Values are suggested from the machine's network: check them, then “Continue”. “Skip this step” changes nothing there, “Skip the rest” closes the setup. You can switch
modes on the way without losing anything. **Nothing changes on the network before the last step.**

If you leave halfway, a reminder offers to resume. The setup also reopens from the “Administration” menu. Everything it sets is also on the Settings, Network, Proxy
and Service pages.

Do you have an export from another HomeNetwork? The same screen offers to import it: see [Starting from an export](#starting-from-an-export).

## 4. Move the house to dnsmasq

Two DHCP servers on the same network get in each other's way: the router's must stop just before. This is the last step of the setup.

1. HomeNetwork looks for other DHCP servers and gives their address. Turn off the router's, in its own interface. Devices keep their address for now.
2. “Check again”, then “Go live”. If dnsmasq refuses to start, the old configuration is restored.
3. Turn a phone's Wi-Fi off and on again. It should appear on the **Network** page, with a lease.
4. **DNS** page, “Test” button: look up a public name, then a local one.

If the router keeps DHCP (“No, the router keeps doing it”), enter this server's address as the DNS server in the router's interface.

To go back: turn the router's DHCP on again, then stop dnsmasq with `systemctl disable --now dnsmasq`.

What remains is static leases (click an address, **Network** page) and names (**DNS** page), described in the [README](README.md).

## 5. Backup

**Service** page, “Export the configuration”. The file contains everything, encrypted with your passphrase. Keep it somewhere else than on this machine, and
make a new one after each important change. Without the passphrase, it is useless. “Import a configuration”, in the same place, restores it.

## Updating

**From the interface.** **Service** page, “HomeNetwork update”: a new version is looked for once a day, and “Check for updates” looks at once. Installing takes about ten seconds.
dnsmasq keeps running, and accounts, settings and history are kept. If the new version does not start, the old one is put back by itself. Afterwards, “Go back to…” returns
to the previous version.

**From the console**, as root, if the interface no longer opens or cannot reach GitHub. It is the installation command: run again, it updates.

    curl -fsSL https://raw.githubusercontent.com/nipoutch/HomeNetwork/main/installer.sh | bash

**Beta versions.** “Versions offered”, in the same place: “Stable” (the default) or “Early adopter”, which also offers the beta versions, such as `2.10.0-beta.1`. Changing this
setting installs nothing. To leave the beta versions:

- without losing anything: choose “Stable”. The beta stays in place until the next stable version;
- at once: “Go back to stable…”. HomeNetwork returns to its stable version and to its data from before the first beta. Whatever was set in the interface since then is lost,
  accounts included; the dnsmasq configuration and its leases do not change. If the interface no longer opens, as root:

      homenetwork stable

**The system and dnsmasq.** Debian is updated as usual, with `apt update && apt upgrade`. dnsmasq can also be updated from the **Service** page, which first tries your
configuration with the new version.

## Changing the address later

1. Give the machine its new address: same network, outside the DHCP range. In Proxmox: container, “Network”, `eth0`.
2. Open the interface at the new address, port 8053. A banner reports the change.
3. “Adapt the configuration”, then “Apply and restart”.
4. Follow the list on screen: devices set by hand, Nginx Proxy Manager, SSH keys.

Devices have no DNS between steps 1 and 3: do them one after the other.

## Starting from an export

For a lost machine, new hardware, or a move to a new Debian version.

1. **Export.** On the old machine, if it still runs: **Service** page, “Export the configuration”. Do it at the last moment, to have the latest leases.
2. **New machine.** Do steps 1 and 2. If the old one still runs, give the new one another free address, for example `192.168.1.250`. The password asked for during the
   installation is only used until the import.
3. **Import.** Open `http://192.168.1.250:8053`, **Service** page, “Import a configuration”. Choose the file and enter its passphrase.
4. **Address.** If it is not the old server's, choose:

| Choice | What happens | What is left for you to do |
|---|---|---|
| **Take the old one** (recommended) | The configuration stays the same. dnsmasq waits. | Switch off the old machine, then give its address to the new one. dnsmasq starts by itself. |
| **Keep the new one** | The old address is replaced everywhere in the configuration and names. | Switch off the old machine, click “Start” at the top of the page, then change the address wherever it is written by hand. |

5. **Sign in.** The interface restarts and shows a report. Then sign in with your usual accounts, those of the old server.

Taking the old address is the simplest: devices see no difference. If you keep the new one, think of the devices and servers set by hand, of the Nginx Proxy Manager host
that leads to HomeNetwork, and of SSH keys accepted only from the old address. The report repeats this list. DHCP ranges and static leases do not change: the new
address must be on the same network, outside the range.

During the change:

- open Proxmox **by its IP address**: names stop answering for a minute or two;
- turn off automatic start on the old machine, and turn it on for the new one;
- to go back, switch off the new one and start the old one again.

The export does not contain the machine's Linux accounts, its SSH keys, its cron jobs or other installed software. In Proxmox, also think of backing up the new container.

## Troubleshooting

| What happens | What to do |
|---|---|
| “git could not be installed” or “the packages could not be installed” | The machine has no Internet access, or no DNS. Try `ping 1.1.1.1`, then `ping deb.debian.org`. Without DNS: `echo 'nameserver 1.1.1.1' > /etc/resolv.conf` |
| Black console in Proxmox | Turn on “Nesting” in the container's options, then restart it. |
| “dnsmasq is installed but does not start” | Port 53 is often in use, above all on Ubuntu: see below. Otherwise: `journalctl -u dnsmasq -n 30` |
| The page does not open | `systemctl status homenetwork`, then `journalctl -u homenetwork -n 30` |
| A device ignores your local names | It uses another DNS server: the phone's private DNS, a VPN, or a DNS server announced over IPv6 by the router. |
| `admin` password lost | `homenetwork passwd` on the machine. |
| Two-factor phone lost | `homenetwork otp-reset` on the machine, then turn it on again in the menu under your name. |
| “Wrong passphrase, or damaged file” | It is the one chosen for the export, not the account password. Otherwise copy the file again, without opening it in an editor. |
| The import gives no answer | `journalctl -u homenetwork -u homenetwork-import -n 50` |

### Port 53 in use on Ubuntu

`systemd-resolved` holds port 53 and prevents dnsmasq from starting. As root:

    mkdir -p /etc/systemd/resolved.conf.d
    printf '[Resolve]\nDNSStubListener=no\n' > /etc/systemd/resolved.conf.d/homenetwork.conf
    ln -sf /run/systemd/resolve/resolv.conf /etc/resolv.conf
    systemctl restart systemd-resolved
    systemctl restart dnsmasq

## Uninstalling

Everything is done as root. Each step can be done without the following ones.

**First, think of the house.** If dnsmasq hands out the addresses, turn the router's DHCP server back on before stopping dnsmasq. Otherwise devices lose their address, then
the Internet. Turn a phone's Wi-Fi off and on again: it should get its address from the router. If the router announces this server as DNS, change that too.

**To be able to come back**, make an export first (**Service** page) and keep it elsewhere.

**Is the container only for HomeNetwork?** Once the router has taken over, stop the container and delete it in Proxmox: nothing else to do here, except
[what remains elsewhere](#what-remains-elsewhere).

### Remove HomeNetwork, keep dnsmasq

    systemctl disable --now homenetwork
    rm -rf /opt/homenetwork /etc/homenetwork
    rm -f /etc/systemd/system/homenetwork.service /usr/local/sbin/homenetwork
    systemctl daemon-reload

dnsmasq goes on with the same configuration, the same names and the same leases. The data stays in `/var/lib/homenetwork`: installing HomeNetwork again finds the accounts
and history there.

### Put dnsmasq's original configuration back

Optional. It returns to the configuration that was there before HomeNetwork was installed, and drops everything set since then: ranges, static leases, names. The current one is first
copied to `/root`.

    cp -a /etc/dnsmasq.conf /etc/dnsmasq.d /root/
    rm -f /etc/dnsmasq.d/90-interface.conf
    tar -C / -xzf /var/lib/homenetwork/configuration-origine.tar.gz etc/dnsmasq.conf etc/dnsmasq.d
    dnsmasq --test && systemctl restart dnsmasq

On a dnsmasq that was installed along with HomeNetwork, this is Debian's configuration: it answers DNS and hands out no address.

### Erase HomeNetwork's data

Permanent: accounts, history, SSH passwords and private keys, link with Nginx Proxy Manager, and the copy of the original configuration.

    rm -rf /var/lib/homenetwork /var/lib/homenetwork.avant-*

### Remove dnsmasq as well

Only if nothing else uses these packages on this machine. This also deletes its configuration.

    systemctl disable --now dnsmasq
    apt purge -y dnsmasq dnsmasq-base python3-flask python3-waitress
    apt autoremove -y
    rm -rf /etc/dnsmasq.d

Then look at `/etc/resolv.conf`: it must name a DNS server that still exists, for example the router, and not this machine.

### Give port 53 back on Ubuntu

Only if you had freed it for dnsmasq:

    rm /etc/systemd/resolved.conf.d/homenetwork.conf
    ln -sf ../run/systemd/resolve/stub-resolv.conf /etc/resolv.conf
    systemctl restart systemd-resolved

### What remains elsewhere

| Where | What to remove |
|---|---|
| Machines where HomeNetwork installed an SSH key | `/etc/sudoers.d/zz-ssh-ACCOUNT` (root rights), `/etc/ssh/sshd_config.d/10-ACCOUNT.conf` if it exists, the line of its key in `~/.ssh/authorized_keys` (it ends with `homenetwork` if HomeNetwork created the key), and the account itself if it was created for this |
| Nginx Proxy Manager | the user created for HomeNetwork, and the host that led to it. The other hosts keep working. |
| Devices and servers set by hand | this server's address, wherever it is entered as DNS |
| n8n or another alert tool | the webhook |
