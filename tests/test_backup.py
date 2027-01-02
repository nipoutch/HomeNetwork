"""Export complet : chiffrement, contenu, et restauration sur une machine jetable."""
import io
import json
import os
import re
import shutil
import sys
import tarfile
import urllib.parse

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from homenetwork import VERSION  # noqa: E402
from homenetwork import backup as B  # noqa: E402
from homenetwork.address import in_ranges, move_address  # noqa: E402
from homenetwork.backup import export  # noqa: E402
from homenetwork.conf import ConfError  # noqa: E402
from homenetwork.web import create_app  # noqa: E402

pytestmark = pytest.mark.skipif(not shutil.which("openssl"), reason="openssl absent")
PHRASE = "une phrase de passe à moi"


@pytest.fixture
def app(tmp_path):
    (tmp_path / "noms").write_text("10.0.0.5 nas\n")
    (tmp_path / "c").write_text(f"domain=maison.lan\ninterface=eth0\naddn-hosts={tmp_path}/noms\nlog-facility={tmp_path}/journal\ndhcp-leasefile={tmp_path}/baux\n")
    for name in ("hosts", "journal", "baux"):
        (tmp_path / name).write_text("")
    app = create_app({"dnsmasq_conf": str(tmp_path / "c"), "conf_dir": "", "hosts": str(tmp_path / "hosts"), "state_dir": str(tmp_path / "state")})
    app.users.create("admin", "motdepasse-essai", "admin")
    app.users.create("invite", "motdepasse-essai", "lecture")
    app.shells.save(["nas"], app.shells.save_login("", {"user": "root", "password": "MOTSECRET", "key": app.shells.save_key("", {})}))
    return app


def client(app, user):
    c, head = app.test_client(), {"X-Requested-With": "homenetwork"}
    c.post("/api/login", json={"user": user, "password": "motdepasse-essai"}, headers=head)
    return lambda path, data: c.post("/api/" + path, json=data, headers=head)


def opened(blob: bytes, phrase=PHRASE) -> dict[str, bytes]:
    inside = tarfile.open(fileobj=io.BytesIO(B.unseal(B.sealed(blob), phrase)))
    return {m.name: inside.extractfile(m).read() for m in inside}


def test_seal():
    data = os.urandom(300_000)
    blob = B.seal(data, PHRASE)
    assert B.unseal(blob, PHRASE) == data and blob != B.seal(data, PHRASE)
    for bad, phrase in ((blob, PHRASE + "x"), (blob[:-1], PHRASE), (blob[:100] + bytes([blob[100] ^ 1]) + blob[101:], PHRASE), (b"autre chose", PHRASE)):
        with pytest.raises(ConfError):
            B.unseal(bad, phrase)


def test_content(app, tmp_path):
    admin = client(app, "admin")
    assert client(app, "invite")("export", {"phrase": PHRASE}).status_code == 403
    assert admin("export", {"phrase": "court"}).status_code == 400
    res = admin("export", {"phrase": PHRASE})
    name = re.search(r'filename="([^"]+)"', res.headers["Content-Disposition"]).group(1)
    said = json.loads(res.data)
    assert re.fullmatch(r"homenetwork-[\w.-]+\.json", name) and said["version"] == VERSION and "Importer" in said["import"] and b"MOTSECRET" not in res.data
    files = opened(res.data)
    root = "machine" + str(tmp_path)
    assert {root + "/c", root + "/noms", root + "/hosts", root + "/baux", "state/users.json", "state/ssh.json", "state/logins.json", "state/keys.json", "state/ssh-cles/1"} <= set(files)
    assert root + "/journal" not in files and "state/secret" not in files and b"MOTSECRET" in files["state/ssh.json"]
    for bad in (b"", b"rien", b"{}", b'{"format": "autre", "donnees": ""}', res.data[:2000], b"#!/bin/bash\necho\n"):
        with pytest.raises(ConfError):
            B.sealed(bad)


