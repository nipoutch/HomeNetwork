"""Version de dnsmasq : recherche, essai de la configuration, installation, retour arrière. apt et systemd sont imités ; le vrai apt est essayé dans installation.sh."""
import json
import os
import shutil
import sys
import time

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from homenetwork.conf import ConfError  # noqa: E402
from homenetwork.package import Package  # noqa: E402
from homenetwork.watch import KINDS, Watch  # noqa: E402
from homenetwork.web import create_app  # noqa: E402

pytestmark = pytest.mark.skipif(not shutil.which("dnsmasq"), reason="dnsmasq absent")
HEAD, OLD, NEW = {"X-Requested-With": "homenetwork"}, "2.90-4~deb12u1", "2.90-4~deb12u2"

APT = """#!/bin/sh
cd_=$PWD; echo "$@" >> D/ordres
[ ! -e D/panne ] || { cat D/panne; exit 100; }
inst=$(cat D/installe); cand=$(cat D/depot)
case " $* " in
  *" update "*) cat D/depots 2>/dev/null; exit 0;;
  *" -s "*) [ "$inst" = "$cand" ] || { echo "Inst dnsmasq-base [$inst] ($cand $(cat D/origine) [amd64])"; echo "Inst dnsmasq [$inst] ($cand $(cat D/origine) [all])"; cat D/en-plus 2>/dev/null; }; exit 0;;
  *" --download-only "*) exit 0;;
  *" download "*) for a in "$@"; do case "$a" in dnsmasq*=*) v=${a#*=}; [ "$v" = "$cand" ] || [ ! -e D/plus-d-ancien ] || { echo "E: Version '$v' for '${a%%=*}' was not found"; exit 100; }; echo "$v" > "${a%%=*}_$v.deb";; esac; done;;
  *" install "*) [ ! -e D/rien-installe ] || { echo "E: Internal Error"; exit 100; }; echo "$cand" > D/installe; [ ! -e D/installation-ratee ] || exit 100;;
esac
"""
QUERY = """#!/bin/sh
printf 'dnsmasq-base %s installed\\ndnsmasq %s installed\\ndnsmasq-utils  not-installed\\n' "$(cat D/installe)" "$(cat D/installe)"
"""
UNPACK = """#!/bin/sh
mkdir -p "$3/usr/sbin" "$3/usr/share/doc/dnsmasq-base"
printf '#!/bin/sh\\n[ ! -e D/exigeant ] || case "$*" in *--test*) echo "dnsmasq: bad option at line 1 of $3"; exit 1;; esac\\nexec REAL "$@"\\n' > "$3/usr/sbin/dnsmasq"; chmod 755 "$3/usr/sbin/dnsmasq"
printf 'dnsmasq (%s) bookworm-security; urgency=high\\n\\n  * CVE-2026-0001: correction\\n\\n -- Debian <x@debian.org>  Mon, 11 May 2026\\n\\ndnsmasq (OLD) bookworm; urgency=medium\\n\\n  * avant\\n' "$(cat "$2")" | gzip > "$3/usr/share/doc/dnsmasq-base/changelog.Debian.gz"
"""
DPKG = """#!/bin/sh
echo "dpkg $*" >> D/ordres
for a in "$@"; do case "$a" in *.deb) cat "$a" > D/installe;; esac; done
"""
OUTSIDE = """#!/bin/sh
while :; do case "$1" in --*) shift;; *) break;; esac; done
"$@"; r=$?; D/ctl restart; exit $r
"""
# dnsmasq « tourne » tant que la version installée n'est pas dans la liste de celles qui ne démarrent pas.
CTL = """#!/bin/sh
case "$1" in
  restart|start) grep -qx "$(cat D/installe)" D/cassees 2>/dev/null && { rm -f D/actif; exit 1; }; touch D/actif;;
  stop) rm -f D/actif;;
  is-active) [ -e D/actif ];;
  show) [ -e D/actif ] && echo ActiveState=active || echo ActiveState=inactive;;
esac
"""


class Place:
    def __init__(self, folder):
        self.d = folder

    def write(self, name, text=""):
        (self.d / name).write_text(text + "\n" if text else "")

    def read(self, name):
        return (self.d / name).read_text().strip()

    def wait(self):
        for _ in range(300):
            if not self.package.lock.locked():
                return self.package.status()
            time.sleep(0.05)
        raise AssertionError("toujours en cours : " + self.package.step)

    def do(self, work, *args):
        self.package.launch(work, *args)
        return self.wait()


