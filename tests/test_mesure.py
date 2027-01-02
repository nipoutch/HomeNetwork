"""Une seule mesure : la notification, le bandeau, le plan et la fiche disent la même chose, au même moment.

Le réseau est simulé : chaque machine répond, ou non, au ping, à l'ARP et sur ses ports. La surveillance, elle, est la vraie."""
import threading
import time

import pytest

from homenetwork import watch as W
from homenetwork.web import create_app

NAS, PC, VM, LOIN = "10.0.0.5", "10.0.0.20", "10.0.0.30", "192.168.9.9"


@pytest.fixture
def lan(tmp_path, monkeypatch):
    monkeypatch.setattr(W, "AGAIN", 0)                     # la confirmation n'attend pas quinze secondes
    (tmp_path / "c").write_text("domain=maison.lan\ndhcp-range=10.0.0.100,10.0.0.200,1h\nhost-record=nas.maison.lan,10.0.0.5\ndhcp-host=aa:bb:cc:00:00:20,10.0.0.20,pc\n")

    class Lan:
        app = create_app({"dnsmasq_conf": str(tmp_path / "c"), "conf_dir": "", "hosts": str(tmp_path / "hosts"), "state_dir": str(tmp_path / "state")})
        ping, arp, doors, sent, asked = set(), set(), {}, [], []

        def probe(self, ip, port):
            self.asked.append((ip, port))
            state = self.doors.get((ip, port), "silent")
            return state, 1.0 if state == "open" else None

        def passes(self, seconds=60):
            """La surveillance passe, « seconds » après le passage précédent."""
            for table in (self.app.ports.results, self.app.presence.hosts, self.app.presence.apart):
                for x in table.values():
                    x["at"] -= seconds
            self.sent.clear()
            self.app.watch.step()
            return self.sent

        def seen(self):
            """Ce que toute page ouverte reçoit."""
            x = self.client.get("/api/presence").json
            return {"plan": x["faults"], "bandeau": [(a["kind"], a["ip"], a["port"]) for a in x["alerts"] or ()], "etats": {ip: h["state"] for ip, h in x["hosts"].items()},
                    "ports": {(ip, p["port"]): p["state"] for ip, rows in x["ports"].items() for p in rows}}
    home = Lan()
    app, w = home.app, home.app.watch
    app.users.create("admin", "motdepasse-essai", "admin")
    home.client = app.test_client()
    home.post = lambda path, **x: home.client.post("/api/" + path, json=x, headers={"X-Requested-With": "homenetwork"})
    home.post("login", user="admin", password="motdepasse-essai")
    monkeypatch.setattr("homenetwork.ports.probe", home.probe)
    monkeypatch.setattr("homenetwork.web.ping_all", lambda ips: {ip: 1.0 for ip in ips if ip in home.ping})
    monkeypatch.setattr("homenetwork.web.neighbours", lambda ips: ({ip: ["aa:bb:cc:00:00:01"] for ip in ips if ip in home.arp}, set()))
    app.presence.set_interval(0)                           # « à la demande » : aucun passage du plan pendant ces essais
    w.ways, w.on = {"webhook": {}, "ntfy": {"url": "http://y", "topic": "x"}, "mail": {}}, ["ntfy"]
    w.off = {**w.off, "ntfy": [k for k in W.KINDS if k not in ("machine", "port")]}
    monkeypatch.setattr(w, "post", lambda channel, settings, message: home.sent.extend(e["title"] for e in message["events"]))
    return home


def test_notification_banner_and_plan_agree(lan):
    """Le défaut signalé : l'alerte partait, et l'écran disait encore « ouvert »."""
    lan.ping, lan.doors = {NAS}, {(NAS, 22): "open", (NAS, 443): "open"}
    lan.post("ports/host", ip=NAS, ports=[22, 443])
    lan.post("alerts/bell", ip=NAS, port=443, on=True)
    assert lan.passes() == [] and lan.seen() == {"plan": {}, "bandeau": [], "etats": {NAS: "up"}, "ports": {(NAS, 22): "open", (NAS, 443): "open"}}
    lan.doors[NAS, 443] = "closed"
    assert lan.passes() == ["Le port 443 (HTTPS) de nas (10.0.0.5) ne répond plus"]
    assert lan.seen() == {"plan": {NAS: "port"}, "bandeau": [("port", NAS, 443)], "etats": {NAS: "up"}, "ports": {(NAS, 22): "open", (NAS, 443): "closed"}}
    assert lan.passes() == []                              # dit une fois ; le bandeau, lui, reste
    assert lan.seen()["bandeau"] == [("port", NAS, 443)]
    lan.doors[NAS, 443] = "open"
    assert lan.passes() == ["Le port 443 (HTTPS) de nas (10.0.0.5) répond de nouveau"]
    assert lan.seen()["bandeau"] == [] and lan.seen()["plan"] == {}


