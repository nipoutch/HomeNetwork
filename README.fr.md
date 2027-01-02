# HomeNetwork

[English](README.md) | **Français**

Interface web pour dnsmasq et Nginx Proxy Manager, pour la maison ou un petit bureau : baux DHCP, baux fixes, enregistrements DNS, plan du réseau, services
publiés, page d'accueil, alertes et terminaux SSH. Elle s'installe sur la machine qui fait tourner dnsmasq (Debian ou Ubuntu avec systemd) et travaille
directement sur ses fichiers, sans base de données. Elle parle français, anglais, espagnol, italien, allemand et portugais.

## Installer

Sur une Debian ou une Ubuntu, même vide, en root :

    apt update && apt install -y curl
    curl -fsSL https://raw.githubusercontent.com/nipoutch/HomeNetwork/main/installer.sh | bash

Le script installe git, récupère les sources, puis installe dnsmasq, l'interface et leurs paquets. Un dnsmasq déjà en place est gardé, avec sa configuration.
**Guide complet : [INSTALLATION.fr.md](INSTALLATION.fr.md)** (conteneur Proxmox, premiers réglages, passage de la maison sur dnsmasq, mises à jour, export, dépannage, désinstallation).
`install.sh` peut aussi se lancer seul, depuis une copie du dépôt.

Puis ouvrir `http://ADRESSE-IP:8053` et se connecter avec le compte `admin`, dont le mot de passe est demandé
à l'installation. Une configuration guidée s'ouvre alors : elle demande d'abord la langue, puis propose un mode simple ou avancé ; chaque étape peut être passée. On peut relancer ces scripts sans risque : comptes, historique et réglages sont gardés.

| Où | Quoi |
|---|---|
| `/opt/homenetwork` | le programme |
| `/etc/homenetwork/config.json` | adresse, port et emplacements |
| `/var/lib/homenetwork` | comptes, historique, modifications en attente, reverse proxies, connexions SSH |
| service `homenetwork` | `systemctl status homenetwork`, `journalctl -u homenetwork` |
| commande `homenetwork` | `passwd`, `otp-reset`, `export`, `import` |

## Mettre à jour