@pytest.fixture
def place(tmp_path, monkeypatch):
    p, tools = Place(tmp_path), tmp_path / "bin"
    tools.mkdir()
    for name, text in {"bin/apt-get": APT, "bin/dpkg-query": QUERY, "bin/dpkg-deb": UNPACK, "bin/dpkg": DPKG, "srun": OUTSIDE, "ctl": CTL}.items():
        (tmp_path / name).write_text(text.replace("D/", f"{tmp_path}/").replace("REAL", shutil.which("dnsmasq")).replace("OLD", OLD))
        (tmp_path / name).chmod(0o755)
    monkeypatch.setenv("PATH", f"{tools}:{os.environ['PATH']}")
    for name, text in {"installe": OLD, "depot": NEW, "origine": "Debian-Security:12/oldstable-security", "c": "domain=maison.lan", "hosts": "", "actif": ""}.items():
        p.write(name, text)
    p.app = create_app({"dnsmasq_conf": str(tmp_path / "c"), "conf_dir": "", "hosts": str(tmp_path / "hosts"), "state_dir": str(tmp_path / "state"),
                        "systemctl": str(tmp_path / "ctl"), "journalctl": "true", "systemd_run": str(tmp_path / "srun")})
    p.package = p.app.package
    return p


def test_found_then_installed(place):
    x = place.do(place.package.check)
    assert x["error"] == "" and x["package"] == OLD and x["checked"] and x["step"] == ""
    assert (x["found"]["version"], x["found"]["security"], x["found"]["tried"], x["found"]["problem"]) == (NEW, True, True, "")
    assert "CVE-2026-0001" in x["found"]["notes"] and "avant" not in x["found"]["notes"] and "x@debian.org" not in x["found"]["notes"]
    assert place.read("installe") == OLD                                     # chercher n'installe rien
    x = place.do(place.package.update, "nicolas")
    assert x["last"]["ok"] and (x["last"]["from"], x["last"]["to"], x["last"]["user"]) == (OLD, NEW, "nicolas") and x["found"] == {} and place.read("installe") == NEW
    orders = place.read("ordres").splitlines()
    # Tout est téléchargé avant que dnsmasq ne s'arrête, et vos fichiers de configuration sont gardés.
    last = next(i for i, r in enumerate(orders) if "--force-confold" in r)
    assert any("--download-only" in r for r in orders[:last]) and any(f"dnsmasq-base={OLD}" in r for r in orders[:last])
    assert "déjà à jour" in place.do(place.package.update)["error"] and Package(place.app.store).status()["last"]["ok"]


def test_configuration_refused_by_the_new_version(place):
    place.write("exigeant")
    x = place.do(place.package.check)
    assert "refuse cette configuration" in x["found"]["problem"]
    x = place.do(place.package.update)
    assert "Rien n'a changé" in x["error"] and place.read("installe") == OLD and not x["last"]


def test_where_programs_cannot_run(place, monkeypatch):
    """/tmp est souvent monté « noexec ». Si aucun dossier ne convient, la version est proposée quand même, sans dire qu'elle a été essayée."""
    tried = []
    real = place.package._trial
    monkeypatch.setattr(place.package, "_trial", lambda plan, folder: tried.append(folder) or real(plan, folder))
    assert place.do(place.package.check)["found"]["tried"] and tried[0].startswith(str(place.d / "state")) and not os.path.exists(tried[0])
    unpack = place.d / "bin/dpkg-deb"
    unpack.write_text(unpack.read_text().replace("chmod 755", "chmod 644"))
    x = place.do(place.package.check)
    assert x["error"] == "" and x["found"]["version"] == NEW and not x["found"]["tried"]


def test_new_version_does_not_start(place):
    place.write("cassees", NEW)
    x = place.do(place.package.update)
    assert not x["last"]["ok"] and "a été remise et dnsmasq tourne" in x["last"]["text"] and place.read("installe") == OLD and place.app.store.active()
    place.write("plus-d-ancien")                                             # l'ancienne version a quitté les dépôts
    x = place.do(place.package.update)
    assert "n'a pas pu être remise" in x["last"]["text"] and "apt install -f" in x["last"]["text"]


def test_installation_fails_but_dnsmasq_runs(place):
    place.write("installation-ratee")
    place.write("plus-d-ancien")
    x = place.do(place.package.update)
    assert "mais dnsmasq tourne" in x["last"]["text"], x


def test_apt_installs_nothing(place):
    place.write("rien-installe")
    x = place.do(place.package.update)
    assert not x["last"]["ok"] and "apt n'a rien installé" in x["last"]["text"] and "Internal Error" in x["last"]["log"]
    assert "dpkg --force" not in place.read("ordres") and place.read("installe") == OLD


