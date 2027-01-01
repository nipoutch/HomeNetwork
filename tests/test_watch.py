"""Surveillance des services et alertes, face à de vrais petits serveurs HTTP."""
import http.server
import json
import os
import socket
import sys
import threading
import time

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from homenetwork import watch as W  # noqa: E402
from homenetwork.conf import ConfError  # noqa: E402
from homenetwork.store import DEFAULTS, Store  # noqa: E402


@pytest.fixture
def site():
    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(self.server.code)
            self.end_headers()

        def do_POST(self):
            self.server.got.append((self.headers["Host"], self.path, json.loads(self.rfile.read(int(self.headers["Content-Length"])))))
            self.send_response(self.server.code)
            self.end_headers()
            self.wfile.write(self.server.text)

        def log_message(self, *a):
            pass
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    srv.code, srv.text, srv.got, srv.url = 200, b"{}", [], f"http://127.0.0.1:{srv.server_port}"
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield srv
    srv.shutdown()


@pytest.fixture
def net(tmp_path, monkeypatch):
    """Une surveillance dont on choisit les résultats : net.up[nom] = True ou « raison de la panne »."""
    monkeypatch.setattr(W, "AGAIN", 0)

    class Net:
        up, new, certs, quiet = {"photo": True, "wol": True}, [], [], set()

        def subjects(self):
            return [{"id": "tile:" + n, "kind": "service", "name": n, "url": f"https://{n}", "quiet": n in self.quiet,
                     "test": lambda n=n: (self.up[n] is True, 5, "" if self.up[n] is True else self.up[n])} for n in self.up]

        def again(self):
            self.watch = W.Watch(str(tmp_path), self.subjects, lambda: {"new": self.new, "certs": self.certs}, lambda name: "", "DHCP")
            return self.watch
    n = Net()
    n.again()
    return n


def hook(url):
    return {"webhook": {"on": True, "url": url}}


def test_look(site):
    for code, good in ((200, True), (302, True), (401, True), (404, True), (500, False), (502, False)):
        site.code = code
        assert W.look(site.url)[0] is good, code
    assert "erreur 502" in W.look(site.url)[2]
    with socket.socket() as s:                       # port pris mais personne derrière, puis port fermé
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
        assert W.look(f"http://127.0.0.1:{port}") == (False, 0, f"rien n'écoute sur le port {port}")
    # L'adresse donnée évite le DNS : ce nom n'existe pas.
    assert W.look(site.url.replace("127.0.0.1", "photo.invalid"), "127.0.0.1")[2] == "le service répond par une erreur 502"
    assert not W.look(site.url.replace("127.0.0.1", "photo.invalid"))[0]


def test_silent_service(monkeypatch):
    monkeypatch.setattr(W, "WAIT", 0.3)
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        s.listen()
        monkeypatch.setattr(W, "request", lambda url, ip, f=W.request: f(url, ip, timeout=0.3))
        good, _, why = W.look(f"http://127.0.0.1:{s.getsockname()[1]}")
    assert not good and "aucune réponse" in why


def test_only_changes_are_announced(net, site):
    net.up["wol"] = "rien n'écoute sur le port 8090"            # déjà en panne avant la première visite
    net.watch.save(hook(site.url + "/webhook/x"), W.KINDS)
    net.watch.step()
    net.watch.step()
    assert site.got == [] and net.watch.state["tile:wol"]["ok"] is False
    net.up["photo"] = "la machine ne répond pas"
    net.watch.step()
    host, path, m = site.got.pop()
    assert path == "/webhook/x" and m["level"] == "alerte" and m["title"] == "photo ne répond plus" and m["message"] == "photo ne répond plus : la machine ne répond pas."
    net.watch.step()
    net.again().step()                                          # un redémarrage de HomeNetwork ne répète pas l'annonce
    net.watch.step()
    assert site.got == []
    net.up.update(photo=True, wol=True)
    net.watch.step()
    m = site.got.pop()[2]
    assert m["level"] == "info" and m["title"] == "2 événements sur le réseau" and "photo répond de nouveau, après 1 min de panne." in m["message"]


def test_one_failure_is_not_an_outage(net, site):
    net.watch.save(hook(site.url), W.KINDS)
    net.watch.step()
    answers = iter([(False, 0, "x"), (True, 3, "")])
    subjects = net.subjects
    net.watch.subjects = lambda: [{**s, "test": (lambda: next(answers)) if s["name"] == "photo" else s["test"]} for s in subjects()]
    net.watch.step()
    assert site.got == [] and net.watch.state["tile:photo"]["ok"] is True


def test_quiet_and_chosen_kinds(net, site):
    net.quiet = {"wol"}
    net.watch.save(hook(site.url), ["service"])
    net.watch.step()
    net.up["wol"], net.new = "x", [{"mac": "aa:bb:cc:00:00:01", "ip": "10.0.0.9", "name": ""}]
    net.watch.step()
    assert site.got == []
    net.watch.save(hook(site.url), W.KINDS)
    net.new = [*net.new, {"mac": "aa:bb:cc:00:00:02", "ip": "10.0.0.10", "name": "tel"}]
    net.certs = [{"id": "1:1", "name": "*.maison.lan", "expires": "x", "at": time.time() + 3.5 * 86400}, {"id": "1:2", "name": "loin", "expires": "x", "at": time.time() + 60 * 86400}]
    net.watch.step()
    net.watch.step()
    (_, _, m), = site.got
    assert [e["type"] for e in m["events"]] == ["appareil", "certificat"] and "tel, 10.0.0.10" in m["message"] and "expire dans 3 jours" in m["message"]