Depuis l'interface : page « Service », « Mise à jour de HomeNetwork ». Une nouvelle version est cherchée une fois par jour et ne s'installe que si vous le
demandez. Si elle ne démarre pas, l'ancienne est remise automatiquement. À la main : relancer la commande d'installation. Détails : [Mettre à jour](INSTALLATION.fr.md#mettre-à-jour).

Au même endroit, « Early adopter » propose aussi les versions d'essai, avec les nouveautés en avance. Vos données sont gardées avant la première, pour pouvoir revenir à la version stable.

**dnsmasq lui-même** : page « Service », « Version de dnsmasq ». Une fois par jour, HomeNetwork lance `apt-get update` et regarde si les dépôts du système ont un
paquet plus récent. Si oui, il le télécharge à part et lui fait lire la configuration en service. « Mettre à jour dnsmasq » télécharge tout, refait cet essai,
puis installe : le DNS et le DHCP s'arrêtent quelques secondes. Les fichiers de configuration ne sont pas remplacés. Si dnsmasq ne repart pas, l'ancien paquet
est remis, à condition que les dépôts l'aient encore. Debian corrige les failles sans changer le numéro principal : dnsmasq 2.91 vient avec Debian 13. Il faut
que dnsmasq vienne d'un paquet Debian ou Ubuntu.

Pour publier une version : changer `VERSION` dans `homenetwork/__init__.py`, ajouter sa section dans `CHANGELOG.md` (anglais) et `CHANGELOG.fr.md`, puis pousser
sur `main`. GitHub Actions lance les contrôles nécessaires à ce changement ([outils/CONTROLES.md](outils/CONTROLES.md)) puis crée la Release. Toute personne qui
peut publier sur ce dépôt peut donc faire tourner du code en root sur les serveurs : protégez le compte GitHub par une double authentification.

## Langues et couleurs

Menu à votre nom, « Langue et couleurs » : six langues, six thèmes de couleur, chacun en clair ou en sombre. Le choix est celui du compte. Un administrateur peut aussi en
faire le défaut du serveur : page de connexion, accueil sans compte, alertes, journal, et comptes qui n'ont rien choisi. La page de connexion a son propre choix de langue.

**Corriger une traduction.** Une langue, un fichier : `homenetwork/static/lang/fr.json`, `en.json`, `es.json`, `it.json`, `de.json` et `pt.json`. Chaque ligne donne le
texte français du code, qui sert de clé, puis ce qui s'affiche :

    "Appliquer et redémarrer": "Apply and restart",

Changez la partie de droite seulement, en gardant les repères comme `{0}`. `fr.json` sert aussi : sa partie de droite corrige le français. Pour essayer sur un serveur,
modifiez le fichier dans `/opt/homenetwork/homenetwork/static/lang` puis `systemctl restart homenetwork` ; la prochaine mise à jour le remplacera, d'où l'intérêt de
proposer la correction sur GitHub.

`python3 outils/langues.py` vérifie que rien ne manque. Après avoir ajouté un texte dans le code (`_("…")` en JavaScript, `T("…")` en Python), `--ajouter` l'inscrit dans
chaque fichier, à traduire. Une nouvelle langue demande un fichier, plus une entrée dans `LANGS` (`lang.py` et `static/lang.js`). Un nouveau thème se déclare dans
`static/themes.css`, `look.py` et `app.js`.

## Comptes

Chacun règle le sien (nom affiché, mot de passe) dans le menu à son nom, en haut à droite. La page « Comptes », menu « Administration », permet d'en ajouter d'autres, avec deux rôles :

- **Administrateur** : tout, y compris la gestion des comptes.
- **Lecture seule** : voit tout, ne change rien (sauf son propre mot de passe).

Un mot de passe fait au moins 12 caractères. Il est redemandé (ou un code, avec la double authentification), s'il n'a pas été tapé depuis dix minutes, avant ce qui donne un accès durable ou fait sortir
des secrets : comptes, export et import, connexions, identifiants et clés SSH, identité d'une machine qui a changé, adresse de Nginx Proxy Manager. Ouvrir un terminal ne le redemande pas.
Après cinq essais ratés, une adresse attend 30 secondes, puis deux fois plus à chaque nouvel échec, jusqu'à quinze minutes. Connexions et refus sont dans
`journalctl -u homenetwork`. « Mon compte » montre les autres sessions ouvertes et permet de les fermer.

Mot de passe `admin` perdu : `homenetwork passwd` sur le serveur. Pour un autre compte : `homenetwork passwd NOM`
(s'il n'existe pas, il est créé en administrateur). Les mots de passe sont stockés hachés
dans `/var/lib/homenetwork/users.json`.

**Double authentification.** Menu à votre nom, « Double authentification » : un QR code à lire avec une application (Aegis, Google Authenticator, Bitwarden…), puis
un premier code pour vérifier. Ensuite, un code à six chiffres est demandé à chaque connexion, et à la place du mot de passe avant les actions sensibles. Les
codes dépendent de l'heure : celles du serveur et du téléphone doivent être justes, à 30 secondes près. Le secret est dans `users.json`, lisible par root
seulement, et suit dans l'export complet.

Téléphone perdu : `homenetwork otp-reset` sur le serveur, en root, retire la double authentification du compte `admin` et ferme ses sessions. Pour un autre
compte : `homenetwork otp-reset NOM`. On se connecte alors avec le mot de passe seul, et on la réactive avec le nouveau téléphone.

## Ce qui se passe quand on modifie quelque chose

1. La modification est mise en attente. Rien ne change dans `/etc`, et `dnsmasq --test` la vérifie aussitôt.
2. « Appliquer et redémarrer » écrit les fichiers et redémarre dnsmasq.
3. Si dnsmasq ne redémarre pas, les anciens fichiers sont remis et le service est relancé.

Seules les lignes concernées sont réécrites : commentaires et ordre sont conservés. Une nouvelle directive se range
à côté de ses semblables ; s'il n'y en a aucune, elle va dans `90-interface.conf` (ou `dnsmasq.conf` sans conf-dir).

## Accueil

C'est une option : menu « Administration », « Activer l'accueil ». HomeNetwork s'ouvre alors dessus, et un clic sur « HomeNetwork », en haut à gauche, y ramène.

Une tuile par hôte actif de Nginx Proxy Manager ; un nouveau service y apparaît tout seul. Menu « Administration », « Personnaliser l'accueil » sert à ranger, renommer ou
retirer les tuiles, à en ajouter, et à choisir si une tuile passe par le reverse proxy ou ouvre le service directement. La disposition est la même pour tous les comptes ; seul un administrateur la change.

L'accueil se voit sans compte : toute personne qui peut ouvrir HomeNetwork lit le nom, l'adresse et l'état des services affichés. Les autres
pages demandent de se connecter. Ne publiez donc pas HomeNetwork sur Internet sans liste d'accès.

Pour les icônes, le serveur ouvre une fois la page de chaque service, sans s'y connecter, afin de reconnaître le logiciel. S'il le
reconnaît, il télécharge l'icône dans la bibliothèque [dashboard-icons](https://github.com/homarr-labs/dashboard-icons) (chez
GitHub, qui voit donc le nom du logiciel). Sinon il prend celle du site.

