"""Configuration guidée : propositions, réglages écrits, avancement, et recherche d'un autre serveur DHCP."""
import os
import shutil
import signal
import subprocess
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from homenetwork import setup as G  # noqa: E402
from homenetwork.conf import Config  # noqa: E402
from homenetwork.web import create_app  # noqa: E402

CARD = {"name": "eth0", "address": "192.168.1.2/24", "gateway": "192.168.1.1"}


@pytest.fixture(autouse=True)
def machine(monkeypatch):
    monkeypatch.setattr(G, "main_card", lambda: dict(CARD))
    monkeypatch.setattr(G, "links", lambda: [{"name": "lo", "addresses": ["127.0.0.1/8"]}, {"name": "eth0", "addresses": [CARD["address"]]}, {"name": "eth1", "addresses": []}])


@pytest.fixture
def make(tmp_path):
    def build(text="", used=False):
        (tmp_path / "c").write_text(text)
        (tmp_path / "hosts").write_text("127.0.0.1 localhost\n")
        ctl = tmp_path / "systemctl"
        ctl.write_text("#!/bin/sh\necho ActiveState=active\n")
        ctl.chmod(0o755)
        app = create_app({"dnsmasq_conf": str(tmp_path / "c"), "conf_dir": "", "hosts": str(tmp_path / "hosts"), "state_dir": str(tmp_path / "state"), "systemctl": str(ctl)})
        for name, role in (("admin", "admin"), ("invite", "lecture")):
            if not any(u["name"] == name for u in app.users.list()):
                app.users.create(name, "motdepasse-essai", role)
        return app
    return build


def enter(app, name="admin"):
    c = app.test_client()
    c.environ_base["HTTP_X_REQUESTED_WITH"] = "homenetwork"
    r = c.post("/api/login", json={"user": name, "password": "motdepasse-essai"})
    assert r.status_code == 200, r.json
    return c


def lines(c):
    """Les lignes de dnsmasq ajoutées par ce qui attend."""
    return [row[1:] for f in c.get("/api/pending").json["files"] for row in f["diff"].splitlines() if row.startswith("+") and not row.startswith("+++")]


@pytest.mark.parametrize("address,gateway,start,end", [
    ("192.168.1.2/24", "192.168.1.1", "192.168.1.50", "192.168.1.199"),
    ("192.168.1.2/24", "192.168.1.254", "192.168.1.50", "192.168.1.199"),
    ("192.168.1.60/24", "192.168.1.1", "192.168.1.61", "192.168.1.199"),                     # le serveur est dans la plage : on la prend après lui
    ("192.168.1.190/24", "192.168.1.100", "192.168.1.101", "192.168.1.189"),
    ("10.4.0.2/16", "10.4.0.1", "10.4.0.50", "10.4.0.199"),
    ("192.168.1.2/26", "192.168.1.1", "192.168.1.12", "192.168.1.49"),
    ("192.168.1.2/30", "192.168.1.1", "", "")])
def test_proposed_range(address, gateway, start, end):
    got = G.propose(address, gateway)
    assert (got["start"], got["end"]) == (start, end)


@pytest.mark.parametrize("text,status", [("", "new"), ("port=53\n", "new"), ("domain=maison.lan\n", ""), ("dhcp-range=10.0.0.10,10.0.0.20,12h\n", ""), ("server=1.1.1.1\n", ""), ("host-record=nas.maison.lan,10.0.0.3\n", "")])
def test_offered_only_on_a_blank_server(make, text, status):
    assert enter(make(text)).get("/api/state").json["setup"] == status


def test_progress_survives_a_restart(make):
    c = enter(make())
    assert c.post("/api/setup", json={"mode": "simple"}).status_code == 200
    c.post("/api/setup", json={"step": "noms", "how": "passe"})
    app = make()
    c = enter(app)
    assert c.get("/api/state").json["setup"] == "open"
    assert c.get("/api/setup").json["progress"] == {"mode": "simple", "steps": {"noms": "passe"}, "done": False}
    c.post("/api/setup", json={"done": True})
    assert enter(make()).get("/api/state").json["setup"] == ""
    for bad in ({"mode": "x"}, {"step": "x", "how": "fait"}, {"step": "noms", "how": "x"}):
        assert c.post("/api/setup", json=bad).status_code == 400


