#!/bin/sh
# Compte d'administration commun, à préparer sur chaque LXC ou VM (Debian, Ubuntu, Alpine, Fedora…).
#
#   - le compte se connecte en SSH, par clé, par mot de passe, ou les deux ;
#   - il passe root sans mot de passe :  sudo -i
#
# Avec « root » comme nom, le script ajoute seulement la clé à ses clés autorisées.
#
# À lancer en root, avec le nom du compte :  sh preparer-ssh.sh NOM
# Le compte est créé s'il n'existe pas. S'il existe, il est gardé : ses fichiers, ses clés, ses groupes et son mot
# de passe (sauf si vous en donnez un nouveau) ne bougent pas. Relancer le script ne casse rien.
#
# Sans rien remplir ci-dessous, le script pose ses questions.
#
# Retirer les droits root donnés ici, sans supprimer le compte :  rm /etc/sudoers.d/zz-ssh-NOM

# ---- À remplir pour ne pas avoir de questions (utile pour traiter toutes les machines d'un coup) ----

# Nom du compte.
[ -n "${COMPTE:-}" ] || COMPTE=''

# Clés publiques autorisées, une par ligne, entre les apostrophes. On peut limiter une clé à une machine de départ :
#   from="192.168.1.2" ssh-ed25519 AAAA... homenetwork
[ -n "${CLES:-}" ] || CLES=''

# Mot de passe, déjà chiffré par la commande :  openssl passwd -6
# Vide : un compte existant garde le sien. Écrire non pour interdire tout mot de passe à ce compte.
[ -n "${MDP:-}" ] || MDP=''

# -----------------------------------------------------------------------------------------------------

PATH=/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin
export PATH
umask 022

dire() { printf '%s\n' "$*"; }
arret() { printf 'Erreur : %s\n' "$*" >&2; exit 1; }
present() { ( : < /dev/tty ) 2> /dev/null; }       # quelqu'un est-il là pour répondre ?

demander() {                                       # demander « question » [secret] : la réponse est dans $reponse
  [ -z "${2:-}" ] || stty -echo < /dev/tty
  printf '%s' "$1" > /dev/tty
  IFS= read -r reponse < /dev/tty || reponse=""
  [ -z "${2:-}" ] || { stty echo < /dev/tty; printf '\n' > /dev/tty; }
}

installer() {                                      # installer paquet… (le nom est le même partout)
  dire "Installation de : $*"
  if command -v apt-get > /dev/null; then
    { apt-get update -qq && DEBIAN_FRONTEND=noninteractive apt-get install -y -qq "$@"; } < /dev/null > "$dossier/journal" 2>&1
  elif command -v apk > /dev/null; then apk add -q "$@" < /dev/null > "$dossier/journal" 2>&1
  elif command -v dnf > /dev/null; then dnf install -y -q "$@" < /dev/null > "$dossier/journal" 2>&1
  else arret "installez $* à la main, puis relancez ce script."
  fi || { tail -n 5 "$dossier/journal" >&2; arret "l'installation a échoué. Cette machine a-t-elle accès à Internet ?"; }
}

service_ssh() {                                    # service_ssh start|reload
  if [ -d /run/systemd/system ]; then
    [ "$1" = reload ] || systemctl enable ssh > /dev/null 2>&1 || systemctl enable sshd > /dev/null 2>&1
    systemctl "$1" ssh 2> /dev/null || systemctl "$1" sshd
  elif command -v rc-service > /dev/null; then
    [ "$1" = reload ] || rc-update -q add sshd default
    rc-service sshd "$1"
  fi
}

adresse() {
  ici=$(ip -4 -o addr show scope global 2> /dev/null | awk '{split($4, a, "/"); print a[1]; exit}')
  dire "${ici:-$(hostname)}"
}
reglage() { sshd -T -C "user=$COMPTE,host=localhost,addr=127.0.0.1" 2> /dev/null | sed -n "s/^$1 //p"; }
fiche() { awk -F: -v c="$COMPTE" -v n="$2" '$1 == c {print $n}' "/etc/$1"; }       # fiche passwd|shadow numéro-de-champ

secret() {                                         # secret : clair | chiffre, valeur
  if [ "$1" = clair ]; then printf '%s:%s\n' "$COMPTE" "$2" | chpasswd; else printf '%s:%s\n' "$COMPTE" "$2" | chpasswd -e; fi > /dev/null 2>&1 ||
    arret "le mot de passe de $COMPTE n'a pas pu être changé."
}