def test_hosts_of_the_new_machine():
    old = "127.0.0.1 localhost\n127.0.1.1 vieux\n::1 ip6-localhost\n# --- BEGIN PVE ---\n10.0.0.2 vieux.lan vieux\n# --- END PVE ---\n10.0.0.77 imprimante # salon\n10.0.0.1 box\n"
    new = "127.0.0.1 localhost\n127.0.1.1 neuf\n10.0.0.1 box\n"
    assert B.merge_hosts(old, new) == new + "10.0.0.77 imprimante # salon\n"
    assert B.merge_hosts("127.0.0.1 localhost\n", new) == new


def test_network_card():
    text = "interface=eth0\ndhcp-range=interface:eth0,10.0.0.10,10.0.0.20\nhost-record=eth0.maison.lan,10.0.0.5\ninterface=eth01\n# interface=eth0"
    assert B.rename_card(text, "eth0", "ens18") == "interface=ens18\ndhcp-range=interface:ens18,10.0.0.10,10.0.0.20\nhost-record=eth0.maison.lan,10.0.0.5\ninterface=eth01\n# interface=eth0"
    assert B._wants(["interface=eth0,wlan* # x\nlisten-address=127.0.0.1,10.0.0.2\n#interface=eth9"]) == ({"eth0"}, {"10.0.0.2"})


def test_new_address():
    conf = """listen-address=127.0.0.1,10.0.0.2
dhcp-option=option:dns-server,10.0.0.2,1.1.1.1
dhcp-host=aa:bb:cc:dd:ee:ff,10.0.0.2,dns
dhcp-range=10.0.0.20,10.0.0.90,12h
address=/maison.lan/10.0.0.2
host-record=dns.maison.lan,10.0.0.2 # serveur
ptr-record=2.0.0.10.in-addr.arpa,dns.maison.lan
server=/lan/10.0.0.2#5353
host-record=a,10.0.0.20
host-record=b,110.0.0.2
cname=10.0.0.2.lan,x
# listen-address=10.0.0.2"""
    after = move_address(conf, "10.0.0.2", "10.0.0.250").split("\n")
    changed = {i for i, (a, b) in enumerate(zip(conf.split("\n"), after)) if a != b}
    assert changed == {0, 1, 4, 5, 6, 7}
    assert after[1] == "dhcp-option=option:dns-server,10.0.0.250,1.1.1.1" and after[6] == "ptr-record=250.0.0.10.in-addr.arpa,dns.maison.lan"
    assert move_address("10.0.0.2 dns\n10.0.0.21 nas", "10.0.0.2", "10.0.0.3") == "10.0.0.3 dns\n10.0.0.21 nas"
    assert in_ranges("10.0.0.50", [conf]) and not in_ranges("10.0.0.250", [conf])


def test_starts_when_the_address_arrives(tmp_path, monkeypatch):
    app = create_app({"dnsmasq_conf": str(tmp_path / "c"), "conf_dir": "", "hosts": str(tmp_path / "hosts"), "state_dir": str(tmp_path / "state")})
    mark, calls, cards = tmp_path / "state" / B.WAITING, [], [[], ["10.0.0.9/24"], ["10.0.0.2/24"]]
    mark.write_text('{"addresses": ["10.0.0.2"]}')
    monkeypatch.setattr(B, "_machine", lambda: {"cards": [{"addresses": cards.pop(0)}]})
    monkeypatch.setattr(app.store.service, "enable", lambda: calls.append("enable") or (0, ""))
    monkeypatch.setattr(app.store, "restart", lambda: calls.append("restart") or (True, ""))
    B.resume(app.store, wait=0)
    assert calls == ["enable", "restart"] and not cards and not mark.exists()
    B.resume(app.store, wait=0)                    # plus rien à attendre
    assert len(calls) == 2


