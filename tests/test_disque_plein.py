"""Un disque plein. C'est là qu'on a le plus besoin de l'interface et des alertes : elles doivent tenir sans rien pouvoir écrire."""
import os
import tempfile
import time

import pytest

from homenetwork import watch as W
from homenetwork.web import create_app


@pytest.fixture
def house(tmp_path, monkeypatch):
    monkeypatch.setattr(W, "AGAIN", 0)
    (tmp_path / "c").write_text("domain=maison.lan\nhost-record=nas.maison.lan,10.0.0.5\n")
    (tmp_path / "hosts").write_text("")
    app = create_app({"dnsmasq_conf": str(tmp_path / "c"), "conf_dir": "", "hosts": str(tmp_path / "hosts"), "state_dir": str(tmp_path / "state"), "systemctl": "true", "journalctl": "true"})
    app.users.create("admin", "motdepasse-essai", "admin")
    app.ports.set_host("10.0.0.5", [22])
    monkeypatch.setattr("homenetwork.web.ping_all", lambda ips: dict.fromkeys(ips, 1.0))
    monkeypatch.setattr("homenetwork.web.neighbours", lambda ips: ({}, set()))
    monkeypatch.setattr("homenetwork.ports.probe", lambda ip, port: ("open", 1.0))
    app.watch.step()
    real = tempfile.mkstemp

    def mkstemp(*a, **k):
        if str(k.get("dir", "")).startswith(str(tmp_path / "state")):
            raise OSError(28, "No space left on device")
        return real(*a, **k)
    monkeypatch.setattr(tempfile, "mkstemp", mkstemp)
    return app


def test_signing_in_and_reading(house):
    client, head = house.test_client(), {"X-Requested-With": "homenetwork"}
    enter = lambda: client.post("/api/login", json={"user": "admin", "password": "motdepasse-essai"}, headers=head).status_code  # noqa: E731
    assert enter() == 200
    for x in house.sessions.open.values():
        x["seen"] -= 1000                                  # « vue pour la dernière fois » est à réécrire
    for page in ("state", "presence", "alerts/page", "dns", "settings", "history", "dashboard", "update", "ssh", "proxies", "dnsmasq"):
        assert client.get("/api/" + page).status_code == 200, page
    res = client.post("/api/dns", json={"type": "A", "fields": {"name": "b", "ip": "10.0.0.9"}}, headers=head)
    assert res.status_code == 507 and res.json["error"].startswith("Le disque de ce serveur est plein : rien n'a été enregistré.") and not house.store.pending
    assert client.post("/api/logout", headers=head).status_code == 200 and client.get("/api/state").status_code == 401 and enter() == 200


def test_alerts_still_leave(house, monkeypatch):
    w, sent = house.watch, []
    w.ways, w.on = {**w.ways, "ntfy": {"url": "http://y", "topic": "x"}}, ["ntfy"]
    w.off = {**w.off, "ntfy": [k for k in W.KINDS if k != "port"]}
    w.bells = {"10.0.0.5": {"machine": False, "ports": [22]}}
    monkeypatch.setattr(w, "post", lambda channel, settings, message: sent.append(message["title"]))
    monkeypatch.setattr("homenetwork.ports.probe", lambda ip, port: ("closed", None))
    house.ports.results["10.0.0.5", 22]["at"] = time.time() - 60
    w.step()
    assert sent == ["Le port 22 (SSH) de nas (10.0.0.5) ne répond plus"] and w.broken == "L'état des alertes n'a pas pu être enregistré : le disque est plein"
    w.step()
    assert len(sent) == 1                                  # pas une seconde fois, même sans rien avoir pu noter
    assert not [n for n in os.listdir(os.path.dirname(w.memory)) if n.startswith(".homenetwork-")]
