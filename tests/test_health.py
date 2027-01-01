"""Ce que les notifications surveillent en plus des services : le serveur, le DHCP, le DNS, les machines et les ports choisis."""
import json
import socket
import time
from types import SimpleNamespace

import pytest

from homenetwork import health as H
from homenetwork import watch as W
from homenetwork.conf import Config, ConfError
from homenetwork.web import create_app


def conf(tmp_path, text):
    (tmp_path / "c").write_text(text)
    return Config(str(tmp_path / "c"), None, str(tmp_path / "hosts"))


def test_thresholds_do_not_flicker(tmp_path, monkeypatch):
    use = lambda pc: SimpleNamespace(used=pc, free=100 - pc, total=100)  # noqa: E731
    for now, bad, good in ((89, False, True), (90, False, False), (88, True, False), (86, True, True)):
        monkeypatch.setattr(H.shutil, "disk_usage", lambda p, now=now: use(now))
        assert H.disk(["/"], bad)[0] is good, (now, bad)
    with pytest.raises(H.Unknown):
        H.disk(["/nulle/part"])
    (tmp_path / "m").write_text("MemTotal:  1000000 kB\nMemFree: 1 kB\nMemAvailable:  50000 kB\nHugePages_Total:       0\n")
    good, _, why = H.memory(False, str(tmp_path / "m"))
    assert not good and why == "95 % utilisés, 51 Mo libres"
    with pytest.raises(H.Unknown):
        H.memory(False, str(tmp_path / "absent"))
    assert H.memory()[2] and H.boot() == H.boot() != ""


def test_pool(tmp_path):
    c = conf(tmp_path, "dhcp-range=10.0.0.10,10.0.0.19,1h\ndhcp-range=10.0.1.10,10.0.1.200,1h\ndhcp-host=aa:bb:cc:00:00:01,10.0.0.19\ndhcp-host=aa:bb:cc:00:00:02,10.0.0.50\n")
    lease = lambda n, **x: {"ip": f"10.0.0.{n}", "expires": 2000, "v6": False, **x}  # noqa: E731
    rows = [lease(n) for n in range(10, 17)] + [lease(17, expires=500), lease(60)]
    assert H.pool(c, rows, 1000) == (True, 0, "8 adresses prises sur 10, de 10.0.0.10 à 10.0.0.19")             # le bail expiré ne compte pas, l'adresse réservée oui
    assert not H.pool(c, rows + [lease(18, expires=0)], 1000)[0]
    with pytest.raises(H.Unknown):
        H.pool(conf(tmp_path, "port=53\n"), rows, 1000)


def test_upstream(tmp_path):
    (tmp_path / "r").write_text("nameserver 127.0.0.1\nnameserver 192.168.1.1\n")
    c = conf(tmp_path, f"server=1.1.1.1\nserver=/lan/10.0.0.9\nserver=9.9.9.9#5353\nserver=10.0.0.2\nresolv-file={tmp_path}/r\n")
    assert H.upstream(c, {"10.0.0.2"}) == [("1.1.1.1", 53), ("9.9.9.9", 5353), ("192.168.1.1", 53)]
    assert H.upstream(conf(tmp_path, "no-resolv\nserver=1.1.1.1\n"), set()) == [("1.1.1.1", 53)]

    def ask(name, typ, server, port, timeout):
        if server == "a":
            raise TimeoutError
        return {"rcode": {"b": "SERVFAIL", "c": "NXDOMAIN"}[server]}
    assert H.internet_dns([("a", 53), ("c", 53)], ask)[0]                       # un nom inconnu reste une réponse
    assert H.internet_dns([("a", 53), ("b", 53)], ask) == (False, 0, "aucune réponse de a, b")
    with pytest.raises(H.Unknown):
        H.internet_dns([], ask)


def test_rivals_are_looked_for_once_an_hour(monkeypatch):
    asked, now = [], [100.0]
    monkeypatch.setattr(H.time, "monotonic", lambda: now[0])
    r = H.Rivals(lambda: asked.append(1) or [{"server": "10.0.0.1"}])
    assert r.look() == r.look() == (False, 0, "10.0.0.1 répond aussi") and len(asked) == 1
    now[0] += H.RIVALS + 1
    r.look()
    assert len(asked) == 2

    def fails():
        raise ConfError("x")
    with pytest.raises(H.Unknown):
        H.Rivals(fails).look()