class Place:
    """Une machine de poche : ses fichiers, ses adresses, un systemctl qui note tout, et l'ancien serveur qui répond ou non."""

    def __init__(self, tmp, monkeypatch):
        self.tmp, self.log, self.state, self.config = tmp, tmp / "systemctl.log", tmp / "lib" / "homenetwork", tmp / "etc" / "config.json"
        self.own, self.alive = ["10.0.0.2/24"], []
        (tmp / "conf.d").mkdir()
        (tmp / "etc").mkdir()
        (tmp / "lib").mkdir()
        for name, text in (("systemctl", f'echo "$*" >> {self.log}\n[ "$1" = show ] && echo ActiveState=active\nexit 0\n'),
                           ("systemd-run", 'while [ "${1#--}" != "$1" ]; do case "$1" in --property=WorkingDirectory=*) cd "${1#*=*=}";; esac; shift; done\n"$@"\n')):
            (tmp / name).write_text("#!/bin/bash\n" + text)
            (tmp / name).chmod(0o755)
        self.settings = {"dnsmasq_conf": str(tmp / "c"), "conf_dir": f"{tmp}/conf.d,*.conf", "hosts": str(tmp / "hosts"), "state_dir": str(self.state), "lease_file": str(tmp / "baux"),
                         "systemctl": str(tmp / "systemctl"), "systemd_run": str(tmp / "systemd-run")}
        self.config.write_text(json.dumps(self.settings))
        (tmp / "hosts").write_text("127.0.0.1 localhost\n")
        (tmp / "c").write_text("domain=maison.lan\n")
        monkeypatch.setattr(B, "_machine", lambda: {"host": "vieux", "gateway": "10.0.0.1", "cards": [{"name": "eth0", "addresses": self.own}]})
        monkeypatch.setattr("homenetwork.presence.ping_all", lambda ips: [ip for ip in ips if ip in self.alive])
        monkeypatch.setattr("homenetwork.store.time.sleep", lambda s: None)

    def files(self, conf, extra="", leases=""):
        (self.tmp / "c").write_text(conf)
        (self.tmp / "conf.d" / "90-interface.conf").write_text(extra) if extra else (self.tmp / "conf.d" / "90-interface.conf").unlink(missing_ok=True)
        (self.tmp / "baux").write_text(leases)

    def app(self):
        return create_app(json.loads(self.config.read_text()), str(self.config))

    def fresh(self):
        """Une installation neuve, à la place : un compte provisoire, une configuration d'essai."""
        shutil.rmtree(self.state)
        self.files("# neuf\n", "dhcp-range=10.0.0.150,10.0.0.160,1h\n")
        self.config.write_text(json.dumps(self.settings))
        app = self.app()
        app.users.create("admin", "provisoire-essai", "admin")
        self.log.write_text("")
        return app

    def text(self, name="c"):
        return (self.tmp / name).read_text()

    def calls(self):
        return [r for r in self.log.read_text().splitlines() if r.split()[0] in ("stop", "disable", "enable", "restart", "start")]


CONF = "domain=maison.lan\ninterface=vieille0\nlisten-address=10.0.0.2\ndhcp-option=option:dns-server,10.0.0.2\nhost-record=nas.maison.lan,10.0.0.5\n"


@pytest.fixture
def place(tmp_path, monkeypatch):
    p = Place(tmp_path, monkeypatch)
    p.files(CONF, leases="1 aa:bb:cc:dd:ee:ff 10.0.0.60 tel *\n")
    p.config.write_text(json.dumps({**p.settings, "reverse_name": "rp"}))
    app = p.app()
    app.users.create("papa", "motdepasse-essai", "admin")
    app.shells.save(["nas"], app.shells.save_login("", {"user": "root", "password": "MOTSECRET", "key": app.shells.save_key("", {})}))
    app.store.stage({str(tmp_path / "c"): CONF + "host-record=attente.maison.lan,10.0.0.2\n"}, "Ajout")
    p.export = export(app.store, PHRASE, str(p.config))[1]
    return p