def test_a_machine_speaks_for_its_ports(lan):
    lan.ping, lan.doors = {NAS}, {(NAS, 22): "open", (NAS, 443): "open"}
    lan.post("ports/host", ip=NAS, ports=[22, 443])
    lan.post("alerts/bell", ip=NAS, port=443, on=True)     # une cloche sur un port, aucune sur la machine
    lan.passes()
    lan.ping, lan.doors = set(), {}
    assert lan.passes() == ["nas (10.0.0.5) est hors ligne"]                       # une alerte, et non une par port
    seen = lan.seen()
    assert seen["plan"] == {NAS: "machine"} and seen["bandeau"] == [("machine", NAS, 0)] and seen["etats"] == {NAS: "lost"}
    lan.ping = {NAS}                                       # elle redémarre : ses services ne sont pas encore là
    assert lan.passes() == ["nas (10.0.0.5) est de nouveau en ligne"]
    seen = lan.seen()
    assert seen["plan"] == {NAS: "port"} and seen["bandeau"] == [] and seen["etats"] == {NAS: "up"}
    lan.app.watch.state["machine:" + NAS]["since"] -= W.CALM                       # trois minutes plus tard, toujours pas
    assert lan.passes() == ["Le port 443 (HTTPS) de nas (10.0.0.5) ne répond plus"]
    assert lan.seen()["bandeau"] == [("port", NAS, 22), ("port", NAS, 443)]        # le 22 n'a pas de cloche : au bandeau, mais pas d'alerte


def test_deaf_machine_with_an_open_port_is_online(lan):
    """Un pare-feu Windows tait le ping, un autre réseau ne laisse pas passer l'ARP : un port qui répond suffit."""
    lan.doors = {(LOIN, 3389): "open"}
    lan.post("ports/host", ip=LOIN, ports=[3389])
    lan.post("alerts/bell", ip=LOIN, on=True)
    assert lan.passes() == [] and lan.seen()["etats"] == {LOIN: "up"} and lan.app.presence.hosts == {}       # hors du plan, mais suivie
    lan.doors[LOIN, 3389] = "closed"                       # refuser, c'est encore répondre
    assert lan.passes() == [] and lan.seen()["etats"] == {LOIN: "up"}
    lan.doors.clear()
    assert lan.passes() == [LOIN + " est hors ligne"] and lan.seen()["etats"] == {LOIN: "lost"}
    lan.post("alerts/bell", ip=LOIN, on=False)
    lan.post("ports/host", ip=LOIN, ports=[])
    lan.passes()
    assert lan.seen()["etats"] == {} and lan.app.presence.apart == {}              # plus suivie : on ne retient rien d'elle


def test_arp_answers_for_a_firewall(lan):
    lan.arp = {PC}
    lan.post("alerts/bell", ip=PC, on=True)
    assert lan.passes() == [] and lan.seen()["etats"] == {PC: "up"} and lan.app.presence.hosts[PC]["macs"] == ["aa:bb:cc:00:00:01"]
    lan.arp, lan.ping = set(), {PC}                        # au ping seulement : on garde la carte réseau déjà vue
    lan.passes()
    assert lan.app.presence.hosts[PC]["macs"] == ["aa:bb:cc:00:00:01"]