# -- annonces ----------------------------------------------------------------------------

@pytest.fixture
def net(tmp_path, monkeypatch):
    monkeypatch.setattr(W, "AGAIN", 0)

    class Net:
        ok, facts, first = {"machine:a": True, "port:a:22": True}, {"new": [], "certs": []}, set()

        def subjects(self):
            def test(k):
                if self.ok[k] is None:
                    raise H.Unknown
                return self.ok[k], 1, "mesure"
            return [{"id": k, "kind": k.split(":")[0], "name": k, "quiet": False, "first": k in self.first, "test": lambda k=k: test(k),
                     **({"under": "machine:a"} if k.startswith("port") else {})} for k in self.ok]

        def go(self):
            self.w.queue = []
            self.w.step()
            return {q["to"]: [e["id"] + ("+" if e["ok"] else "-") for e in q["message"]["events"]] for q in self.w.queue}
    n = Net()
    n.make = lambda: W.Watch(str(tmp_path), n.subjects, lambda: n.facts, lambda name: "", "serveur")
    n.w = n.make()
    n.w.ways = {"webhook": {"url": "http://x"}, "ntfy": {"url": "http://y"}, "mail": {"host": "z"}}
    n.w.on = ["ntfy", "mail"]
    monkeypatch.setattr(W.Watch, "flush", lambda self: None)
    n.go()
    return n


def test_each_channel_gets_what_it_asked_for(net, tmp_path):
    net.w.route("port", "mail", False)
    net.ok.update({"port:a:22": False, "disque": False})
    net.first.add("disque")                         # déjà plein au premier passage : on le dit quand même
    assert net.go() == {"ntfy": ["port:a:22-", "disque-"], "mail": ["disque-"]}
    saved = json.loads((tmp_path / "alerts.json").read_text())
    assert saved["off"]["mail"] == ["port"] and "port" in saved["kinds"]
    net.w.route("port", "ntfy", False)
    net.w.route("port", "webhook", False)
    assert "port" not in net.w.kinds                # plus personne : la version stable lira la même chose
    net.w.route("port", "mail", True)
    assert net.w.off["mail"] == []
    for bad in (("x", "mail"), ("port", "x")):
        with pytest.raises(ConfError):
            net.w.route(*bad, True)


def test_cutting_a_channel(net):
    net.w.queue = [{"to": "ntfy", "message": {}, "at": 0, "next": 9e9, "tries": 0}]
    net.w.save({"ntfy": {"on": False}})
    assert net.w.on == ["mail"] and not net.w.queue and net.w.ways["ntfy"]
    net.ok["machine:a"] = False
    assert net.go() == {"mail": ["machine:a-"]}
    net.w.save({"ntfy": {"on": True}})              # rétabli sans redonner ses réglages, et sans redire ce qui est passé
    assert net.w.on == ["ntfy", "mail"] and net.go() == {}


def test_a_silent_machine_speaks_for_its_ports(net, monkeypatch):
    net.ok.update({"machine:a": False, "port:a:22": False})
    assert net.go()["ntfy"] == ["machine:a-"]
    net.ok["machine:a"] = True
    assert net.go()["ntfy"] == ["machine:a+"]       # elle démarre : ses services ont trois minutes
    assert net.go() == {}
    real = time.time
    monkeypatch.setattr(W.time, "time", lambda: real() + W.CALM + 5)
    assert net.go()["ntfy"] == ["port:a:22-"]
    net.ok["port:a:22"] = True
    assert net.go()["ntfy"] == ["port:a:22+"]


def test_what_cannot_be_measured_is_not_announced(net):
    net.ok["memoire"] = None
    net.first.add("memoire")
    assert net.go() == {} and "memoire" not in net.w.state