def test_messages_wait_for_the_webhook(net, site):
    net.watch.save(hook(site.url), W.KINDS)
    net.watch.step()
    site.code, net.up["photo"] = 404, "x"
    site.text = b'{"message":"The requested webhook \\"POST x\\" is not registered."}'
    net.watch.step()
    assert "activez le workflow" in net.watch.errors["webhook"] and net.watch.settings()["channels"]["webhook"]["waiting"] == 1
    site.got.clear()
    again = net.again()                                         # gardé sur le disque
    site.code = 200
    again.flush()
    assert site.got == []                                       # pas avant le délai
    again.queue[0]["next"] = 0
    again.flush()
    assert len(site.got) == 1 and again.settings()["channels"]["webhook"]["waiting"] == 0 and not again.errors


def test_address_and_trial(net, site):
    for bad in ("ftp://x", "http://", "n8n", "http://a b", "http://n8n:5678/webhook-test/abc"):
        with pytest.raises(ConfError):
            net.watch.save(hook(bad), [])
    net.watch.test("webhook", {"url": site.url})
    assert site.got[0][2]["title"] == "Essai de HomeNetwork"
    with pytest.raises(ConfError, match="injoignable"):
        net.watch.test("webhook", {"url": "http://127.0.0.1:9/x"})


# -- journal et fichiers modifiés (store.py) ---------------------------------------------------

def test_journal_without_queries(tmp_path):
    log = tmp_path / "log"
    (tmp_path / "c").write_text(f"log-queries\nlog-facility={log}\n")
    store = Store({**DEFAULTS, "dnsmasq_conf": str(tmp_path / "c"), "conf_dir": "", "hosts": str(tmp_path / "h"), "state_dir": str(tmp_path / "s")})
    noise = [f"Dec 22 20:00:01 dnsmasq[1]: {x}" for x in (
        "query[A] secret.example from 10.0.0.5", "query[type=65] secret.example from 10.0.0.5", "forwarded secret.example to 1.1.1.1", "reply secret.example is 1.2.3.4",
        "cached secret.example is 1.2.3.4", "cached-stale secret.example is 1.2.3.4", "config secret.example is NXDOMAIN", "DHCP secret.example is 10.0.0.9", "/etc/hosts secret.example is 10.0.0.9",
        "12 10.0.0.5/5555 query[AAAA] secret.example from 10.0.0.5")]
    log.write_text("\n".join(["dnsmasq[1]: started", *noise * 100, "dnsmasq-dhcp[1]: DHCPACK(eth0) 10.0.0.5 aa:bb pc"]) + "\n")
    assert store.journal(500, queries=False).split("\n") == ["dnsmasq[1]: started", "dnsmasq-dhcp[1]: DHCPACK(eth0) 10.0.0.5 aa:bb pc"]
    assert "secret" in store.journal(500)
    with open(log, "a") as f:
        f.write("\n".join(noise) + "\ndnsmasq[1]: exiting on receipt of SIGTERM\ndnsmasq[1]: query[A] sec")       # dernière ligne en cours d'écriture
    assert store.journal(1, queries=False) == "dnsmasq[1]: exiting on receipt of SIGTERM"
    log.write_text("dnsmasq[2]: started again\n")               # rotation
    assert store.journal(500, queries=False) == "dnsmasq[2]: started again"


def test_long_journal_starts_on_a_whole_line(tmp_path):
    from homenetwork.store import UsefulLog
    log, useful = tmp_path / "log", UsefulLog()
    useful.BACK = 100
    log.write_text("dnsmasq[1]: query[A] un-nom-tres-secret.example from 10.0.0.5\n" * 20)
    assert useful.read(str(log), 10) == ""


def test_hosts_file_changed_by_hand(tmp_path):
    folder = tmp_path / "dyn"
    folder.mkdir()
    for name in ("h", "extra", "dyn/x"):
        (tmp_path / name).write_text("10.0.0.5 nas\n")
    (tmp_path / "c").write_text(f"addn-hosts={tmp_path}/extra\nhostsdir={folder}\n")
    ctl = tmp_path / "ctl"
    ctl.write_text('#!/bin/sh\necho ActiveState=active\necho ActiveEnterTimestampMonotonic=' + str(int((time.monotonic() - 10) * 1e6)) + "\n")
    ctl.chmod(0o755)
    store = Store({**DEFAULTS, "dnsmasq_conf": str(tmp_path / "c"), "conf_dir": "", "hosts": str(tmp_path / "h"), "state_dir": str(tmp_path / "s"), "systemctl": str(ctl)})
    for name in ("c", "h", "extra", "dyn/x"):
        os.utime(tmp_path / name, (time.time() - 1000,) * 2)
    assert store.status()["stale"] == []
    os.utime(tmp_path / "extra")
    os.utime(tmp_path / "dyn/x")                                 # dnsmasq le relit tout seul
    assert store.status()["stale"] == [str(tmp_path / "extra")]