def test_never_seen_is_not_offline(lan):
    """Une adresse jamais vue dont on surveille un port : « pas de réponse » du port, et non une machine hors ligne."""
    lan.post("ports/host", ip=VM, ports=[22])
    lan.passes()
    assert lan.seen()["etats"] == {} and lan.seen()["bandeau"] == [("port", VM, 22)]
    lan.post("alerts/bell", ip=VM, on=True)                # mais si on demande à être prévenu d'elle, son silence compte
    lan.passes()
    assert lan.seen()["etats"] == {VM: "lost"} and lan.seen()["bandeau"] == [("machine", VM, 0)]


def test_short_outage_and_recent_measure(lan):
    lan.ping, lan.doors = {NAS}, {(NAS, 22): "open"}
    lan.post("ports/host", ip=NAS, ports=[22])
    lan.post("alerts/bell", ip=NAS, port=22, on=True)
    lan.passes()
    lan.asked.clear()
    lan.passes(0)                                          # un test vient d'avoir lieu : sa réponse sert, sans reposer la question
    assert lan.asked == []
    lan.passes(30)
    assert lan.asked == [(NAS, 22)]
    answers = iter(["silent", "open"])                     # un seul échec, démenti à la vérification
    lan.app.ports.results[NAS, 22]["at"] = 0
    lan.probe, good = lambda ip, port: (next(answers), None), lan.probe
    with pytest.MonkeyPatch.context() as m:
        m.setattr("homenetwork.ports.probe", lambda ip, port: lan.probe(ip, port))
        assert lan.passes() == []
    lan.probe = good
    assert lan.seen()["bandeau"] == [] and lan.seen()["ports"] == {(NAS, 22): "open"}


def test_an_old_port_proves_nothing(lan):
    """Le port a été vu ouvert il y a dix secondes, puis la machine s'éteint : elle ne doit pas passer pour en ligne."""
    lan.ping, lan.doors = {NAS}, {(NAS, 22): "open"}
    lan.post("ports/host", ip=NAS, ports=[22])
    lan.passes()
    lan.ping, lan.doors = set(), {}
    lan.app.presence.hosts[NAS]["at"] -= 60                # la machine est à revoir, le port vient d'être testé
    lan.app.watch.survey(None)
    assert lan.seen()["etats"] == {NAS: "lost"} and lan.seen()["ports"] == {(NAS, 22): "silent"}


def test_a_test_by_hand_wakes_the_watch(lan):
    lan.ping, lan.doors = {NAS}, {(NAS, 22): "open"}
    lan.post("ports/host", ip=NAS, ports=[22])
    lan.passes()
    w = lan.app.watch
    w.wake.clear()
    lan.post("ports/test", ip=NAS)
    assert not w.wake.is_set()                             # rien de changé
    lan.doors[NAS, 22] = "closed"
    assert lan.post("ports/test", ip=NAS).json["faults"] == {NAS: "port"} and w.wake.is_set()
    lan.passes(0)
    assert lan.seen()["bandeau"] == [("port", NAS, 22)]
    w.wake.clear()
    lan.doors[NAS, 22] = "open"                            # rétabli : le bandeau s'efface au test, sans attendre la surveillance
    assert lan.post("ports/test", ip=NAS).json["alerts"] == [] and w.wake.is_set()
    w.wake.clear()
    lan.post("alerts/bell", ip=NAS, on=True)
    assert w.wake.is_set()                                 # une machine de plus : première mesure sans attendre la minute


def test_slow_test_does_not_erase_a_newer_one(lan):
    """Un silence met trois secondes à se constater. Si le port a été vu ouvert entre-temps, c'est lui qui a raison."""
    lan.doors = {(NAS, 22): "open"}
    lan.post("ports/host", ip=NAS, ports=[22])
    gate, started = threading.Event(), threading.Event()

    def slow(ip, port):
        started.set()
        gate.wait(5)
        return "silent", None
    with pytest.MonkeyPatch.context() as m:
        m.setattr("homenetwork.ports.probe", slow)
        late = threading.Thread(target=lan.app.ports.check, args=(NAS,))
        late.start()
        started.wait(5)
        m.setattr("homenetwork.ports.probe", lan.probe)
        lan.app.ports.check(NAS)
        gate.set()
        late.join(5)
    assert lan.app.ports.results[NAS, 22]["state"] == "open"