def test_import_on_the_same_address(place):
    place.fresh()
    found = B.Import(place.export, PHRASE, place.settings, str(place.config))
    x = found.summary()
    assert (x["host"], x["users"], x["ssh"], x["home"], x["cards"], x["alive"]) == ("vieux", 1, 1, True, [{"old": "vieille0", "new": "eth0"}], [])
    out = found.run()
    assert out["ok"] and not out["todo"] and not out["warn"], out
    assert place.text() == CONF.replace("vieille0", "eth0") and "10.0.0.60" in place.text("baux")
    assert not (place.tmp / "conf.d" / "90-interface.conf").exists() and "90-interface.conf" in out["done"][1]     # l'essai d'ici ne se mélange pas
    assert json.loads((place.state / "ssh.json").read_text())["nas"]["password"] == "MOTSECRET"
    assert (place.state / "ssh-cles" / "1").stat().st_mode & 0o777 == 0o600              # ssh refuse une clé que d'autres peuvent lire
    assert json.loads(place.config.read_text()) == {"reverse_name": "rp", **{k: place.settings[k] for k in ("conf_dir", "dnsmasq_conf", "hosts", "lease_file", "state_dir", "systemctl", "systemd_run")}}
    assert place.calls() == ["stop dnsmasq", "enable dnsmasq", "restart dnsmasq"]
    app = place.app()
    assert app.users.get("papa") and not app.users.get("admin")
    assert "interface=eth0" in app.store.pending[str(place.tmp / "c")]["text"] and not app.store.conflicts()
    kept = next(place.state.parent.glob("homenetwork.avant-*"))
    with tarfile.open(kept / "avant-import.tar.gz") as tar:
        assert any(n.endswith("90-interface.conf") for n in tar.getnames())


def test_import_waits_for_the_old_address(place):
    place.fresh()
    place.own, place.alive = ["10.0.0.250/24"], ["10.0.0.2"]
    found = B.Import(place.export, PHRASE, place.settings, str(place.config))
    x = found.summary()
    assert (x["home"], x["expected"], x["own"], x["new"], x["far"], x["alive"]) == (False, ["10.0.0.2"], ["10.0.0.250"], "10.0.0.250", False, ["10.0.0.2"])
    out = found.run()
    assert out["ok"] and "Éteignez" in out["todo"][0] and "Donnez l'adresse 10.0.0.2" in out["todo"][1]
    assert "listen-address=10.0.0.2" in place.text() and place.calls() == ["stop dnsmasq", "disable dnsmasq"]
    assert place.app().address.status() == {"waiting": "10.0.0.2"}


def test_import_keeps_the_new_address(place):
    place.fresh()
    place.own, place.alive = ["10.0.0.250/24"], ["10.0.0.2"]
    out = B.Import(place.export, PHRASE, place.settings, str(place.config)).run(keep=True)
    assert out["ok"] and "(2 lignes)" in " ".join(out["done"]) and "Démarrer" in out["todo"][0] and "clés SSH" in out["todo"][-1]
    assert "listen-address=10.0.0.250" in place.text() and "dns-server,10.0.0.250" in place.text() and place.calls()[-1] == "disable dnsmasq"
    app = place.app()
    assert "attente.maison.lan,10.0.0.250" in app.store.pending[str(place.tmp / "c")]["text"] and not app.store.conflicts()
    place.fresh()
    place.alive = []
    assert B.Import(place.export, PHRASE, place.settings, str(place.config)).run(keep=True)["ok"] and place.calls()[-1] == "restart dnsmasq"


def test_import_on_another_network(place):
    place.fresh()
    place.own = ["192.168.7.9/24"]
    found = B.Import(place.export, PHRASE, place.settings, str(place.config))
    x = found.summary()
    assert x["far"] and not x["new"]
    with pytest.raises(ConfError):
        found.run(keep=True)
    assert "autre réseau" in " ".join(found.run()["warn"])


