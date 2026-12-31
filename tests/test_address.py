"""L'adresse du serveur change : HomeNetwork le remarque et propose d'adapter la configuration."""
import json
import os
import shutil
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from homenetwork import address as A  # noqa: E402
from homenetwork.web import create_app  # noqa: E402

pytestmark = pytest.mark.skipif(not shutil.which("dnsmasq"), reason="dnsmasq absent")
CONF = """domain=maison.lan
listen-address=127.0.0.1,10.0.0.2
dhcp-range=10.0.0.100,10.0.0.200,255.255.255.0,12h
dhcp-option=option:dns-server,10.0.0.2,1.1.1.1
dhcp-host=3c:22:fb:aa:00:02,10.0.0.2,ancien
host-record=dns.maison.lan,10.0.0.2
host-record=nas.maison.lan,10.0.0.20
"""
HOSTS = """127.0.0.1 localhost
# --- BEGIN PVE ---
10.0.0.2 dns.maison.lan dns
# --- END PVE ---
10.0.0.2 serveur
"""


class Server:
    """HomeNetwork, une configuration qui cite 10.0.0.2, et des adresses qu'on change à la main."""

    def __init__(self, tmp, monkeypatch, own=("10.0.0.2/24",)):
        self.tmp, self.state = tmp, tmp / "state"
        (tmp / "c").write_text(CONF)
        (tmp / "hosts").write_text(HOSTS)
        ctl = tmp / "systemctl"
        ctl.write_text("#!/bin/sh\necho ActiveState=active\n")
        ctl.chmod(0o755)
        self.own = list(own)
        monkeypatch.setattr(A, "cards", lambda: [{"name": "eth0", "addresses": self.own}])
        monkeypatch.setattr(A.Address, "CACHE", -1)
        self.start()

    def start(self):
        self.app = create_app({"dnsmasq_conf": str(self.tmp / "c"), "conf_dir": "", "hosts": str(self.tmp / "hosts"), "state_dir": str(self.state), "systemctl": str(self.tmp / "systemctl")})
        for name, role in (("admin", "admin"), ("invite", "lecture")):
            if not self.app.users.get(name):
                self.app.users.create(name, "motdepasse-essai", role)
        self.http = {name: self.login(name) for name in ("admin", "invite")}

    def login(self, name):
        c = self.app.test_client()
        assert c.post("/api/login", json={"user": name, "password": "motdepasse-essai"}, headers={"X-Requested-With": "homenetwork"}).status_code == 200
        return c

    def seen(self, who="admin"):
        return self.http[who].get("/api/state").json["address"]

    def post(self, path, data=None, who="admin"):
        return self.http[who].post("/api/" + path, json=data or {}, headers={"X-Requested-With": "homenetwork"})

    def known(self):
        return json.loads((self.state / A.KNOWN).read_text())["known"]


@pytest.fixture
def server(tmp_path, monkeypatch):
    return Server(tmp_path, monkeypatch)


def test_adapt(server):
    assert server.seen() is None and server.known() == ["10.0.0.2/24"]
    server.own = []                                       # réseau coupé un instant
    assert server.seen() is None and server.known() == ["10.0.0.2/24"]
    server.own = ["10.0.0.5/24"]
    server.start()                                        # le conteneur a redémarré avec sa nouvelle adresse
    found = server.seen()
    assert (found["old"], found["new"], found["lines"], found["in_range"], found["proxied"], found["tiles"], found["keys"]) == ("10.0.0.2", "10.0.0.5", 4, False, [], [], False)
    assert server.seen("invite")["old"] == "10.0.0.2" and server.post("address-moved/adapt", found, "invite").status_code == 403
    assert "encore changé" in server.post("address-moved/adapt", {"old": "10.0.0.2", "new": "10.0.0.6"}).json["error"]

    assert server.post("address-moved/adapt", {"old": "10.0.0.2", "new": "10.0.0.5"}).status_code == 200
    assert (server.tmp / "c").read_text() == CONF and server.seen() is None                   # en attente : plus rien à proposer
    assert server.http["admin"].get("/api/state").json["pending"]["labels"] == ["Adresse du serveur : 10.0.0.2 devient 10.0.0.5"]
    server.post("pending/discard")
    assert server.seen() == found                                                              # abandonné : le bandeau revient
    server.post("address-moved/adapt", found)
    assert server.post("pending/apply").status_code == 200
    assert (server.tmp / "c").read_text() == CONF.replace("127.0.0.1,10.0.0.2", "127.0.0.1,10.0.0.5").replace("server,10.0.0.2,", "server,10.0.0.5,").replace("dns.maison.lan,10.0.0.2", "dns.maison.lan,10.0.0.5")
    assert (server.tmp / "hosts").read_text() == HOSTS.replace("10.0.0.2 serveur", "10.0.0.5 serveur")      # le bloc de Proxmox est à lui
    assert server.seen() is None and server.known() == ["10.0.0.5/24"]


def test_what_else_uses_it(server):
    server.app.proxies.items[0].hosts = [{"domains": ["home.maison.lan"], "host": "10.0.0.2"}, {"domains": ["nas.maison.lan"], "host": "10.0.0.20"}]
    server.app.dashboard.custom = {"perso-1": {"own": True, "title": "DNS", "url": "http://10.0.0.2:8053", "quiet": False}, "perso-2": {"own": True, "title": "NAS", "url": "http://10.0.0.20", "quiet": False},
                                   "home": {"title": "Maison", "direct": False}}
    server.app.shells.keys = {"1": {"name": "clé", "public": "x"}}
    server.seen()
    server.own = ["10.0.0.150/24"]
    found = server.seen()
    assert (found["proxied"], found["tiles"], found["keys"], found["in_range"]) == (["home.maison.lan"], ["DNS"], True, True)


def test_keep(server):
    server.seen()
    server.own = ["10.0.0.5/24"]
    assert server.seen() and server.post("address-moved/keep").status_code == 200
    assert server.seen() is None and server.known() == ["10.0.0.5/24"] and (server.tmp / "c").read_text() == CONF


def test_other_network(server):
    server.seen()
    server.own = ["192.168.7.9/24"]
    found = server.seen()
    assert (found["old"], found["new"], found["own"]) == ("10.0.0.2", "", ["192.168.7.9"])
    assert server.post("address-moved/adapt", {"old": "10.0.0.2", "new": ""}).status_code == 400
    server.own = ["10.0.0.5/24", "10.0.0.6/24"]           # laquelle ? on ne devine pas
    assert server.seen()["new"] == ""


def test_nothing_to_say(server):
    server.seen()
    server.own = ["10.0.0.2/24", "172.17.0.1/16"]         # une carte de plus
    assert server.seen() is None and len(server.known()) == 2
    server.own = ["10.0.0.2/24"]                          # puis de moins : la configuration ne la cite pas
    assert server.seen() is None and server.known() == ["10.0.0.2/24"]


def test_after_a_restore(server):
    (server.state / A.KNOWN).write_text('{"known": ["10.0.0.2/24"]}')
    (server.state / A.WAITING).write_text('{"addresses": ["10.0.0.2"]}')
    server.own = ["10.0.0.250/24"]
    server.start()
    assert server.seen() == {"waiting": "10.0.0.2"}
    assert server.post("address-moved/adapt", {"old": "10.0.0.2", "new": "10.0.0.250"}).status_code == 400
    server.own = ["10.0.0.2/24"]
    assert server.seen() is None