creer() {
  coquille=$(command -v bash || echo /bin/sh)
  ancien_dossier=""
  [ ! -d "/home/$COMPTE" ] || ancien_dossier="/home/$COMPTE"
  if command -v useradd > /dev/null; then
    # Un groupe du même nom peut rester d'un ancien compte : useradd refuserait sans -g.
    if grep -q "^$COMPTE:" /etc/group; then set -- -g "$COMPTE"; else set --; fi
    useradd -m -s "$coquille" "$@" "$COMPTE" > /dev/null 2>&1
  else
    if grep -q "^$COMPTE:" /etc/group; then set -- -G "$COMPTE"; else set --; fi
    adduser -D -s "$coquille" "$@" "$COMPTE" > /dev/null 2>&1
  fi
  id "$COMPTE" > /dev/null 2>&1 || arret "le compte n'a pas pu être créé."
  # « * » : aucun mot de passe ne marche, mais les clés oui. « ! » bloquerait aussi les clés sur Alpine.
  secret chiffre '*'
  dire "Compte $COMPTE créé."
  if [ -n "$ancien_dossier" ]; then
    chown "$COMPTE:$(id -g "$COMPTE")" "$ancien_dossier"
    dire "  $ancien_dossier existait déjà : il est rendu à ce compte. Les fichiers qu'il contient gardent leur ancien propriétaire."
  fi
}

reprendre() {                                      # remet en état un compte existant, en disant ce qui change
  shell=$(fiche passwd 7)
  case "$shell" in
    */nologin|*/false|"") utile="" ;;
    *) [ -x "$shell" ] && utile=1 || utile="" ;;
  esac
  if [ -z "$utile" ]; then
    coquille=$(command -v bash || echo /bin/sh)
    if command -v usermod > /dev/null; then usermod -s "$coquille" "$COMPTE"
    else awk -F: -v OFS=: -v c="$COMPTE" -v s="$coquille" '$1 == c {$7 = s} {print}' /etc/passwd > "$dossier/passwd" && cat "$dossier/passwd" > /etc/passwd
    fi || arret "le shell de $COMPTE n'a pas pu être changé."
    dire "  Il ne pouvait pas ouvrir de session (${shell:-?}) : il utilise maintenant $coquille."
  fi
  fin=$(fiche shadow 8)
  if [ -n "$fin" ] && [ "$fin" -ge 0 ] && [ "$fin" -le $(($(date +%s) / 86400)) ]; then
    if command -v chage > /dev/null; then chage -E -1 "$COMPTE"; else arret "ce compte a expiré. Réactivez-le, puis relancez ce script."; fi
    dire "  Il avait expiré : il est réactivé."
  fi
}