L'accueil a plusieurs pages. Celle de base montre tous les services, « En panne » ceux qui ne répondent pas. On peut en ajouter, avec une règle au
choix : en panne, choisis à la main, ou contenant un mot. Une tuile retirée de la page de base reste sur les pages où on l'a choisie.

La pastille d'une tuile dit si le service répond. Chaque minute, le serveur ouvre l'adresse directe de chaque service affiché : toute réponse
suffit, même « connectez-vous » ; une erreur 5xx ou un silence, deux fois de suite, est une panne.

Avec « Personnaliser l'accueil », une tuile se déplace à la souris, et s'agrandit par son coin en bas à droite, sur plusieurs colonnes et plusieurs lignes.
Les tuiles se rangent sans laisser de trou. « Disposition » règle le nombre de colonnes et de lignes, et leur taille en pixels. Avec des lignes limitées, les tuiles en trop
passent sur une autre feuille. Un téléphone garde une seule colonne.

« Ajouter », dans la même barre, propose :

- **un service de votre réseau**, vérifié chaque minute comme les autres ;
- **un lien vers un site**, sans voyant ni alerte. Le serveur ouvre la page une fois, pour trouver son icône ;
- **l'heure et la date** : l'une, l'autre ou les deux, avec leur format, les secondes, le numéro de la semaine et le fuseau horaire. L'heure est celle de l'appareil qui
  affiche la page. On peut en mettre plusieurs ;
- **un groupe de tuiles** : un cadre, avec ou sans titre. On y fait glisser des tuiles, ou on les choisit dans « Modifier ». Il se déplace par son titre et s'agrandit par
  son coin ; il est toujours assez haut pour ses tuiles. Un groupe appartient à une page, et une tuile à un seul groupe par page. Pas de groupe sur les pages automatiques.

Une tuile a un titre et une ligne dessous. « Disposition » dit ce qu'elles affichent d'office : le nom DNS (`photo`), le nom complet (`photo.maison.lan`), le produit
(`Immich`), ou rien pour la ligne du dessous. Le crayon d'une tuile lui donne son propre choix, un texte à vous, le nom d'un produit que HomeNetwork n'a pas reconnu, et une
couleur de fond. Les groupes ont aussi la leur. Les teintes proposées suivent le thème ; une couleur libre reste la même dans les deux.

« Désactiver l'accueil », même menu : HomeNetwork s'ouvre sur Réseau et tout demande un compte. Les tuiles sont gardées. Leurs services ne sont plus testés,
sauf si un canal d'alerte est réglé.

## Le fichier /etc/hosts et Proxmox

Dans un conteneur, Proxmox réécrit à chaque démarrage les lignes de `/etc/hosts` entre `BEGIN PVE` et `END PVE`. dnsmasq lit ce fichier et répond donc
aux noms qui s'y trouvent, sans qu'on puisse les modifier durablement. Page Réglages, « Reprendre ces noms dans dnsmasq et ne plus lire le fichier »
ajoute `no-hosts` et un `host-record` par machine. Les noms posés sur 127.x restent à la machine. Le fichier n'est pas modifié ; « Le lire de
nouveau » revient en arrière.

## Ports surveillés

Clic droit sur une adresse du plan, « Surveiller des ports » : à la main (`22, 8080, 5000-5003`) ou à partir d'une liste toute prête, dont on retire
ensuite ce qui ne sert pas. « Listes de ports », menu « Administration », gère ces listes ; en changer une ne touche pas aux machines déjà réglées.

Chaque minute, ce serveur ouvre une connexion TCP vers chaque port, et la referme :

| État | Ce que cela veut dire |
|---|---|
| ouvert | le service accepte la connexion |
| fermé | la machine est en ligne, mais refuse la connexion : le service est sans doute arrêté |
| sans réponse | rien ne revient : service bloqué, pare-feu, ou machine hors ligne |

