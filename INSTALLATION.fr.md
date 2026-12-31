# Installer HomeNetwork depuis zéro

[English](INSTALLATION.md) | **Français**

De la machine vide au réseau qui tourne. Comptez une demi-heure. Tout se fait en root sur une Debian 12 ou 13 (la 13 est conseillée) ; Ubuntu
convient aussi, avec [une étape de plus](#dépannage).

**Vous avez un export de HomeNetwork ?** Faites les étapes 1 et 2, puis passez à [Repartir d'un export](#repartir-dun-export).

Les exemples utilisent ces valeurs, à remplacer par les vôtres :

| Exemple | Ce que c'est |
|---|---|
| `192.168.1.2` | adresse de la machine HomeNetwork, fixe et hors de la plage DHCP |
| `192.168.1.1` | votre box, passerelle du réseau |
| `192.168.1.50` à `192.168.1.199` | adresses distribuées aux appareils |
| `maison.lan` | votre domaine local |

## 1. Préparer la machine

### Un conteneur Proxmox (LXC)

1. Stockage `local`, « CT Templates », « Templates » : téléchargez `debian-13-standard`.
2. « Create CT », avec ces réglages :

| Réglage | Valeur |
|---|---|
| Unprivileged container | coché |
| Nesting | coché : Debian 13 en a besoin, sans quoi la console peut rester noire |
| Disque, processeur, mémoire | 4 Go, 1 cœur, 512 Mo |
| IPv4 | Static, `192.168.1.2/24`, passerelle `192.168.1.1` |
| DNS server | un DNS public, par exemple `1.1.1.1` |

3. Dans « Options », activez « Start at boot » : sans cette machine, la maison n'a plus de DNS.
4. Démarrez-le et ouvrez sa console, en root.

Le DNS public ne sert qu'à cette machine. Elle peut ainsi se mettre à jour même quand dnsmasq est arrêté.

Si Proxmox répond « unsupported debian version », mettez-le à jour : il faut `pve-container` 5.3.1 sur Proxmox 8, ou 6.0.10 sur Proxmox 9.

### Une machine virtuelle ou un PC

Installez Debian sans bureau, donnez-lui une adresse fixe, puis passez root avec `su -` ou `sudo -i`.

## 2. Tout installer

Dans la console de la machine, en root :

    apt update && apt install -y curl
    curl -fsSL https://raw.githubusercontent.com/nipoutch/HomeNetwork/main/installer.sh | bash

Il parle anglais, demande le mot de passe du compte `admin` et s'occupe du reste : git, les sources, dnsmasq, l'interface et leurs paquets.
Vous préférez lire avant de lancer ? Téléchargez [installer.sh](installer.sh), puis `bash installer.sh`.

Il installe seulement ce qui manque :

| Paquet | Rôle |
|---|---|
| `git`, `ca-certificates` | récupérer les sources |
| `dnsmasq` | serveur DNS et DHCP |
| `python3-flask`, `python3-waitress` | l'interface web (Python vient avec) |
| `iproute2` | lecture des adresses et des cartes réseau |
| `openssl` | export chiffré |
| `openssh-client` | terminaux SSH dans le navigateur |

Il copie ensuite le programme dans `/opt/homenetwork`, crée le service `homenetwork` et garde une copie de la configuration dnsmasq d'origine. À la fin, il
affiche l'adresse :

    Ready: http://192.168.1.2:8053 (account: admin)

À ce stade, rien n'a changé pour la maison : dnsmasq répond au DNS, mais ne distribue aucune adresse.

On peut relancer le script plus tard sans risque : il met à jour et garde comptes, réglages et historique.

## 3. Premiers réglages

Ouvrez `http://192.168.1.2:8053` et connectez-vous. La **configuration guidée** s'ouvre toute seule, en anglais. Elle demande d'abord votre langue, puis le mode (vous
pouvez aussi y choisir les couleurs) :

| Mode | Étapes |
|---|---|
| Simple | noms et Internet, adresses (DHCP), reverse proxy, page d'accueil, votre compte, mise en service |
| Avancé | les mêmes, avec les interfaces d'écoute, la surveillance, les alertes et des options de DNS et de DHCP en plus |

Les valeurs sont proposées d'après le réseau de la machine : vérifiez-les, puis « Continuer ». « Passer cette étape » n'y change rien, « Passer tout le reste » ferme
l'assistant. On change de mode en route sans rien perdre. **Rien ne change sur le réseau avant la dernière étape.**

Si vous quittez en route, un rappel propose de reprendre. L'assistant se rouvre aussi par le menu « Administration ». Tout ce qu'il règle est également dans les pages
Réglages, Réseau, Proxy et Service.

Vous avez l'export d'un autre HomeNetwork ? Le même écran propose de l'importer : voir [Repartir d'un export](#repartir-dun-export).

## 4. Passer la maison sur dnsmasq

Deux serveurs DHCP sur un même réseau se gênent : celui de la box doit s'arrêter juste avant. C'est la dernière étape de l'assistant.

1. HomeNetwork cherche les autres serveurs DHCP et donne leur adresse. Désactivez celui de la box, dans son interface. Les appareils gardent leur adresse pour l'instant.
2. « Vérifier de nouveau », puis « Mettre en service ». Si dnsmasq refuse de démarrer, l'ancienne configuration est remise.
3. Coupez puis rallumez le Wi-Fi d'un téléphone. Il doit apparaître dans la page **Réseau**, avec un bail.
4. Page **DNS**, bouton « Tester » : cherchez un nom public, puis un nom local.

Si la box garde le DHCP (« Non, la box continue »), indiquez dans son interface l'adresse de ce serveur comme DNS.

Pour revenir en arrière : réactivez le DHCP de la box, puis arrêtez dnsmasq avec `systemctl disable --now dnsmasq`.

Restent les baux fixes (clic sur une adresse, page **Réseau**) et les noms (page **DNS**), décrits dans le [README](README.fr.md).

## 5. Mises à jour et sauvegarde

**Mises à jour.** HomeNetwork cherche une nouvelle version chaque jour et l'installe quand vous le demandez, page
**Service**. Debian, elle, se met à jour comme d'habitude : `apt update && apt upgrade`.

**Sauvegarde.** Page **Service**, « Exporter la configuration ». Le fichier contient tout, chiffré par votre phrase de passe. Gardez-le ailleurs que sur
cette machine, et refaites-en un après chaque changement important. Sans la phrase de passe, il est inutilisable. « Importer une configuration », au même
endroit, le remet en place.

## Changer l'adresse plus tard

1. Donnez la nouvelle adresse à la machine : même réseau, hors de la plage DHCP. Dans Proxmox : conteneur, « Network », `eth0`.
2. Ouvrez l'interface à la nouvelle adresse, port 8053. Un bandeau signale le changement.
3. « Adapter la configuration », puis « Appliquer et redémarrer ».
4. Suivez la liste affichée : appareils réglés à la main, Nginx Proxy Manager, clés SSH.

Les appareils n'ont plus de DNS entre les étapes 1 et 3 : enchaînez-les.

## Repartir d'un export

Pour une machine perdue, un nouveau matériel, ou un passage à une nouvelle version de Debian.

1. **Export.** Sur l'ancienne machine, si elle tourne encore : page **Service**, « Exporter la configuration ». Faites-le au dernier moment, pour avoir
   les derniers baux.
2. **Machine neuve.** Faites les étapes 1 et 2. Si l'ancienne tourne encore, donnez à la neuve une autre adresse libre, par exemple `192.168.1.250`. Le mot
   de passe demandé à l'installation ne sert que jusqu'à l'import.
3. **Import.** Ouvrez `http://192.168.1.250:8053`, page **Service**, « Importer une configuration ». Choisissez le fichier et donnez sa phrase de passe.
4. **Adresse.** Si elle n'est pas la même que celle de l'ancien serveur, choisissez :

| Choix | Ce qui se passe | Ce qu'il vous reste à faire |
|---|---|---|
| **Reprendre l'ancienne** (conseillé) | La configuration reste identique. dnsmasq attend. | Éteignez l'ancienne machine, puis donnez son adresse à la neuve. dnsmasq démarre tout seul. |
| **Garder la nouvelle** | L'ancienne adresse est remplacée partout dans la configuration et les noms. | Éteignez l'ancienne machine, cliquez sur « Démarrer » en haut de la page, puis changez l'adresse partout où elle est écrite à la main. |

5. **Connexion.** L'interface redémarre et affiche un compte rendu. Connectez-vous ensuite avec vos comptes habituels, ceux de l'ancien serveur.

Reprendre l'ancienne adresse est le plus simple : les appareils ne voient aucune différence. En gardant la nouvelle, il faut penser aux appareils et
serveurs réglés à la main, à la redirection de Nginx Proxy Manager vers HomeNetwork, et aux clés SSH acceptées seulement depuis l'ancienne adresse. Le
compte rendu rappelle cette liste. Les plages DHCP et les baux fixes ne changent pas : la nouvelle adresse doit être sur le même réseau, hors de la plage.

Pendant le changement :

- ouvrez Proxmox **par son adresse IP** : les noms ne répondent plus pendant une à deux minutes ;
- retirez le démarrage automatique de l'ancienne machine, et activez celui de la neuve ;
- pour revenir en arrière, éteignez la neuve et rallumez l'ancienne.

L'export ne contient pas les comptes Linux de la machine, ses clés SSH, ses tâches cron ni les autres logiciels installés. Côté Proxmox, pensez aussi à
la sauvegarde du nouveau conteneur.

## Dépannage

| Ce qui se passe | Quoi faire |
|---|---|
| « git could not be installed » ou « the packages could not be installed » | La machine n'a pas Internet, ou pas de DNS. Essayez `ping 1.1.1.1` puis `ping deb.debian.org`. Sans DNS : `echo 'nameserver 1.1.1.1' > /etc/resolv.conf` |
| Console noire dans Proxmox | Activez « Nesting » dans les options du conteneur, puis redémarrez-le. |
| « dnsmasq is installed but does not start » | Le port 53 est souvent pris, surtout sur Ubuntu : voir ci-dessous. Sinon : `journalctl -u dnsmasq -n 30` |
| La page ne s'ouvre pas | `systemctl status homenetwork`, puis `journalctl -u homenetwork -n 30` |
| Un appareil ignore vos noms locaux | Il utilise un autre DNS : DNS privé du téléphone, VPN, ou DNS annoncé en IPv6 par la box. |
| Mot de passe `admin` perdu | `homenetwork passwd` sur la machine. |
| Téléphone de la double authentification perdu | `homenetwork otp-reset` sur la machine, puis la réactiver dans le menu à votre nom. |
| « Phrase de passe incorrecte, ou fichier abîmé » | Celle choisie à l'export, pas le mot de passe du compte. Sinon, copiez de nouveau le fichier, sans l'ouvrir dans un éditeur. |
| L'import reste sans réponse | `journalctl -u homenetwork -u homenetwork-import -n 50` |

### Port 53 occupé sur Ubuntu

`systemd-resolved` occupe le port 53 et empêche dnsmasq de démarrer. En root :

    mkdir -p /etc/systemd/resolved.conf.d
    printf '[Resolve]\nDNSStubListener=no\n' > /etc/systemd/resolved.conf.d/homenetwork.conf
    ln -sf /run/systemd/resolve/resolv.conf /etc/resolv.conf
    systemctl restart systemd-resolved
    systemctl restart dnsmasq