def test_stopped_dnsmasq_stays_stopped(place):
    """Après un import, dnsmasq attend l'adresse de l'ancien serveur : le mettre à jour ne doit pas donner deux serveurs DHCP."""
    (place.d / "actif").unlink()
    assert place.do(place.package.update)["last"]["ok"] and not place.app.store.active()


def test_what_apt_says(place):
    place.write("panne", "Reading package lists...\nE: Could not get lock /var/lib/dpkg/lock-frontend")
    assert place.do(place.package.check)["error"] == "apt a refusé : Could not get lock /var/lib/dpkg/lock-frontend"
    (place.d / "panne").unlink()
    place.write("depots", "Err:1 http://deb.debian.org bookworm InRelease\nW: Failed to fetch http://deb.debian.org/debian/dists/bookworm/InRelease  Temporary failure resolving")
    assert "n'a pas répondu" in place.do(place.package.check)["warn"]
    place.write("en-plus", "Remv resolvconf [1.91]")
    assert "retirerait resolvconf" in place.do(place.package.update)["error"] and place.read("installe") == OLD
    place.write("en-plus", "Inst libnettle8 [3.8] (3.9 Debian:12/oldstable [amd64])")
    x = place.do(place.package.check)
    assert x["found"]["others"] == ["libnettle8"]


def test_upgraded_by_someone_else(place):
    place.do(place.package.check)
    assert place.package.available()["version"] == NEW
    place.write("installe", NEW)                                             # par une mise à jour du système, ou en SSH
    assert place.package.available() == {}


def test_once_a_day(place, monkeypatch):
    calls = []
    monkeypatch.setattr(place.package, "launch", lambda work: calls.append(work))
    place.package.daily()
    place.package._save(checked=time.time() - 3600)
    place.package.daily()
    place.package._save(checked=time.time() - 90000)
    place.package.daily()
    place.package.tried = time.time() - 60                                   # le dernier essai vient d'échouer
    place.package.daily()
    assert len(calls) == 2


def test_not_from_a_package(place, monkeypatch):
    (place.d / "bin/dpkg-query").write_text("#!/bin/sh\necho 'dpkg-query: no packages found matching dnsmasq'; exit 1\n")
    x = place.package.status()
    assert not x["managed"] and x["version"] and "HomeNetwork ne peut pas" in place.do(place.package.check)["error"]


def test_interface_and_alerts(place):
    app = place.app
    app.users.create("admin", "motdepasse-essai", "admin")
    app.users.create("invite", "motdepasse-essai", "lecture")
    admin, reader = app.test_client(), app.test_client()
    for c, who in ((admin, "admin"), (reader, "invite")):
        c.post("/api/login", json={"user": who, "password": "motdepasse-essai"}, headers=HEAD)
    assert reader.get("/api/dnsmasq").status_code == reader.post("/api/dnsmasq/update", headers=HEAD).status_code == 403
    assert admin.get("/api/state").json["package"] is None
    assert admin.post("/api/dnsmasq/check", headers=HEAD).json["step"]
    assert "déjà en cours" in admin.post("/api/dnsmasq/update", headers=HEAD).json["error"]
    place.wait()
    assert admin.get("/api/state").json["package"] == {"version": NEW, "security": True} and reader.get("/api/state").json["package"] is None
    assert admin.post("/api/dnsmasq/autre", headers=HEAD).status_code == 400
    facts = app.watch.facts()
    (said,) = [e for e in app.watch.events([], facts, time.time()) if e["type"] == "version"]
    assert said["title"] == "Mise à jour de sécurité de dnsmasq" and NEW in said["message"]
    assert not app.watch.events([], facts, time.time())                      # dit une seule fois


def test_new_kinds_of_alerts_are_on(place):
    state = place.d / "state"
    (state / "alerts.json").write_text('{"url": "", "kinds": ["service"]}')                                       # réglé avec la 2.2.0
    assert set(KINDS) - set(Watch(str(state), list, dict, str).kinds) == {"dnsmasq", "proxy", "appareil", "certificat"}
    before = json.dumps([k for k in KINDS if k != "version"])                                                     # avec la 2.3.0, « connexion » refusée
    (state / "alerts.json").write_text('{"url": "", "kinds": ["service"], "all": %s}' % before)
    assert set(Watch(str(state), list, dict, str).kinds) == {"service", "version"}


def test_two_at_once(place):
    place.package.lock.acquire()
    with pytest.raises(ConfError):
        place.package.launch(place.package.check)