L'UDP n'est pas testé : un port UDP ouvert ne répond en général rien. 50 ports par adresse, 1000 en tout. Les ports sont attachés à l'adresse IP : pour une machine en bail
dynamique, fixez d'abord son adresse.

Un échec est vérifié quinze secondes plus tard. S'il se confirme, c'est une panne : un bandeau rouge s'affiche sur toutes les pages et, si la cloche du port est allumée, l'alerte part au
même moment. Plan, fiche, bandeau et alertes lisent la même mesure, et une page ouverte se met à jour toute seule en quelques secondes. Sur le plan, une case rouge unie est une machine en
ligne dont un port ne répond pas ; une case rouge rayée, une machine entièrement hors ligne, qui parle alors pour ses ports. « Masquer » retire le bandeau sur ce navigateur jusqu'à la fin
de cette panne. Ni canal ni cloche ne sont nécessaires pour le bandeau.

Un service déclaré dans NPM ne compte comme une panne, dans le bandeau comme dans les alertes, que si au moins un port de sa machine est surveillé. Une machine que vous éteignez exprès ne
dit donc rien tant que vous ne surveillez aucun de ses ports ; seule la tuile du service montre qu'il ne répond pas.

## Notifications

Menu « Administration », « Notifications ». La page suit quatre questions :

- **Par où** : trois canaux, à utiliser seuls ou ensemble. Chacun s'essaie avant d'être enregistré, et la panne de l'un ne retient pas les autres. Son interrupteur coupe tout ce qui
  part par lui, sans perdre ses réglages ;
- **Pour quoi** : un tableau, une ligne par événement et une colonne par canal. Il couvre dnsmasq, les serveurs DNS d'Internet, la plage DHCP presque pleine, un autre serveur DHCP,
  les conflits d'adresse, le disque, la mémoire et le redémarrage de ce serveur, les nouvelles versions, les machines, les ports, les services, les reverse proxies et les certificats ;
- **Au bout de combien de temps** : le délai commun avant d'annoncer une panne. Une coupure plus courte passe sous silence, son retour aussi ;
- **Pour quelles machines** : une cloche par machine, par port surveillé et par service. À côté, l'horloge donne un délai particulier ; sans le sien, un port suit sa machine, puis le délai
  commun. Cloches et horloges sont aussi dans la fiche d'une adresse et dans le menu de son clic droit.

Machines et ports choisis sont testés chaque minute, quelle que soit la fréquence réglée sous le plan, et une panne n'est annoncée qu'au deuxième échec. Le délai est compté depuis le
premier. Il ne vaut ni pour l'arrêt de dnsmasq, annoncé tout de suite, ni pour les mesures comme le disque. Une machine est en ligne dès qu'elle répond au ping, en ARP, ou sur un de ses ports
surveillés. Hors ligne, elle fait l'objet d'une seule alerte, pas d'une par port ; à son retour, ses ports ont trois minutes pour repartir. La recherche d'un autre serveur DHCP envoie une vraie demande sur le réseau, une fois par heure, sans jamais prendre d'adresse ; décocher
sa ligne l'arrête.

**ntfy**, pour une notification sur le téléphone sans passer par un service extérieur : l'adresse de votre serveur, le sujet, et si besoin un jeton d'accès ou un compte
qui a le droit d'y écrire.

**E-mail** : le serveur d'envoi (SMTP) de votre fournisseur, ou le vôtre. « Fournisseur » remplit le serveur, le port et le chiffrement des plus courants ; « Autre serveur »
laisse tout saisir.

| Chiffrement | Port habituel | Remarque |
|---|---|---|
| TLS | 465 | chiffré dès la connexion |
| STARTTLS | 587 | l'envoi s'arrête si le serveur ne le propose pas |
| Aucun | 25 | seulement pour un serveur de votre réseau |

HomeNetwork se connecte par PLAIN, LOGIN ou CRAM-MD5, selon ce que le serveur propose, ou sans compte si l'identifiant est vide. Gmail, Yahoo et iCloud demandent un « mot de passe
d'application », à créer dans votre compte. OAuth2 n'est pas géré : Microsoft (Outlook.com, Microsoft 365) abandonne la connexion par mot de passe et n'est donc pas conseillé.

Mots de passe et jetons ne ressortent pas du serveur : l'interface dit seulement s'il y en a un. Ils sont écrits en clair dans `/var/lib/homenetwork/alerts.json`, lisible par root
seulement, et pris dans l'export chiffré.

