# Versions

[English](CHANGELOG.md) | **Français**

## 2.10.0-beta.4
Version d'essai.

- Notifications : un délai avant d'annoncer une panne, commun, puis particulier pour une machine, un port ou un service (l'horloge à côté de la cloche).
- Un port surveillé ne répond plus : sa case devient rouge sur le plan, et un bandeau rouge s'affiche sur toutes les pages. Une machine surveillée muette a des rayures.
- Les cloches et les délais se règlent aussi dans la fiche d'une adresse.
- Mise à jour sur un disque plein : l'interface pouvait rester arrêtée, et un retour à la stable pouvait perdre des données. Tout est maintenant recopié avant d'être remplacé.
- Alertes : la durée d'une panne est comptée depuis le premier échec, et un résolveur DNS installé sur ce serveur, comme Unbound, est surveillé lui aussi.
- Supprimer une adresse libre retire aussi sa cloche. Les alertes nomment un appareil d'après son bail fixe, même s'il n'est pas encore venu.
- Page Notifications : un « false » s'affichait quand il n'y avait plus de machine à ajouter.

## 2.10.0-beta.3
Version d'essai.

- ntfy : le jeton d'accès s'affiche en clair pendant la saisie, et les gestionnaires de mots de passe n'y mettent plus celui de HomeNetwork. Un jeton incomplet est refusé tout de suite.
- ntfy : trois messages au lieu d'un, pour un jeton inconnu, un droit d'écriture manquant ou un reverse proxy qui bloque l'accès.

## 2.10.0-beta.2
Version d'essai.

- Nouvelle page « Notifications », menu « Administration » : par où, pour quoi, et pour quelles machines.
- Chaque canal a son interrupteur, qui coupe tout sans perdre ses réglages, et reçoit seulement ce que vous cochez.
- Une cloche par machine et par port surveillé, sur cette page et au clic droit sur une adresse. Une machine muette est annoncée une fois, pas port par port.
- Nouvelles surveillances : serveurs DNS en amont, plage DHCP presque pleine, autre serveur DHCP, conflit d'adresse, disque, mémoire, redémarrage du serveur. Elles sont actives
  d'office sur les canaux déjà réglés.
- Les services se choisissent au même endroit, sans passer par leur tuile.

## 2.10.0-beta.1
Version d'essai.

- Alertes par ntfy : serveur, sujet, jeton d'accès ou compte, priorité. Une notification sur le téléphone, sans service extérieur.
- Alertes par e-mail : TLS, STARTTLS ou sans chiffrement, avec ou sans compte, et les réglages des fournisseurs courants déjà remplis.
- ntfy, e-mail et webhook s'utilisent seuls ou ensemble. La panne de l'un ne retient pas les autres, et chaque erreur est expliquée.
- L'arrêt de dnsmasq s'annonce même quand plus aucun nom ne se résout : HomeNetwork retient la dernière adresse de vos serveurs d'envoi.
- Votre webhook est repris tel quel.
- Espagnol et italien : les textes de la 2.9.0 tutoient, comme le reste.

## 2.9.0
- Page Service, « Versions proposées » : « Stable », ou « Early adopter » pour recevoir aussi les versions d'essai. Rien ne change pour qui n'y touche pas.
- Avant la première version d'essai, HomeNetwork garde sa version stable et ses données. « Revenir à la stable », ou `homenetwork stable` au clavier, remet les deux. La configuration de dnsmasq n'est pas touchée.
- Une version d'essai qui ne démarre pas est retirée toute seule, et les données d'avant sont remises.
- `install.sh` refuse de remplacer une version d'essai par une version plus ancienne, et dit comment faire.
- Interne : tout ce qui est demandé à systemd est réuni dans `system.py`.

## 2.8.2
- « À propos » liste les dépendances, avec les versions en place, leur licence et un lien.
- `static/licences.txt` rassemble les textes de licence des fichiers livrés avec HomeNetwork. Les mentions des icônes Feather et de la police Atkinson Hyperlegible Mono étaient incomplètes.
- Le dossier de diagnostic donne les versions des bibliothèques.
- README : quelles dépendances, quelles versions sont testées, ce qui se passe quand elles sont mises à jour.
- « Mode d'emploi », dans « À propos », ouvre le guide en français quand l'interface est en français.

## 2.8.1
- Guide complet pour mettre à jour et désinstaller, dans `INSTALLATION.fr.md` : retirer HomeNetwork en gardant dnsmasq, remettre la configuration d'origine, tout effacer.
- Corrigé : un serveur mis à jour depuis la 2.7.0 ou une version plus ancienne pouvait passer en anglais. Il garde maintenant toujours le français, jusqu'à ce qu'on choisisse une autre langue.
- Corrigé : un serveur neuf où aucune langue n'avait été choisie pouvait passer en français après un redémarrage.
- Importer un export d'une version plus ancienne garde la langue choisie sur la nouvelle machine.

## 2.8.0
Première version publique, sous licence GPL version 3.

- L'interface parle six langues : français, anglais, espagnol, italien, allemand et portugais. Chaque compte choisit la sienne dans le menu à son nom, « Langue et
  couleurs » ; la page de connexion a aussi son menu. Alertes, journal, commande `homenetwork` et script SSH suivent la langue du serveur.
- Un fichier par langue dans `homenetwork/static/lang` : une traduction se corrige sans toucher au code. `outils/langues.py` vérifie que rien ne manque.
- Six thèmes de couleur, en clair et en sombre : orange, bleu, turquoise, vert, violet et ardoise. Par compte, et par défaut pour tout le serveur.
- Configuration guidée : sur une installation neuve, un pas à pas s'ouvre à la première connexion, en anglais, et demande d'abord la langue. Mode simple (noms et Internet,
  adresses, reverse proxy, page d'accueil, compte, mise en service) ou avancé, avec en plus les interfaces d'écoute, la surveillance, les alertes, la durée des baux,
  le second serveur DNS et le cache.
- Chaque étape se passe, l'ensemble aussi. Quitté en route, il se reprend. Rien ne change sur le réseau avant la dernière étape.
- La plage d'adresses, la passerelle et le serveur DNS sont proposés d'après le réseau de la machine. Avant la mise en service, HomeNetwork cherche si un autre serveur
  DHCP répond encore, celui de la box le plus souvent, et le dit.
- Un serveur déjà en service garde le français et ne voit pas l'assistant s'ouvrir.
- L'installation tient en une commande, et les mises à jour se cherchent sans jeton GitHub. Celui qui était enregistré est effacé du serveur.
- Les fichiers du diagnostic ont des noms anglais.
- Retiré : le passage des versions 1.x (`dnsfask`), et l'import de leurs exports `.sh`. Une version 2 importe les exports des versions 2.