def test_restart_and_conflict(net):
    net.facts["boot"] = "a"
    assert net.go() == {}                           # première fois : rien à comparer
    net.w = net.make()
    net.w.ways, net.w.on = {"webhook": {}, "ntfy": {"url": "http://y"}, "mail": {}}, ["ntfy"]
    assert net.w.boot == "a"
    net.facts["boot"] = "b"
    assert net.go() == {"ntfy": ["redemarrage+"]} and net.go() == {}
    net.facts["clashes"] = [{"ip": "10.0.0.5", "macs": ["b", "a"]}]
    assert net.go() == {"ntfy": ["conflit:10.0.0.5:a,b-"]}
    net.facts["clashes"] = []
    net.go()
    net.facts["clashes"] = [{"ip": "10.0.0.5", "macs": ["a", "b"]}]
    assert net.go() == {}                           # il va et vient : une fois par semaine suffit


def test_choices_of_the_first_beta(tmp_path):
    (tmp_path / "alerts.json").write_text('{"url": "http://x", "kinds": ["service"], "all": ["service", "proxy", "version"], "on": {"webhook": true}}')
    w = W.Watch(str(tmp_path), list, dict, lambda n: "", "s")
    assert w.off["webhook"] == ["version", "proxy"] and w.off["mail"] == w.off["webhook"] and "disque" in w.kinds


# -- dans l'application ------------------------------------------------------------------

def test_bells(tmp_path, monkeypatch):
    monkeypatch.setattr(W, "AGAIN", 0)
    (tmp_path / "c").write_text("host-record=nas.maison.lan,127.0.0.1\ndomain=maison.lan\n")
    app = create_app({"dnsmasq_conf": str(tmp_path / "c"), "conf_dir": "", "hosts": str(tmp_path / "hosts"), "state_dir": str(tmp_path / "state")})
    app.users.create("admin", "motdepasse-essai", "admin")
    app.users.create("invite", "motdepasse-essai", "lecture")
    c, head = app.test_client(), {"X-Requested-With": "homenetwork"}
    post = lambda path, x, c=c: c.post("/api/" + path, json=x, headers=head)  # noqa: E731
    post("login", {"user": "admin", "password": "motdepasse-essai"})
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        s.listen()
        port = s.getsockname()[1]
        assert post("alerts/bell", {"ip": "127.0.0.1", "port": port, "on": True}).status_code == 400            # pas surveillé
        post("ports/host", {"ip": "127.0.0.1", "ports": [port]})
        assert post("alerts/bell", {"ip": "127.0.0.1", "port": port, "on": True}).json["bell"] == {"machine": False, "ports": [port]}
        post("alerts/bell", {"ip": "127.0.0.1", "on": True})
        mine = {x["kind"]: x for x in app.watch.subjects()}
        assert mine["port"]["test"]()[0] and mine["port"]["name"] == f"Le port {port} de nas (127.0.0.1)" and mine["machine"]["name"] == "nas (127.0.0.1)"
    good, _, why = mine["port"]["test"]()
    assert not good and why == "la machine refuse la connexion"
    assert "dhcp" not in mine                       # ce serveur ne distribue rien : on ne cherche pas de rival
    page = c.get("/api/alerts/page").json
    assert page["machines"][0]["name"] == "nas (127.0.0.1)" and page["machines"][0]["on"] and page["machines"][0]["ports"][0]["on"]
    assert c.get("/api/address/127.0.0.1").json["bell"] == {"machine": True, "ports": [port]}
    post("ports/host", {"ip": "127.0.0.1", "ports": []})
    assert app.watch.bells == {"127.0.0.1": {"machine": True, "ports": []}}
    say = next(x for x in app.watch.subjects() if x["id"] == "disque")["say"]
    assert say(False, "97 % utilisés")[1].endswith("est presque plein : 97 % utilisés.") and say(True, "x")[0] == "Le disque a de nouveau de la place"
    for bad in ({"ip": "x"}, {"ip": "127.0.0.1", "port": 99999}, {"service": "absent"}):
        assert post("alerts/bell", {**bad, "on": True}).status_code == 400
    other = app.test_client()
    post("login", {"user": "invite", "password": "motdepasse-essai"}, other)
    assert other.get("/api/alerts/page").status_code == 403 and post("alerts/bell", {"ip": "127.0.0.1", "on": False}, other).status_code == 403
    assert other.get("/api/address/127.0.0.1").json["bell"] is None