def test_delay_of_a_machine_and_its_ports(lan):
    lan.post("ports/host", ip=NAS, ports=[22, 443])
    lan.post("alerts/bell", ip=NAS, port=443, on=True)
    w = lan.app.watch
    wait = lambda: {s["id"]: w.wait_of(s) // 60 for s in w.subjects() if s["id"].startswith(("machine:", "port:"))}  # noqa: E731
    lan.post("alerts/wait", minutes=10)
    assert wait() == {"machine:" + NAS: 10, f"port:{NAS}:22": 10, f"port:{NAS}:443": 10}
    lan.post("alerts/wait", ip=NAS, port=443, minutes=2)   # ce port presse : sa machine hors ligne aussi, puisqu'elle parle pour lui
    assert wait() == {"machine:" + NAS: 2, f"port:{NAS}:22": 10, f"port:{NAS}:443": 2}
    lan.post("alerts/wait", ip=NAS, minutes=30)
    assert wait() == {"machine:" + NAS: 2, f"port:{NAS}:22": 30, f"port:{NAS}:443": 2}
    lan.post("alerts/wait", ip=NAS, port=443)
    assert wait() == {"machine:" + NAS: 30, f"port:{NAS}:22": 30, f"port:{NAS}:443": 30}
    lan.post("alerts/bell", ip=NAS, on=True)
    lan.post("alerts/wait", ip=NAS, port=443, minutes=60)  # avec sa propre cloche, son propre délai compte aussi
    assert wait()["machine:" + NAS] == 30


def test_delayed_alert_but_immediate_banner(lan):
    lan.ping, lan.doors = {NAS}, {(NAS, 22): "open"}
    lan.post("ports/host", ip=NAS, ports=[22])
    lan.post("alerts/bell", ip=NAS, port=22, on=True)
    lan.post("alerts/wait", minutes=5)
    lan.passes()
    lan.doors[NAS, 22] = "closed"
    assert lan.passes() == [] and lan.seen()["bandeau"] == [("port", NAS, 22)]     # l'écran le dit, l'alerte attend
    lan.app.watch.down[f"port:{NAS}:22"] -= 280
    assert lan.passes() == ["Le port 22 (SSH) de nas (10.0.0.5) ne répond plus"]


def test_what_fails_does_not_stop_the_rest(lan, monkeypatch):
    lan.ping = {NAS}
    lan.post("alerts/bell", ip=NAS, on=True)
    lan.passes()
    w = lan.app.watch
    subjects = w.subjects

    def broken():
        raise RuntimeError("cassé")
    monkeypatch.setattr(w, "subjects", lambda: [{"id": "x", "kind": "service", "name": "photo", "quiet": False, "test": broken}, *subjects()])
    lan.ping = set()
    assert lan.passes() == ["nas (10.0.0.5) est hors ligne"] and w.broken == "photo n'a pas pu être vérifié : cassé"
    monkeypatch.setattr(w, "subjects", subjects)
    monkeypatch.setattr("homenetwork.web.ping_all", lambda ips: broken())
    lan.passes()
    assert w.broken == "Les machines et les ports n'ont pas pu être vérifiés : cassé" and w.state["dnsmasq"]["ok"] is False
    monkeypatch.setattr("homenetwork.web.ping_all", lambda ips: {})
    lan.passes()
    assert w.broken == ""


def test_no_right_to_ping(lan, monkeypatch):
    """Sans droit de faire un ping ni de l'ARP, on ne déclare personne hors ligne."""
    def refused(ips):
        raise PermissionError("non")
    monkeypatch.setattr("homenetwork.web.ping_all", refused)
    lan.doors = {(NAS, 22): "open"}
    lan.post("ports/host", ip=NAS, ports=[22])
    lan.post("alerts/bell", ip=NAS, on=True)
    assert lan.passes() == [] and lan.seen()["etats"] == {} and lan.seen()["ports"] == {(NAS, 22): "open"}


def test_banner_follows_what_is_wanted(lan, monkeypatch):
    """dnsmasq arrêté, service en panne : au bandeau seulement si un canal actif les annonce."""
    w = lan.app.watch
    lan.passes()
    assert lan.seen()["bandeau"] == []                     # il n'y a pas de dnsmasq ici, mais personne n'a demandé à le savoir
    w.route("dnsmasq", "ntfy", True)
    lan.passes()
    assert lan.seen()["bandeau"] == [("dnsmasq", "", 0)]
    w.save({"ntfy": {"on": False}})
    lan.passes()
    assert lan.seen()["bandeau"] == []


def test_a_service_counts_only_where_a_port_is_monitored(lan, monkeypatch):
    """Des machines restent déclarées dans NPM et s'éteignent exprès : ni bandeau ni alerte tant qu'on ne surveille aucun de leurs ports."""
    app, w, failing = lan.app, lan.app.watch, set()
    monkeypatch.setattr("homenetwork.web.look", lambda url, ip="": (False, 0, "rien n'écoute") if any(x in url for x in failing) else (True, 1, ""))
    monkeypatch.setattr("homenetwork.web.touch", lambda ip: (True, 1, ""))
    w.off = {**w.off, "ntfy": [k for k in W.KINDS if k not in ("machine", "port", "service")]}
    app.dashboard.enable(True)
    app.proxies.items[0].hosts = [{"id": 1, "domains": ["photo.maison.lan"], "scheme": "http", "host": PC, "port": 8090, "certificate_id": 0, "ssl_forced": False, "websocket": False, "block_exploits": False,
                                   "enabled": True, "error": "", "access_list_id": 0, "paths": []}]
    for title, url in (("Box", "http://10.0.0.1"), ("Ailleurs", "https://exemple.org")):
        lan.post("dashboard/tile", id="", title=title, url=url)
    look = lambda: [x for x in lan.client.get("/api/presence").json["alerts"] if x["kind"] == "service"]  # noqa: E731
    assert lan.passes() == []
    failing |= {PC, "10.0.0.1", "exemple.org"}
    assert lan.passes() == ["Ailleurs ne répond plus"]                                     # un site d'Internet n'a pas de machine ici : il garde son alerte
    assert [x["name"] for x in look()] == ["Ailleurs"]
    assert {t["title"]: t["state"] for t in lan.client.get("/api/dashboard").json["tiles"]} == {"photo": "down", "Box": "down", "Ailleurs": "down"}      # les tuiles, elles, le disent
    assert {s["title"]: s["minded"] for s in lan.client.get("/api/alerts/page").json["services"]} == {"photo": False, "Box": False, "Ailleurs": True}
    failing.discard("exemple.org")
    lan.passes()
    app.presence.record([PC], {PC: 1.0}, 1.0)
    lan.post("ports/host", ip=PC, ports=[22])                                              # surveillée, et éteinte : une seule panne, la machine
    lan.passes()
    assert lan.seen()["bandeau"] == [("machine", PC, 0)]
    lan.ping, lan.doors = {PC}, {(PC, 22): "open", (PC, 8090): "closed"}                   # allumée, mais le service ne tourne pas
    lan.passes()
    assert [x["name"] for x in look()] == ["photo"] and len(lan.seen()["bandeau"]) == 1
    lan.post("ports/host", ip=PC, ports=[22, 8090])                                        # le port du service est surveillé : c'est lui qui le dit
    w.state["machine:" + PC]["since"] -= W.CALM                                            # elle est revenue depuis assez longtemps pour qu'on parle de ses ports
    lan.passes()
    assert lan.seen()["bandeau"] == [("port", PC, 8090)]
    lan.post("ports/host", ip=PC, ports=[22])
    lan.passes()
    assert len(look()) == 1
    lan.post("ports/host", ip=PC, ports=[])                                                # plus rien à surveiller : le bandeau part tout de suite
    assert lan.seen()["bandeau"] == []


def test_time_of_the_outage(lan):
    """« depuis » compte à partir du premier échec ; pour un port, pas avant le retour de sa machine."""
    lan.ping, lan.doors = {NAS}, {(NAS, 22): "open"}
    lan.post("ports/host", ip=NAS, ports=[22])
    lan.passes()
    lan.doors.clear()
    lan.passes()
    w, now = lan.app.watch, time.time()
    w.down[f"port:{NAS}:22"] = now - 3600
    w.state["machine:" + NAS] = {**w.state["machine:" + NAS], "since": now - 600, "back": True}
    lan.passes()
    fault, = lan.client.get("/api/presence").json["alerts"]
    assert 595 < fault["for"] < 620
