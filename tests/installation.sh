#!/bin/bash
# Suit INSTALLATION.md dans de vraies machines Debian vides (conteneurs Docker avec systemd) : installation, premiers réglages,
# bail DHCP, relance, export, import sur une machine neuve (avec sa propre adresse, puis avec l'ancienne), changement d'adresse.
#   tests/installation.sh debian:13
# Avec BRANCHE, les sources viennent vraiment de GitHub. Sinon, d'une copie locale.
set -euo pipefail
base=${1:-debian:13}
cd "$(dirname "$(readlink -f "$0")")/.."
net=homenetwork-essai old=hn-ancien new=hn-neuf image=homenetwork-essai:machine ready=homenetwork-essai:prete
password=essai-motdepasse phrase=essai-phrase-de-passe
jar=$(mktemp) work=$(mktemp -d)

clean() { docker rm -f $old $new >/dev/null 2>&1 || true; docker network rm $net >/dev/null 2>&1 || true; rm -rf "$jar" "$work"; }
step() { echo; echo "== $*"; }
fail() { echo "ÉCHEC : $*" >&2; for m in $old $new; do echo "--- journal de $m" >&2; docker exec $m journalctl -n 40 --no-pager >&2 2>/dev/null || true; done; exit 1; }
trap clean EXIT
clean 2>/dev/null; jar=$(mktemp) work=$(mktemp -d)

# Une machine vide : Debian, systemd, et ce que tout modèle Proxmox contient. Ni dnsmasq, ni git.
docker build -q -t $image - >/dev/null <<X
FROM $base
RUN apt-get update -qq && DEBIAN_FRONTEND=noninteractive apt-get install -y -qq systemd systemd-sysv iproute2 >/dev/null && rm -f /usr/sbin/policy-rc.d
CMD ["/sbin/init"]
X
# La même, avec les paquets déjà installés : pour les machines suivantes, où l'installation n'est plus le sujet.
docker build -q -t $ready - >/dev/null <<X
FROM $image
RUN apt-get update -qq && DEBIAN_FRONTEND=noninteractive apt-get install -y -qq git ca-certificates dnsmasq python3-flask python3-waitress openssl openssh-client >/dev/null
X
docker network create --subnet 192.168.77.0/24 --gateway 192.168.77.1 $net >/dev/null

machine() {  # nom adresse [image]
  docker run -d --privileged --name "$1" --hostname "$1" --network $net --ip "$2" --dns 1.1.1.1 --tmpfs /run --tmpfs /tmp "${3:-$image}" >/dev/null
  for _ in $(seq 60); do case $(docker exec "$1" systemctl is-system-running 2>/dev/null) in running|degraded) return 0;; esac; sleep 1; done
  fail "$1 n'a pas démarré"
}
api() {  # adresse chemin [json]
  curl -sS -m 40 -b "$jar" -c "$jar" -H "X-Requested-With: homenetwork" ${3:+-H 'Content-Type: application/json' -d "$3"} "http://$1:8053/api/$2"
}
login() {  # adresse [mot de passe]
  : > "$jar"
  for _ in $(seq 20); do curl -s -m 2 -o /dev/null "http://$1:8053/" && break; sleep 1; done      # une à deux secondes pour démarrer
  api "$1" login "{\"user\":\"admin\",\"password\":\"${2:-$password}\"}" | grep -q '"ok":true' || fail "connexion refusée sur $1"
}
free_port() { docker exec "$1" bash -c 'mkdir -p /etc/systemd/resolved.conf.d; printf "[Resolve]\nDNSStubListener=no\n" > /etc/systemd/resolved.conf.d/homenetwork.conf; systemctl restart systemd-resolved'; }
active() { docker exec "$1" systemctl is-active --quiet "$2"; }
resolves() { api "$1" dns/query '{"name":"imprimante.maison.lan"}' | grep -q '192.168.77.40' || fail "imprimante.maison.lan inconnu sur $1"; }
lease() { docker run --rm --privileged --network $net --mac-address 02:42:ac:00:00:99 --ip 192.168.77.200 $image bash -c "apt-get install -y -qq busybox >/dev/null 2>&1 || { apt-get update -qq; apt-get install -y -qq busybox >/dev/null; }; busybox udhcpc -i eth0 -f -n -q -t 5 -T 2 -s /bin/true 2>&1 || true"; }