**Webhook** : HomeNetwork envoie un message JSON en POST à l'adresse donnée. Avec n8n : nœud « Webhook » en POST, « Production
URL », workflow activé, puis le nœud de votre choix (Telegram, e-mail…) avec `{{ $json.body.title }}` et `{{ $json.body.message }}`.

    {"source": "HomeNetwork", "host": "dns", "time": "2026-12-23T20:00:00+00:00", "level": "alerte",
     "title": "photo ne répond plus", "message": "photo ne répond plus : la machine ne répond pas.",
     "events": [{"type": "service", "ok": false, "id": "tile:photo.maison.lan", "name": "photo", "url": "https://photo.maison.lan", …}]}

`level` vaut `alerte` ou `info` (retour à la normale). `type` vaut `dnsmasq`, `amont` (DNS d'Internet), `plage`, `dhcp`, `conflit`, `disque`, `memoire`, `redemarrage`, `version`,
`connexion`, `machine`, `port`, `appareil`, `service`, `proxy` ou `certificat`. Un message qui ne peut
pas partir est réessayé pendant un jour. HomeNetwork ne peut évidemment pas signaler sa propre panne : un outil extérieur peut interroger
`/api/health`, sans compte, qui répond `{"ok": true, "dnsmasq": true}`.

## Connexions SSH

Page « Connexions » : des identifiants (compte, avec un mot de passe, une clé, ou les deux), et les machines qui s'en servent. Une machine s'ajoute aussi depuis la fiche de son
adresse. Le terminal s'ouvre de là, de la page Réseau ou de la tuile d'un service. Il s'ouvre dans un onglet ; c'est le client `ssh` du serveur qui se connecte. Réservé aux
administrateurs. Un mot de passe enregistré est gardé en clair dans `/var/lib/homenetwork` (`logins.json` et `ssh.json`), lisible par root seulement : un compte
administrateur de HomeNetwork donne alors accès à ces machines. Sans mot de passe enregistré, il est demandé à chaque connexion.

### Clés SSH

Même page. « Ajouter une clé » en crée une (ed25519) ou importe une clé privée OpenSSH ; sa phrase secrète, si elle en a une, est retirée, car HomeNetwork
doit pouvoir s'en servir seul. Les clés privées sont dans `/var/lib/homenetwork/ssh-cles`, lisibles par root seulement, et ne sont jamais renvoyées au navigateur.

« Installer sur des machines » demande un compte, puis entre sur chaque machine cochée avec son identifiant actuel, qui doit être root ou pouvoir le devenir
par `sudo`. Le script `homenetwork/preparer-ssh.sh` y crée le compte ou reprend celui qui existe (fichiers, clés, groupes et mot de passe gardés), ajoute la clé et
autorise `sudo` sans mot de passe pour ce compte (`/etc/sudoers.d/zz-ssh-COMPTE`). Pour `root`, seule la clé est ajoutée. HomeNetwork vérifie ensuite que la
clé ouvre bien la porte, et change alors l'identifiant de la machine. Sinon, l'ancien est gardé.

Par défaut, la clé n'est acceptée que depuis l'adresse de ce serveur (`from=` dans `~/.ssh/authorized_keys`) : si cette adresse change, réinstallez-la. Pour une
machine où HomeNetwork ne peut pas entrer, « Voir le script » donne le même script, à lancer en root dans sa console. TrueNAS gère ses comptes lui-même :
collez-y la clé publique dans son interface.

### Terminal

Dans le terminal, sélectionner copie et le clic droit colle ; Maj + clic droit ouvre le menu du navigateur. Les navigateurs ne laissent lire le
presse-papiers qu'en `https` : en `http`, le clic droit colle ce qu'on vient de copier dans le terminal, sinon il ouvre le menu, où choisir « Coller ».

L'identité de chaque machine est retenue à la première connexion. Si elle change, la connexion est refusée jusqu'à ce que vous l'acceptiez.

## Exporter et importer la configuration

Page Service, « Exporter la configuration » : un fichier `homenetwork-….json` avec la configuration de dnsmasq, les baux, les comptes, l'historique, les
reverse proxies, l'accueil et les connexions SSH. Ses premières lignes disent d'où il vient ; le reste est chiffré par votre phrase de passe (scrypt,
AES-256, HMAC).

« Importer une configuration » le met en place, sur ce serveur ou sur un autre où HomeNetwork est installé. Toute la configuration est remplacée, comptes
compris. L'interface montre d'abord ce que contient le fichier et pose les questions utiles :

- **L'adresse a changé** : reprendre celle de l'ancien serveur (dnsmasq démarre alors tout seul dès que la machine la reçoit), ou garder la nouvelle, en
  adaptant la configuration.
- **La carte réseau a un autre nom** : il est adapté.
- **L'ancien serveur répond encore** : dnsmasq ne démarre pas, car deux serveurs DHCP sur un même réseau se gêneraient.

Ce qui était là avant est gardé dans `/var/lib/homenetwork.avant-DATE`, fichiers de dnsmasq compris (`avant-import.tar.gz`). Si l'import échoue en route,
tout est remis en place.

En ligne de commande : `homenetwork export DOSSIER` et `homenetwork import FICHIER` (`--keep-address` pour garder l'adresse de cette machine, `--yes` pour ne rien demander).
Pas à pas : [INSTALLATION.fr.md](INSTALLATION.fr.md#repartir-dun-export).

## Changer l'adresse du serveur

Changez-la d'abord sur la machine (dans Proxmox pour un conteneur), en restant sur le même réseau et hors de la plage DHCP, puis ouvrez l'interface à
la nouvelle adresse. Un bandeau signale le changement ; « Adapter la configuration » remplace l'ancienne adresse partout et met le tout en attente.
Les baux fixes, les plages et le bloc de `/etc/hosts` géré par Proxmox ne sont pas touchés. Il liste aussi ce qui reste à changer ailleurs.

Entre le changement d'adresse et « Appliquer », les appareils n'ont plus de DNS : enchaînez les deux.

## Présence des machines

Le serveur interroge toutes les adresses des réseaux DHCP (1024 au maximum), toutes les minutes par défaut. « Adresses du plan », menu « Administration »,
permet d'en choisir d'autres, ou une partie seulement, sans toucher au DHCP : 2048 adresses privées au maximum, qui sont aussi celles du plan. L'intervalle se
change sous le plan de la page « Réseau », où une flèche lance un passage tout de suite, et vaut pour tout le monde. Il demande d'abord en ARP qui détient chaque adresse, puis envoie un ping
aux machines trouvées. Une machine qui ignore le ping est donc vue quand même, sauf sur un réseau auquel le serveur n'est pas relié
directement : là, seul le ping fonctionne. Un téléphone en veille peut ne pas répondre. Les machines qui ont une cloche ou des ports surveillés sont vérifiées chaque minute dans
tous les cas, même avec « à la demande ».

Ce passage sert aussi à repérer :

- **les machines hors DHCP**, qui occupent une adresse sans bail ni réservation. Elles restent affichées 30 jours après leur
  dernière réponse, et leur adresse n'est pas proposée comme libre. « Supprimer cette entrée » les retire avant, si elles ne répondent plus.
  Leurs noms DNS, leurs ports surveillés et les services publiés qui y mènent peuvent partir avec elles ;
- **les nouveaux appareils**, signalés jusqu'à ce qu'un administrateur clique sur « Je le connais ». Un téléphone qui change
  d'adresse MAC (« adresse privée ») est vu comme un nouvel appareil ;
- **les conflits d'adresse**. Une machine reliée à la fois en Ethernet et en Wi-Fi peut déclencher le même avertissement.

Les adresses MAC déjà vues sont gardées dans `/var/lib/homenetwork/devices.json` et oubliées au bout de 180 jours d'absence. Pour repartir
de zéro, arrêter `homenetwork`, supprimer ce fichier, puis le relancer.

## Une adresse, une fiche

Un clic sur une adresse ouvre sa fiche : bail DHCP, noms DNS et services derrière le reverse proxy. Un clic droit donne directement
les actions (appui long sur Android, bouton « ⋯ » dans la liste partout ailleurs).

## Reverse proxies et Nginx Proxy Manager

La page « Proxy » liste les reverse proxies et leurs services. Au départ il y en a un, dont le nom DNS est `reverse` ; on peut en ajouter
d'autres. Les paramètres de chacun :

- **Nom DNS et adresse IP.** Les services pointent vers ce nom. Le changer met à jour tous leurs CNAME ; changer l'adresse peut entraîner
  aussi les autres enregistrements qui la portaient. C'est une seule modification en attente, à appliquer comme les autres.
- **Nginx Proxy Manager** (facultatif) : adresse d'administration (port 81) et compte. Le mieux est d'y créer un utilisateur réservé à
  HomeNetwork : « Proxy Hosts : Manage », « Certificates : View Only », « Access Lists : Manage », visibilité
  « All Items ». Le mot de passe n'est pas enregistré : HomeNetwork garde un jeton de 30 jours, renouvelé chaque jour, dans
  `/var/lib/homenetwork/proxies.json`. S'il reste éteint plus de 30 jours, il faut ressaisir le mot de passe.

À savoir :

- **L'accès direct** d'un service mène à la machine elle-même, sans passer par le reverse proxy. Il s'appelle `nom.ip` par défaut. Sous
  un autre nom, le lien est noté en commentaire sur le CNAME du service : `# direct access: nas`.
- **Publier un service** crée l'hôte dans NPM tout de suite, et met le DNS en attente. Si NPM ou nginx refuse, rien n'est créé d'aucun côté.
- **Déplacer des services** vers un autre NPM y recrée les hôtes manquants. Ceux de l'ancien restent, à retirer quand tout marche. Une
  liste d'accès est reprise si l'autre NPM en a une du même nom, ou recréée si elle n'a que des adresses ; NPM ne redonne pas les mots
  de passe. Sans cela, ou sans certificat équivalent, ou si l'hôte vise un nom de conteneur, le service ne bouge pas.
- **Une liste d'accès** limite un service par mot de passe, par adresse ou les deux. Elle est partagée par tous les services qui l'utilisent.
- **L'historique de HomeNetwork ne couvre pas NPM** : un hôte supprimé se recrée à la main.
- HomeNetwork choisit parmi les certificats déjà présents dans NPM, il n'en demande pas de nouveau. En modifiant un hôte, il ne touche pas
  à la configuration avancée.

## Diagnostic

Page « Service », « Préparer un diagnostic » : rassemble les fichiers de dnsmasq, l'état du service, les reverse proxies, les
modifications en attente et une vérification de chaque nom déclaré. Rien n'est envoyé : on relit le dossier, puis on le télécharge en ZIP
ou en un seul fichier texte. Comptes, mots de passe, jetons et requêtes DNS n'y sont jamais. Les adresses MAC sont remplacées par des
fausses, sauf demande contraire. Vos commentaires, eux, y figurent tels quels.

## Bon à savoir

- **Supprimer un bail** redémarre dnsmasq (une seconde), car il garde ses baux en mémoire. L'appareil conserve son
  adresse jusqu'à son prochain renouvellement.
- **Passer par l'adresse IP** quand dnsmasq est arrêté : le nom de l'interface ne se résout plus.
- **Un compte administrateur donne la main sur le réseau, et sur les machines de la page « Connexions ».** L'interface tourne en root. Ne l'exposez pas
  sur Internet.
- **Certaines lignes de dnsmasq ne s'ajoutent qu'en SSH** : celles qui lancent un programme (`dhcp-script`, `dhcp-luascript`, `conf-script`), qui changent
  son compte (`user`, `group`), ou qui lisent et écrivent hors de ses dossiers habituels (`/etc/dnsmasq*`, `/srv`, `/var/log`, `/var/lib/misc`…). Une fois
  dans le fichier, l'interface les garde.
- **En HTTP, le mot de passe circule en clair sur le réseau local.** Derrière un reverse proxy en HTTPS, ce n'est plus le cas.
- **L'accueil sans compte** répond à l'adresse IP du serveur, aux noms locaux et aux noms que dnsmasq ou Nginx Proxy Manager déclarent. Sous un autre nom de
  domaine, il demande de se connecter.
- Les options passées dans `DNSMASQ_OPTS` (`/etc/default/dnsmasq`) ne sont pas affichées.

## Réglages de l'interface

`/etc/homenetwork/config.json`, puis `systemctl restart homenetwork`. Les valeurs par défaut :

| Clé | Défaut | Rôle |
|---|---|---|
| `listen`, `port` | `0.0.0.0`, `8053` | Adresse et port de l'interface |
| `reverse_name` | `reverse` | Nom DNS du premier reverse proxy ; ensuite, page « Proxy » |
| `direct_label` | `ip` | Étiquette de l'accès direct : `nom.ip.domaine` |
| `managed_file` | `auto` | Fichier des directives sans voisine |
| `lease_file` | `auto` | Fichier des baux |

## Désinstaller

HomeNetwork se retire seul : dnsmasq continue alors avec la même configuration. Pas à pas, avec le retour à la configuration d'origine et ce qu'il faut vérifier avant :
[Désinstaller](INSTALLATION.fr.md#désinstaller).

## Code

- `conf.py` : lecture et édition des fichiers dnsmasq (texte seulement)
- `system.py` : tout ce qui est demandé à systemd (services, journal, programmes séparés) ; aucun autre module ne l'appelle
- `store.py` : modifications en attente, application, historique, service, baux
- `dnsquery.py` : petit client DNS pour « Tester »
- `diagnostic.py` : explication d'un test, dossier de diagnostic
- `users.py`, `otp.py`, `security.py` : comptes et rôles, double authentification, protections de l'interface
- `setup.py` : configuration guidée
- `lang.py`, `look.py` : langues, thème par défaut
- `presence.py` : recherche des machines, en ARP puis au ping
- `devices.py` : carnet des appareils déjà vus, machines hors DHCP, conflits
- `ports.py` : ports surveillés
- `dashboard.py` : tuiles de l'accueil et icônes
- `watch.py` : surveillance des services et alertes
- `health.py` : disque, mémoire, plage DHCP, DNS en amont, autre serveur DHCP
- `notify.py` : envoi des alertes par ntfy, e-mail ou webhook
- `package.py` : version de dnsmasq, recherche et mise à jour par apt
- `static/icons.js` : icônes de Lucide (licence ISC), réduites à celles qui servent
- `shell.py`, `preparer-ssh.sh` : connexions SSH, clés et terminaux
- `backup.py` : export complet et import
- `address.py` : changement d'adresse du serveur
- `npm.py` : reverse proxies et API de Nginx Proxy Manager
- `services.py` : services derrière le reverse proxy, DNS et NPM comparés
- `update.py` : mise à jour depuis GitHub
- `credits.py` : dépendances, versions et licences
- `systemd.service` : l'unité systemd
- `web.py` : API ; `static/` : la page (JavaScript sans dépendance), `static/lang/` : les traductions, `static/themes.css` : les couleurs
- `tests/` : `python3 -m pytest` (dnsmasq doit être installé) ; `tests/installation.sh debian:13` suit le guide d'installation dans de vraies machines vides (Docker)

## Dépendances

« À propos », au bas de chaque page, les liste avec les versions en place, leur licence et un lien.

**Fournies par le système.** Python, Flask (avec Werkzeug, Jinja2 et leurs bibliothèques), Waitress, dnsmasq, OpenSSL, OpenSSH et iproute2 sont des paquets Debian ou Ubuntu. Leurs
versions ne sont pas figées : `apt upgrade` corrige leurs failles sans attendre une nouvelle version de HomeNetwork. Une Debian stable garde les mêmes versions principales toute
sa vie. Chaque version de HomeNetwork est testée avec celles de Debian 12, et avec Debian 13 en plus si elle touche à l'installation, aux mises à jour ou à l'export :

| | Python | Flask | Werkzeug | Waitress | dnsmasq |
|---|---|---|---|---|---|
| Debian 12 | 3.11 | 2.2.2 | 2.2.2 | 2.1.2 | 2.90 |
| Debian 13 | 3.13 | 3.1.1 | 3.1.3 | 3.0.2 | 2.91 |

Si une bibliothèque empêchait un jour l'interface de démarrer, dnsmasq continuerait : c'est un service à part. Le dossier de diagnostic donne les versions.

**Livrées avec HomeNetwork**, pour qu'il marche sans Internet : xterm.js (MIT), les icônes Lucide (ISC, et MIT pour celles de Feather) et les polices Atkinson Hyperlegible (OFL).
Leurs textes de licence sont dans [licences.txt](homenetwork/static/licences.txt). Pour remplacer un de ces fichiers, changez aussi sa version dans `credits.py` et son texte.

Les icônes des services ne sont pas livrées : le serveur télécharge celles qu'il lui faut depuis [dashboard-icons](https://github.com/homarr-labs/dashboard-icons). Les logos
appartiennent à leurs propriétaires.

## Licence

HomeNetwork est un logiciel libre, sous [licence GNU GPL version 3](LICENSE). Copyright (C) 2026 nipoutch.
Il est fourni sans aucune garantie. Une version modifiée que vous distribuez doit rester sous la même licence, avec son code source.
Les [dépendances](#dépendances) gardent la leur. dnsmasq et Nginx Proxy Manager sont des projets indépendants.