def test_failed_import_changes_nothing(place, monkeypatch):
    app = place.fresh()
    before = (place.text(), place.text("conf.d/90-interface.conf"), place.config.read_text(), sorted(os.listdir(place.state)))
    monkeypatch.setattr(B, "sha", lambda t: 1 / 0)
    with pytest.raises(ZeroDivisionError):
        B.Import(place.export, PHRASE, place.settings, str(place.config)).run()
    assert before == (place.text(), place.text("conf.d/90-interface.conf"), place.config.read_text(), sorted(os.listdir(place.state)))
    assert app.users.get("admin") and place.calls()[-1] == "restart dnsmasq" and not list(place.state.parent.glob("*.avant-*"))


def test_import_from_the_service_page(place, monkeypatch):
    app = place.fresh()
    app.users.create("invite", "motdepasse-essai", "lecture")
    c, head = app.test_client(), {"X-Requested-With": "homenetwork"}
    send = lambda c, phrase, blob=place.export: c.post("/api/import/open", data={"file": (io.BytesIO(blob), "x.json"), "phrase": phrase}, headers=head)  # noqa: E731
    assert send(c, PHRASE).status_code == 401
    guest = app.test_client()
    guest.post("/api/login", json={"user": "invite", "password": "motdepasse-essai"}, headers=head)
    assert send(guest, PHRASE).status_code == 403
    c.post("/api/login", json={"user": "admin", "password": "provisoire-essai"}, headers=head)
    assert "Phrase" in send(c, "mauvaise").json["error"] and "pas un export" in send(c, PHRASE, b"rien").json["error"]
    assert send(c, PHRASE, place.export + b" " * 9_000_000).status_code == 200                     # un export peut dépasser 8 Mo
    assert c.post("/api/pending", data=b"x" * 9_000_000, headers=head).status_code in (405, 413)
    x = send(c, PHRASE).json
    assert x["host"] == "vieux" and "expiré" in c.post("/api/import/run", json={"id": "autre"}, headers=head).json["error"]
    # Le processus séparé n'a pas nos remplacements : il voit les vraies adresses de cette machine.
    assert c.post("/api/import/run", json={"id": x["id"], "keep": False}, headers=head).json == {"ok": True}
    after = place.app().test_client()
    assert after.get("/api/import/result?id=autre").json == {"result": None}
    out = after.get(f"/api/import/result?id={x['id']}").json["result"]
    assert out["ok"] and "Configuration de vieux importée" in out["done"][0]
    assert place.app().users.get("papa") and sorted(os.listdir(place.state / "import")) == ["resultat.json"]
    lines = place.log.read_text().splitlines()
    assert lines.index("stop homenetwork") < lines.index("stop dnsmasq") < lines.index("start homenetwork")


def test_big_files_are_announced(place, monkeypatch, capsys):
    """Une liste de blocage trop grosse n'est pas emportée : l'export et l'import le disent."""
    (place.tmp / "blocage").write_text("0.0.0.0 pub.example\n" * 200)
    place.files(CONF + f"addn-hosts={place.tmp}/blocage\n")
    place.config.write_text(json.dumps(place.settings))
    app = place.app()
    name, blob, made = export(app.store, PHRASE, str(place.config))
    assert f"{place.tmp}/blocage" in made["files"] and made["left"] == []
    monkeypatch.setattr(B, "BIG", 2000)
    admin = place.app()
    admin.users.create("chef", "motdepasse-essai", "admin")
    res = client(admin, "chef")("export", {"phrase": PHRASE})
    assert json.loads(urllib.parse.unquote(res.headers["X-Left-Out"])) == [f"{place.tmp}/blocage"] and not any("blocage" in n for n in opened(res.data))
    out = B.Import(res.data, PHRASE, place.settings, str(place.config)).run()
    assert out["ok"] and out["warn"] == [f"Trop gros, ces fichiers ne sont pas dans l'export : {place.tmp}/blocage. Recopiez-les depuis l'ancien serveur."]