# Copie locale des sources, sous forme de dépôt git.
cp -r . "$work/depot"
rm -rf "$work/depot/.git"; git -C "$work/depot" init -q -b main; git -C "$work/depot" add -A; git -C "$work/depot" -c user.name=essai -c user.email=essai@localhost commit -qm essai

step "Machine vide ($base)"
machine $old 192.168.77.2
docker exec $old bash -c '. /etc/os-release; echo "$PRETTY_NAME"; ! command -v dnsmasq && ! command -v git' || fail "la machine n'est pas vide"
docker cp -q "$work/depot" $old:/root/depot; docker exec $old chown -R root:root /root/depot      # git refuse le dépôt d'un autre compte

step "installer.sh, et rien d'autre"
docker cp -q installer.sh $old:/root/
source=(-e HOMENETWORK_REPO=file:///root/depot)
if [ -n "${BRANCHE:-}" ]; then source=(-e "HOMENETWORK_BRANCH=$BRANCHE"); fi
echo $password | docker exec -i "${source[@]}" $old bash /root/installer.sh 2>&1 | tee "$work/sortie"
docker exec $old bash -c 'ls -d /tmp/tmp.* 2>/dev/null' && fail "des fichiers de travail sont restés"
grep -q "Ready: http://192.168.77.2:8053" "$work/sortie" || fail "message de fin inattendu"
if active $old systemd-resolved; then         # Ubuntu : le port 53 est pris, remède donné dans « Troubleshooting »
  grep -q "systemd-resolved often holds port 53" "$work/sortie" || fail "port 53 pris, mais rien n'est dit"
  free_port $old; docker exec $old systemctl restart dnsmasq
else
  grep -q "dnsmasq has just been installed" "$work/sortie" || fail "message de fin inattendu"
fi
active $old dnsmasq && active $old homenetwork || fail "un service ne tourne pas"
docker exec $old bash -c 'dnsmasq --version | head -n 1; /usr/bin/python3 -V'

configure() {  # adresse, premier et dernier nombre de la plage
  login "$1"
  api "$1" settings | python3 -c '
import json, sys
s, ip, first, last = json.load(sys.stdin), *sys.argv[1:]
s["scalars"]["domain"] = "maison.lan"
s["flags"].update({k: True for k in ("expand-hosts", "no-resolv", "domain-needed", "bogus-priv", "dhcp-authoritative")})
s["lists"]["server"].append({"domain": "", "addr": "1.1.1.1"})
s["lists"]["dhcp-range"].append({"start": f"192.168.77.{first}", "end": f"192.168.77.{last}", "mask": "255.255.255.0", "lease": "12h", "set": "", "tag": ""})
s["lists"]["dhcp-option"] += [{"option": "option:router", "value": "192.168.77.1", "tag": ""}, {"option": "option:dns-server", "value": ip, "tag": ""}]
print(json.dumps(s))' "$@" > "$work/reglages"
  api "$1" settings "$(cat "$work/reglages")" | grep -q '"ok":true' || fail "réglages refusés"
  api "$1" dns '{"type":"A","fields":{"name":"imprimante","ip":"192.168.77.40"}}' | grep -q '"ok":true' || fail "enregistrement refusé"
  api "$1" pending/apply '{}'; echo
  resolves "$1"
}

step "Premiers réglages, comme dans la page Réglages"
configure 192.168.77.2 50 99
active $old dnsmasq || fail "dnsmasq ne tourne plus après l'application"
docker exec $old bash -c 'cat /etc/dnsmasq.d/*.conf'

step "Un appareil demande une adresse"
lease | tee "$work/bail" | tail -n 2
grep -q "192.168.77.[5-9][0-9] obtained from 192.168.77.2" "$work/bail" || fail "pas de bail"

step "installer.sh, relancé par-dessus : une mise à jour ne perd rien"
docker exec -i -e HOMENETWORK_REPO=file:///root/depot $old bash < installer.sh 2>&1 | tee "$work/sortie"      # comme « curl … | bash »
grep -q "Ready:" "$work/sortie" || fail "la mise à jour a échoué"
grep -q "has just been installed" "$work/sortie" && fail "dnsmasq pris pour neuf"
login 192.168.77.2; resolves 192.168.77.2

fresh() {  # une machine neuve en .250, avec HomeNetwork et un mot de passe provisoire
  docker rm -f $new >/dev/null 2>&1 || true
  machine $new 192.168.77.250 $ready
  if active $new systemd-resolved; then free_port $new; docker exec $new systemctl restart dnsmasq; fi
  docker cp -q "$work/depot" $new:/root/depot
  echo provisoire-essai | docker exec -i $new bash /root/depot/install.sh | tail -n 1
}

step "Double authentification, puis téléphone perdu"
login 192.168.77.2
secret=$(api 192.168.77.2 me/otp/start '{}' | python3 -c 'import json, sys; print(json.load(sys.stdin)["secret"])')
code=$(python3 -c 'import sys; sys.path.insert(0, "."); import time; from homenetwork import otp; print(otp.code(sys.argv[1], int(time.time()) // 30))' "$secret")
api 192.168.77.2 me/otp/enable "{\"code\":\"$code\"}" | grep -q '"ok":true' || fail "la double authentification ne s'active pas"
api 192.168.77.2 login "{\"user\":\"admin\",\"password\":\"$password\"}" | grep -q '"otp":true' || fail "le code n'est pas demandé"
docker exec $old homenetwork otp-reset | tee "$work/sortie"
grep -q "removed for “admin”" "$work/sortie" || fail "otp-reset ne marche pas"
login 192.168.77.2

step "Nouvelle version de dnsmasq : trouvée, essayée, puis installée avec le vrai apt"
# Un dépôt local avec les paquets de Debian, renumérotés comme une mise à jour.
docker exec $old bash -euc '
  mkdir /srv/depot && cd /srv/depot && apt-get update -qq && apt-get download dnsmasq dnsmasq-base >/dev/null 2>&1
  for p in dnsmasq dnsmasq-base; do
    dpkg-deb -R "$p"_*.deb "$p"; rm "$p"_*.deb
    v=$(sed -n "s/^Version: //p" "$p/DEBIAN/control"); sed -i "s/^Version: .*/Version: $v+essai1/; s/(= $v)/(= $v+essai1)/" "$p/DEBIAN/control"
    dpkg-deb -b "$p" "$p.deb" >/dev/null
    { cat "$p/DEBIAN/control"; echo "Filename: ./$p.deb"; echo "Size: $(stat -c %s "$p.deb")"; echo "SHA256: $(sha256sum "$p.deb" | cut -d" " -f1)"; echo; } >> Packages
  done
  echo "deb [trusted=yes] file:/srv/depot ./" > /etc/apt/sources.list.d/essai.list'
finished() {  # attend la fin d'une recherche ou d'une mise à jour
  for _ in $(seq 120); do sleep 1; api 192.168.77.2 dnsmasq > "$work/paquet" 2>/dev/null && grep -q '"step":""' "$work/paquet" && return 0; done
  fail "dnsmasq : toujours en cours"
}
api 192.168.77.2 dnsmasq/check '{}' >/dev/null; finished
grep -q '"tried":true' "$work/paquet" && grep -q '"problem":""' "$work/paquet" && grep -q '"version":"[^"]*+essai1"' "$work/paquet" || { cat "$work/paquet"; fail "nouvelle version pas trouvée, ou pas essayée"; }
api 192.168.77.2 state | grep -q '"package":{' || fail "rien ne signale la nouvelle version"
sum=$(docker exec $old bash -c 'cat /etc/dnsmasq.conf /etc/dnsmasq.d/*.conf | sha256sum')
api 192.168.77.2 dnsmasq/update '{}' >/dev/null; finished
python3 -c 'import json, sys; x = json.load(open(sys.argv[1])); print(x["last"]["text"], x["error"]); assert x["last"]["ok"] and not x["found"]' "$work/paquet" || { cat "$work/paquet"; fail "mise à jour de dnsmasq ratée"; }
docker exec $old dpkg-query -W -f '${Package} ${Version} ${db:Status-Status}\n' dnsmasq dnsmasq-base | tee "$work/sortie"
[ "$(grep -c '+essai1 installed' "$work/sortie")" = 2 ] || fail "paquets pas à jour"
[ "$sum" = "$(docker exec $old bash -c 'cat /etc/dnsmasq.conf /etc/dnsmasq.d/*.conf | sha256sum')" ] || fail "la configuration a changé"
active $old dnsmasq || fail "dnsmasq ne tourne plus"
docker exec $old rm -r /etc/apt/sources.list.d/essai.list /srv/depot
resolves 192.168.77.2; lease | tee "$work/bail" | tail -n 1
grep -q "obtained from 192.168.77.2" "$work/bail" || fail "pas de bail après la mise à jour"

step "Export depuis l'interface"
curl -sS -b "$jar" -H 'X-Requested-With: homenetwork' -H 'Content-Type: application/json' -d "{\"phrase\":\"$phrase\"}" -o "$work/export.json" http://192.168.77.2:8053/api/export
head -c 420 "$work/export.json"; echo

step "Import sur une machine neuve qui garde son adresse, au clavier"
fresh
docker cp -q "$work/export.json" $new:/root/export.json
echo $phrase | docker exec -i $new homenetwork import /root/export.json --keep-address | tee "$work/sortie"
grep -q "Switch off the old server" "$work/sortie" || fail "l'ancien serveur n'a pas été vu"
active $new dnsmasq && fail "deux serveurs DHCP en même temps"
docker stop -t 5 $old >/dev/null
login 192.168.77.250                                      # avec le mot de passe de l'ancien serveur
api 192.168.77.250 service/start '{}' | grep -q '"ok":true' || fail "« Démarrer » ne marche pas"
docker exec $new systemctl is-enabled dnsmasq || fail "dnsmasq ne redémarrerait pas avec la machine"
resolves 192.168.77.250
docker exec $new cat /etc/dnsmasq.d/90-interface.conf
docker exec $new grep -q "option:dns-server,192.168.77.250" /etc/dnsmasq.d/90-interface.conf || fail "les appareils recevraient l'ancien DNS"
docker exec $new grep -rqE "192\.168\.77\.2([^0-9]|$)" /etc/dnsmasq.d /etc/dnsmasq.conf && fail "il reste l'ancienne adresse"
lease | tee "$work/bail" | tail -n 1
grep -q "obtained from 192.168.77.250" "$work/bail" || fail "pas de bail depuis la nouvelle adresse"
docker rm -f $new >/dev/null; docker start $old >/dev/null
for _ in $(seq 30); do active $old dnsmasq && break; sleep 1; done

step "Import depuis la page Service, sur une machine neuve qui prendra l'adresse de l'ancienne"
fresh
login 192.168.77.250 provisoire-essai
curl -sS -m 60 -b "$jar" -H 'X-Requested-With: homenetwork' -F "file=@$work/export.json" -F "phrase=$phrase" http://192.168.77.250:8053/api/import/open | tee "$work/ouvert"; echo
grep -q '"alive":\["192.168.77.2"\]' "$work/ouvert" || fail "l'ancien serveur n'a pas été vu"
ident=$(python3 -c 'import json, sys; print(json.load(open(sys.argv[1]))["id"])' "$work/ouvert")
api 192.168.77.250 import/run "{\"id\":\"$ident\",\"keep\":false}" | grep -q '"ok":true' || fail "import refusé"
for _ in $(seq 40); do sleep 1; curl -s -m 5 "http://192.168.77.250:8053/api/import/result?id=$ident" > "$work/resultat" && grep -q '"ok"' "$work/resultat" && break; done
cat "$work/resultat"
grep -q '"ok":true' "$work/resultat" && grep -q "Give this machine the address 192.168.77.2" "$work/resultat" || fail "compte rendu inattendu"
active $new dnsmasq && fail "deux serveurs DHCP en même temps"
login 192.168.77.250
api 192.168.77.250 state | grep -q '"waiting":"192.168.77.2"' || fail "l'attente n'est pas dite dans l'interface"
docker stop -t 5 $old >/dev/null
docker network disconnect $net $new; docker network connect --ip 192.168.77.2 $net $new
for _ in $(seq 20); do active $new dnsmasq && break; sleep 1; done
active $new dnsmasq || fail "dnsmasq n'a pas démarré tout seul"
for _ in $(seq 15); do docker exec $new journalctl -u homenetwork --no-pager -o cat | grep "Old server's address received: dnsmasq is running" && break; sleep 1; done
docker exec $new test ! -e /var/lib/homenetwork/reprise.json || fail "la reprise n'est pas finie"
login 192.168.77.2; resolves 192.168.77.2
docker exec $new grep -qi "02:42:ac:00:00:99" /var/lib/misc/dnsmasq.leases || fail "bail perdu"
docker restart -t 5 $new >/dev/null
for _ in $(seq 30); do active $new dnsmasq && active $new homenetwork && break; sleep 1; done
active $new dnsmasq && active $new homenetwork || fail "un service ne redémarre pas avec la machine"
login 192.168.77.2; resolves 192.168.77.2

step "La machine change d'adresse, et l'interface adapte la configuration"
docker network disconnect $net $new; docker network connect --ip 192.168.77.3 $net $new; sleep 6
login 192.168.77.3
api 192.168.77.3 state | python3 -c 'import json, sys; a = json.load(sys.stdin)["address"]; print(a); assert (a["old"], a["new"]) == ("192.168.77.2", "192.168.77.3")' || fail "changement d'adresse non signalé"
api 192.168.77.3 address-moved/adapt '{"old":"192.168.77.2","new":"192.168.77.3"}' | grep -q '"ok":true' || fail "adaptation refusée"
api 192.168.77.3 pending/apply '{}'; echo
api 192.168.77.3 state | grep -q '"address":null' || fail "le changement est encore signalé"
lease | tee "$work/bail" | tail -n 1
grep -q "obtained from 192.168.77.3" "$work/bail" || fail "pas de bail depuis la nouvelle adresse"
docker exec $new grep -q "option:dns-server,192.168.77.3" /etc/dnsmasq.d/90-interface.conf || fail "les appareils recevraient l'ancien DNS"
resolves 192.168.77.3

step "Désinstallation, avec les commandes du guide"
guide() {  # titre : lance les commandes de cette partie d'INSTALLATION.md
  local lines; lines=$(awk -v title="### $1" '$0 == title {on = 1; next} /^##/ {on = 0} on && /^    / {print substr($0, 5)}' INSTALLATION.md)
  [ -n "$lines" ] || fail "partie « $1 » introuvable dans le guide"
  docker exec $new bash -ec "$lines" || fail "guide : $1"
}
guide "Remove HomeNetwork, keep dnsmasq"
docker exec $new bash -c '[ -n "$(ls -d /opt/homenetwork /etc/homenetwork /etc/systemd/system/homenetwork.service /usr/local/sbin/homenetwork 2>/dev/null)" ]' && fail "il reste des fichiers"
curl -s -m 3 -o /dev/null http://192.168.77.3:8053/ && fail "l'interface répond encore"
lease | tee "$work/bail" | tail -n 1
grep -q "obtained from 192.168.77.3" "$work/bail" || fail "dnsmasq ne sert plus après le retrait de l'interface"
docker exec $new bash /root/depot/install.sh < /dev/null | tail -n 1         # réinstaller retrouve les comptes, sans rien demander
login 192.168.77.3; resolves 192.168.77.3
guide "Remove HomeNetwork, keep dnsmasq"
guide "Put dnsmasq's original configuration back"
active $new dnsmasq || fail "dnsmasq ne tourne pas avec sa configuration d'origine"
docker exec $new grep -rqE "^(dhcp-range|domain|host-record)=" /etc/dnsmasq.conf /etc/dnsmasq.d && fail "il reste des réglages de HomeNetwork"
docker exec $new grep -rq "dhcp-range=192.168.77" /root/dnsmasq.d /root/dnsmasq.conf || fail "la configuration retirée n'a pas été copiée"
guide "Erase HomeNetwork's data"
guide "Remove dnsmasq as well"
docker exec $new bash -c '[ -n "$(ls -d /var/lib/homenetwork* /etc/dnsmasq.d 2>/dev/null; command -v dnsmasq)" ]' && fail "il reste quelque chose"
echo "Tout est retiré."