def test_reader_sees_nothing(make):
    c = enter(make(), "invite")
    assert c.get("/api/state").json["setup"] == ""
    assert c.get("/api/setup").status_code == 403 and c.post("/api/setup", json={"done": True}).status_code == 403


def test_simple_path_writes_a_working_configuration(make, tmp_path):
    c = enter(make())
    assert c.post("/api/setup/noms", json={"domain": "maison.lan", "servers": ["1.1.1.1", "1.0.0.1"]}).status_code == 200
    assert c.post("/api/setup/dhcp", json={"on": True, "start": "192.168.1.50", "end": "192.168.1.199", "router": "192.168.1.1"}).status_code == 200
    got = lines(c)
    for line in ("domain=maison.lan", "local=/maison.lan/", "server=1.1.1.1", "server=1.0.0.1", "no-resolv", "domain-needed", "bogus-priv", "expand-hosts", "dhcp-authoritative",
                 "dhcp-range=192.168.1.50,192.168.1.199,255.255.255.0,12h", "dhcp-option=option:router,192.168.1.1", "dhcp-option=option:dns-server,192.168.1.2"):
        assert line in got, (line, got)
    assert (tmp_path / "c").read_text() == "" and "stop-dns-rebind" not in got              # rien en service, rien de caché
    facts = c.get("/api/setup").json
    assert facts["domain"] == "maison.lan" and facts["servers"] == ["1.1.1.1", "1.0.0.1"] and facts["dhcp"]["on"] and facts["dhcp"]["router"] == "192.168.1.1"
    assert c.get("/api/state").json["pending"]["labels"] == ["Noms et Internet : domaine maison.lan, DNS 1.1.1.1 et 1.0.0.1", "Adresses (DHCP) : de 192.168.1.50 à 192.168.1.199, passerelle 192.168.1.1"]
    c.post("/api/setup/noms", json={"domain": "maison.lan", "servers": ["1.1.1.1", "1.0.0.1"]})
    c.post("/api/setup/dhcp", json={"on": True, "start": "192.168.1.50", "end": "192.168.1.199", "router": "192.168.1.1"})
    assert lines(c) == got
    c.post("/api/setup/noms", json={"domain": "maison.lan", "servers": ["9.9.9.9"]})          # changer d'avis remplace le résumé, sans l'empiler
    assert c.get("/api/state").json["pending"]["labels"] == ["Adresses (DHCP) : de 192.168.1.50 à 192.168.1.199, passerelle 192.168.1.1", "Noms et Internet : domaine maison.lan, DNS 9.9.9.9"]


OLD = """domain=vieux.lan
local=/vieux.lan/
server=/boulot.example/10.9.0.1
server=8.8.8.8
dhcp-range=192.168.1.100,192.168.1.150,255.255.255.0,24h
dhcp-range=set:iot,10.20.0.10,10.20.0.90,255.255.255.0,2h
dhcp-option=option:router,192.168.1.1
dhcp-option=tag:iot,option:router,10.20.0.1
dhcp-option=option:ntp-server,192.168.1.9
"""


def apply(tmp_path, data):
    (tmp_path / "o").write_text(OLD)
    conf = Config(str(tmp_path / "o"), "", str(tmp_path / "none"))
    return conf, data(conf)


def test_existing_settings_are_kept(tmp_path):
    conf, out = apply(tmp_path, lambda c: G.names(c, {"domain": "maison.lan", "servers": ["9.9.9.9"]}))
    assert [(s["domain"], s["addr"]) for s in out["lists"]["server"]] == [("boulot.example", "10.9.0.1"), ("maison.lan", ""), ("", "9.9.9.9")]
    out = G.dhcp(conf, {"on": True, "start": "192.168.1.60", "end": "192.168.1.90", "router": "192.168.1.1", "lease": "24h"})
    ranges, options = out["lists"]["dhcp-range"], out["lists"]["dhcp-option"]
    assert [r["start"] for r in ranges] == ["192.168.1.60", "10.20.0.10"] and ranges[0]["lease"] == "24h"
    assert ("iot", "10.20.0.1") in [(o["tag"], o["value"]) for o in options] and "192.168.1.9" in [o["value"] for o in options] and len(options) == 4
    assert [r["start"] for r in G.dhcp(conf, {"on": False})["lists"]["dhcp-range"]] == ["10.20.0.10"]