principal() {
  [ "$(id -u)" = 0 ] || arret "lancez ce script en root."
  ! command -v midclt > /dev/null || arret "TrueNAS gère ses comptes lui-même : créez celui-ci dans son interface web."

  # -- le compte
  [ -z "${1:-}" ] || COMPTE=$1
  if [ -z "$COMPTE" ]; then
    present || arret "indiquez le nom du compte :  sh preparer-ssh.sh NOM"
    demander "Nom du compte : "
    COMPTE=$reponse
  fi
  existe=""
  racine=""
  if [ "$COMPTE" != "" ] && id -u -- "$COMPTE" > /dev/null 2>&1; then
    numero=$(id -u -- "$COMPTE")
    [ "$numero" != 0 ] || racine=1
    [ "$numero" != 0 ] || [ "$COMPTE" = root ] || arret "$COMPTE est un autre nom de root. Indiquez root, ou choisissez un autre compte."
    [ -n "$(fiche passwd 1)" ] || arret "$COMPTE vient d'un annuaire, pas de cette machine. Choisissez un autre nom."
    # 1000 à 59999 : les comptes de personnes. En dessous, et tout en haut (nobody), ceux des logiciels.
    [ -n "$racine" ] || { [ "$numero" -ge 1000 ] && [ "$numero" -lt 60000 ]; } || arret "$COMPTE est un compte du système (numéro $numero), utilisé par un logiciel : lui donner les droits root serait dangereux. Choisissez un autre nom."
    existe=1
  else
    dire "$COMPTE" | grep -Eq '^[a-z_][a-z0-9_-]{0,31}$' || arret "« $COMPTE » n'est pas un nom de compte valide : minuscules, chiffres, - et _."
  fi
  fichier=$(printf '%s' "$COMPTE" | tr -c 'A-Za-z0-9_-' '_')       # sudo ignore les fichiers dont le nom contient un point

  # Le compte a-t-il déjà un mot de passe qui marche ?
  avait=""
  if [ -n "$existe" ]; then
    case "$(fiche shadow 2)" in '$'*) avait=1 ;; esac
    [ -n "$racine" ] || dire "Le compte $COMPTE existe déjà (numéro $numero) : il est gardé."
  fi

  # -- ce qu'on autorise
  clair=""
  if [ -z "$CLES$MDP" ]; then
    if present; then
      demander "Clé publique à ajouter (vide : aucune) : "
      CLES=$reponse
      if [ -n "$racine" ]; then reponse=""; elif [ -n "$avait" ]; then demander "Nouveau mot de passe (vide : garder l'actuel) : " secret; else demander "Mot de passe (vide : aucun) : " secret; fi
      clair=$reponse
      if [ -n "$clair" ]; then
        [ "${#clair}" -ge 12 ] || arret "au moins 12 caractères : ce mot de passe donne les droits root."
        demander "Encore une fois : " secret
        [ "$clair" = "$reponse" ] || arret "les deux mots de passe sont différents."
      fi
    fi
  fi
  [ -z "$racine" ] || [ -n "$CLES" ] || arret "pour root, il faut une clé publique : ce script ne change pas son mot de passe."
  [ -z "$racine" ] || MDP=""
  case "$MDP" in ""|non|'$'*'$'*) ;; *) arret "MDP doit contenir le résultat de « openssl passwd -6 », pas le mot de passe lui-même." ;; esac

  dossier=$(mktemp -d)
  trap 'rm -rf "$dossier"' EXIT
  dire "$CLES" | sed 's/^[[:space:]]*//; s/[[:space:]]*$//; /^$/d; /^#/d' > "$dossier/cles"
  maison=$( [ -z "$existe" ] || fiche passwd 6 )
  avait_cle=""
  [ -z "$existe" ] || ! grep -Eqs '^[^#]*(ssh-|ecdsa-|sk-)' "$maison/.ssh/authorized_keys" || avait_cle=1
  entree="$clair$avait_cle"
  [ ! -s "$dossier/cles" ] || entree=1
  case "$MDP" in non) ;; "") entree="$entree$avait" ;; *) entree=1 ;; esac
  [ -n "$entree" ] || arret "il faut une clé ou un mot de passe, sinon personne ne pourra se connecter."

  # -- paquets
  [ -n "$racine" ] || command -v sudo > /dev/null || installer sudo
  command -v sshd > /dev/null || { installer openssh-server; service_ssh start; }

  # Vérifié avant de toucher au compte : une clé mal copiée le laisserait inutilisable.
  while IFS= read -r cle; do
    dire "$cle" > "$dossier/une"
    ! grep -q "PRIVATE KEY" "$dossier/une" || arret "c'est une clé privée. Il faut la clé publique, qui commence par ssh-ed25519 ou ssh-rsa."
    ssh-keygen -l -f "$dossier/une" > /dev/null 2>&1 || { debut=$(dire "$cle" | cut -c 1-60); arret "cette clé publique n'est pas valide : $debut…"; }
  done < "$dossier/cles"

  if [ -n "$racine" ]; then :; elif [ -n "$existe" ]; then reprendre; else creer; fi
  maison=$(fiche passwd 6)
  groupe=$(id -g -- "$COMPTE")

  # -- mot de passe
  if [ -n "$racine" ]; then :
  elif [ -n "$clair" ]; then secret clair "$clair"; dire "  Mot de passe enregistré."
  elif [ "$MDP" = non ]; then secret chiffre '*'; dire "  Connexion par clé seulement : aucun mot de passe n'est accepté."
  elif [ -n "$MDP" ]; then secret chiffre "$MDP"; dire "  Mot de passe enregistré."
  elif [ -n "$avait" ]; then dire "  Mot de passe inchangé. Il donne maintenant les droits root : il doit être solide."
  else case "$(fiche shadow 2)" in '!'*) secret chiffre '*' ;; esac                 # verrouillé : les clés doivent quand même marcher
  fi

  # -- dossier personnel et clés : on ajoute celles qui manquent, sans toucher aux autres
  if [ ! -d "$maison" ]; then
    mkdir -p "$maison" && chown "$COMPTE:$groupe" "$maison" && chmod 750 "$maison"
    dire "  Dossier $maison créé : il n'existait pas."
  fi
  liste="$maison/.ssh/authorized_keys"
  if [ -s "$dossier/cles" ]; then
    mkdir -p "$maison/.ssh"
    touch "$liste"
    # Une dernière ligne sans retour à la ligne se collerait à la clé ajoutée, et les deux seraient perdues.
    [ ! -s "$liste" ] || [ -z "$(tail -c 1 "$liste")" ] || printf '\n' >> "$liste"
    while IFS= read -r cle; do
      corps=$(dire "$cle" | tr ' ' '\n' | grep '^AAAA' | head -n 1)
      if grep -qxF -- "$cle" "$liste" && [ "$(grep -cF -- "$corps" "$liste")" = 1 ]; then dire "  Clé déjà autorisée."
      elif grep -qF -- "$corps" "$liste"; then                                          # même clé, autres conditions : la ligne est remplacée
        grep -vF -- "$corps" "$liste" > "$dossier/liste"
        dire "$cle" >> "$dossier/liste"
        cat "$dossier/liste" > "$liste"
        dire "  Clé déjà autorisée : ses conditions sont mises à jour."
      else dire "$cle" >> "$liste"; dire "  Clé ajoutée."
      fi
    done < "$dossier/cles"
    chmod 700 "$maison/.ssh"
    chown "$COMPTE:$groupe" "$maison/.ssh"
    # Sur Proxmox, celles de root sont un lien vers /etc/pve, qui gère lui-même les droits de ses fichiers.
    [ -L "$liste" ] || { chmod 600 "$liste"; chown "$COMPTE:$groupe" "$liste"; }
    ! command -v restorecon > /dev/null || restorecon -R "$maison/.ssh"
    # SSH refuse les clés d'un dossier où d'autres peuvent écrire.
    if [ -n "$(find "$maison" -prune \( -perm -020 -o -perm -002 \))" ]; then
      chmod go-w "$maison"
      dire "  Les autres comptes pouvaient écrire dans $maison, ce que SSH refuse : c'est corrigé."
    fi
  fi

  # -- root : c'est tout
  if [ -n "$racine" ]; then
    [ "$(mkdir -p /run/sshd; reglage permitrootlogin)" != no ] || dire "! Cette machine refuse root en SSH (PermitRootLogin no dans /etc/ssh/sshd_config)."
    dire "C'est prêt :  ssh root@$(adresse)"
    return
  fi

  # Clés déjà là, autres que celles qu'on donne : elles ouvrent désormais un compte qui passe root.
  autres=$(grep -Es '^[^#]*(ssh-|ecdsa-|sk-)' "$liste" | grep -cvxF -f "$dossier/cles")
  [ "$autres" = 0 ] || dire "! Clés déjà autorisées pour ce compte : $autres. Elles donnent maintenant les droits root : vérifiez $liste"

  # -- sudo sans mot de passe, contrôlé avant d'être mis en place : un fichier faux bloquerait sudo pour tous.
  # La dernière règle lue l'emporte : « zz » passe après celles que ce compte a peut-être déjà.
  dire "$COMPTE ALL=(ALL:ALL) NOPASSWD: ALL" > "$dossier/sudo"
  visudo -cqf "$dossier/sudo" > /dev/null || arret "sudo refuse cette règle."
  mkdir -p /etc/sudoers.d
  cp "$dossier/sudo" "/etc/sudoers.d/zz-ssh-$fichier"
  chown 0:0 "/etc/sudoers.d/zz-ssh-$fichier"
  chmod 440 "/etc/sudoers.d/zz-ssh-$fichier"
  [ "$(su -s /bin/sh "$COMPTE" -c 'sudo -n id -u' 2> /dev/null)" = 0 ] || arret "sudo demande encore un mot de passe à $COMPTE. Vérifiez que /etc/sudoers lit bien /etc/sudoers.d, et qu'aucune règle placée après ne le contredit."

  # -- SSH : on ne change les réglages que si la machine refuse les mots de passe (images cloud) et qu'on en veut un
  mkdir -p /run/sshd
  veut=$clair
  case "$MDP" in '$'*) veut=1 ;; esac
  [ -s "$dossier/cles" ] || [ -n "$avait_cle" ] || [ "$MDP" = non ] || veut=1        # le mot de passe actuel est sa seule entrée
  if [ -n "$veut" ] && [ "$(reglage passwordauthentication)" = no ]; then
    printf '# preparer-ssh.sh : mot de passe accepté pour ce compte seulement\nMatch User %s\n  PasswordAuthentication yes\n' "$COMPTE" > "$dossier/sshd"
    if grep -Eqi '^[[:space:]]*Include[[:space:]].*sshd_config\.d' /etc/ssh/sshd_config; then
      mkdir -p /etc/ssh/sshd_config.d
      cp "$dossier/sshd" "/etc/ssh/sshd_config.d/10-$fichier.conf"
    else
      cat "$dossier/sshd" >> /etc/ssh/sshd_config
    fi
    sshd -t || arret "sshd refuse sa nouvelle configuration : corrigez-la avant de le redémarrer."
    service_ssh reload
    dire "  Cette machine refusait les mots de passe en SSH : elle les accepte pour $COMPTE seulement."
  fi
  if [ -n "$(reglage allowusers)$(reglage allowgroups)$(reglage denyusers)$(reglage denygroups)" ]; then
    dire "! Cette machine filtre les comptes en SSH (AllowUsers, AllowGroups, DenyUsers ou DenyGroups dans /etc/ssh/sshd_config). Vérifiez que $COMPTE peut entrer."
  fi

  dire "C'est prêt :  ssh $COMPTE@$(adresse)   puis   sudo -i"
}

principal "$@"