def test_leftovers_of_another_machine_are_ignored(place):
    """Alertes déjà dites, sessions, clé de session : propres à l'ancien serveur, même dans un export fait par une version plus ancienne."""
    data = io.BytesIO()
    with tarfile.open(fileobj=io.BytesIO(B.unseal(B.sealed(place.export), PHRASE))) as old, tarfile.open(fileobj=data, mode="w:gz") as new:
        for m in old:
            new.addfile(m, old.extractfile(m))
        for name in ("state/alerts-state.json", "state/secret", "state/update/info.json", "state/autre.json"):
            info = tarfile.TarInfo(name)
            info.size = 2
            new.addfile(info, io.BytesIO(b"{}"))
    place.fresh()
    settings = {**place.settings, "service": "dnsmasq-maison"}           # le nom du service est celui d'ici
    found = B.Import.opened(data.getvalue(), settings, str(place.config))
    assert "state/autre.json" in found.entries and not [n for n in found.entries if n.split("/")[1] in ("alerts-state.json", "secret", "update")]
    assert found.run()["ok"] and place.calls()[-1] == "restart dnsmasq-maison"


def no_space(monkeypatch, when):
    """Plus de place dès que « when » le dit, pour les fichiers de configuration."""
    real = B.write_all

    def write_all(texts):
        if when(texts):
            raise OSError(28, "No space left on device")
        real(texts)
    monkeypatch.setattr(B, "write_all", write_all)
    monkeypatch.setattr(B, "atomic_write", lambda path, text: write_all({path: text}))


def test_import_on_a_full_disk(place, monkeypatch):
    place.fresh()
    (place.tmp / "systemctl").write_text((place.tmp / "systemctl").read_text().replace("exit 0", '[ "$1" != is-active ]'))      # dnsmasq était arrêté
    before = (place.text(), place.text("hosts"), place.text("conf.d/90-interface.conf"), place.config.read_text(), sorted(os.listdir(place.state)))
    with monkeypatch.context() as m:
        no_space(m, lambda texts: len(texts) > 1)
        with pytest.raises(OSError):
            B.Import(place.export, PHRASE, place.settings, str(place.config)).run()
    assert before == (place.text(), place.text("hosts"), place.text("conf.d/90-interface.conf"), place.config.read_text(), sorted(os.listdir(place.state)))
    assert place.calls() == ["stop dnsmasq"]                                # arrêté avant, arrêté après
    # Pire : rien ne peut plus s'écrire au moment de tout remettre. La copie reste, et on dit où.
    with monkeypatch.context() as m:
        m.setattr(B, "sha", lambda t: 1 / 0)
        broken = []
        no_space(m, lambda texts: bool(broken) or broken.extend(texts) or False)
        with pytest.raises(B.NotRestored, match=r"n'ont pas pu être remis : .*/c, .*avant-import\.tar\.gz"):
            B.Import(place.export, PHRASE, place.settings, str(place.config)).run()
    with tarfile.open(place.state / "avant-import.tar.gz") as tar:
        assert tar.extractfile(str(place.tmp / "c").lstrip("/")).read() == b"# neuf\n"


def test_the_interface_always_comes_back(place, monkeypatch):
    """Le compte rendu ne peut pas s'écrire : HomeNetwork repart quand même."""
    place.fresh()
    folder = place.state / "import"
    folder.mkdir()
    (folder / "donnees").write_bytes(B.unseal(B.sealed(place.export), PHRASE))
    (folder / "job.json").write_text(json.dumps({"id": "x", "keep": False, "cards": True, "settings": {**B.DEFAULTS, **place.settings}, "config": str(place.config), "lang": "fr"}))
    monkeypatch.setattr(B.time, "sleep", lambda s: None)
    monkeypatch.setattr(B, "write_private", lambda *a: (_ for _ in ()).throw(OSError(28, "No space left on device")))
    with pytest.raises(OSError):
        B.job(str(folder / "job.json"))
    assert place.calls()[0] == "stop homenetwork" and place.calls()[-1] == "start homenetwork"