@pytest.mark.parametrize("step,data,said", [
    ("noms", {"domain": "maison.local", "servers": ["1.1.1.1"]}, "Évitez"), ("noms", {"domain": "maison.lan", "servers": []}, "au moins un"),
    ("noms", {"domain": "maison.lan", "servers": ["192.168.1.2"]}, "lui-même"), ("noms", {"domain": "maison.lan", "servers": ["un"]}, "DNS"),
    ("dhcp", {"on": True, "start": "10.0.0.5", "end": "10.0.0.9", "router": "192.168.1.1"}, "dans le réseau"), ("dhcp", {"on": True, "start": "192.168.1.90", "end": "192.168.1.50", "router": "192.168.1.1"}, "après"),
    ("dhcp", {"on": True, "start": "192.168.1.1", "end": "192.168.1.50", "router": "192.168.1.254"}, "ce serveur"), ("dhcp", {"on": True, "start": "192.168.1.50", "end": "192.168.1.254", "router": "192.168.1.254"}, "la passerelle"),
    ("ecoute", {"interfaces": ["eth9"]}, "inconnue"), ("autre", {}, "inconnue")])
def test_refusals_say_what_to_do(make, step, data, said):
    c = enter(make())
    r = c.post(f"/api/setup/{step}", json=data)
    assert r.status_code == 400 and said in r.json["error"], r.json
    assert not c.get("/api/state").json["pending"]["labels"]


def test_listen(make):
    c = enter(make())
    c.post("/api/setup/ecoute", json={"interfaces": ["eth0"]})
    assert "interface=eth0" in lines(c)
    c.post("/api/setup/ecoute", json={"interfaces": []})
    assert "interface=eth0" not in lines(c)


def test_offer_ignores_what_is_not_an_answer():
    ask = G.discover(7, b"\x02\0\0\0\0\1")
    assert len(ask) >= 300 and G.offer(ask, 7) is None and G.offer(b"", 7) is None and G.offer(b"\x02" * 300, 7) is None
    answer = b"\x02" + ask[1:16] + bytes([192, 168, 1, 77]) + ask[20:240] + b"\x35\x01\x02\x36\x04\xc0\xa8\x01\xfe\xff"
    assert G.offer(answer, 7) == {"server": "192.168.1.254", "offered": "192.168.1.77"} and G.offer(answer, 8) is None
    assert G.offer(answer[:-3], 7) is None                                                    # paquet coupé


NEEDS = os.geteuid() == 0 and shutil.which("ip") and shutil.which("dnsmasq") and subprocess.run(["unshare", "-n", "true"], capture_output=True).returncode == 0
BOX = """
import json, subprocess, sys, time
sys.path.insert(0, sys.argv[1])
from homenetwork import setup as G
def sh(x): subprocess.run(x, shell=True, check=True)
sh("ip link set lo up; ip link add ici type veth peer name labas")
# La box est dans son propre réseau, au bout du câble.
box = subprocess.Popen(["unshare", "-n", "sleep", "60"]); time.sleep(.3)
sh(f"ip link set labas netns {box.pid}; ip addr add 10.7.0.2/24 dev ici; ip link set ici up; ip route add default via 10.7.0.1")
sh(f"nsenter -t {box.pid} -n sh -c 'ip addr add 10.7.0.1/24 dev labas; ip link set labas up'")
dhcp = subprocess.Popen(["nsenter", "-t", str(box.pid), "-n", "dnsmasq", "-k", "-C", "/dev/null", "--port=0", "--interface=labas", "--dhcp-range=10.7.0.50,10.7.0.90,1h", "--leasefile-ro", "--user=root", "--pid-file="], stderr=subprocess.DEVNULL)
time.sleep(1)
seen = G.rivals(5)
dhcp.kill(); dhcp.wait()
print(json.dumps([G.main_card(), seen, G.rivals(2)]))
box.kill()
"""


@pytest.mark.skipif(not NEEDS, reason="demande root et les espaces de noms réseau")
def test_finds_the_box_still_giving_addresses():
    import json
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    p = subprocess.Popen(["unshare", "-n", sys.executable, "-c", BOX, root], stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, start_new_session=True)
    try:
        out, err = p.communicate(timeout=40)
    finally:
        try:
            os.killpg(p.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
    assert p.returncode == 0, err
    card, seen, quiet = json.loads(out)
    assert card == {"name": "ici", "address": "10.7.0.2/24", "gateway": "10.7.0.1"}
    assert [x["server"] for x in seen] == ["10.7.0.1"] and seen[0]["offered"].startswith("10.7.0.") and quiet == []
