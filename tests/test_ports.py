"""Ports surveillés : vrais tests sur la boucle locale, listes, limites, droits."""
import os
import socket
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from homenetwork.conf import ConfError  # noqa: E402
from homenetwork.ports import PRESETS, Ports  # noqa: E402
from homenetwork.web import create_app  # noqa: E402

HEAD = {"X-Requested-With": "homenetwork"}


@pytest.fixture
def door():
    """Un port ouvert, et un port fermé."""
    with socket.create_server(("127.0.0.1", 0)) as a, socket.socket() as b:
        b.bind(("127.0.0.1", 0))
        yield a.getsockname()[1], b.getsockname()[1]


def test_open_and_closed(tmp_path, door):
    up, down = door
    ports = Ports(str(tmp_path))
    ports.set_host("127.0.0.1", [down, str(up), up])
    assert {x["state"] for x in ports.status()["127.0.0.1"]} == {""}
    ports.check("127.0.0.1", up)
    found = {x["port"]: x["state"] for x in ports.status()["127.0.0.1"]}
    assert found == {up: "open", down: ""}                     # un seul port testé
    ports.check()
    first = {x["port"]: x for x in ports.status()["127.0.0.1"]}
    assert first[down]["state"] == "closed" and first[up]["ms"] is not None
    ports.check()
    assert {x["port"]: x["since"] for x in ports.status()["127.0.0.1"]} == {p: x["since"] for p, x in first.items()}
    assert Ports(str(tmp_path)).hosts == {"127.0.0.1": sorted(door)}
    ports.set_host("127.0.0.1", [])
    assert ports.status() == {} and ports.results == {}


def test_silent_machine(tmp_path, monkeypatch):
    calls = []

    def nothing(*a):
        calls.append(a)
        raise socket.timeout
    monkeypatch.setattr("homenetwork.ports.socket.create_connection", nothing)
    ports = Ports(str(tmp_path))
    ports.set_host("10.0.0.9", [22])
    ports.check()
    assert ports.status()["10.0.0.9"][0]["state"] == "silent" and len(calls) == 2


def test_presets(tmp_path):
    ports = Ports(str(tmp_path))
    assert len(ports.presets) == len(PRESETS)
    mine = ports.save_preset("", " Domo  tique ", [8123, 1883])
    ports.save_preset(mine, "Maison", [8123])
    for p in ports.presets[:-1]:
        ports.delete_preset(p["id"])
    assert Ports(str(tmp_path)).presets == [{"id": mine, "name": "Maison", "ports": [8123]}]
    ports.delete_preset(mine)
    assert Ports(str(tmp_path)).presets == []                  # tout supprimer ne fait pas revenir celles du départ
    for bad in (("", "", [1]), ("", "x", []), ("", "x", [0]), ("", "x", ["a"]), ("", "x", list(range(1, 60))), ("liste-99", "x", [1])):
        with pytest.raises(ConfError):
            ports.save_preset(*bad)
    with pytest.raises(ConfError):
        ports.set_host("fd00::1", [22])


def test_rights_and_account_sheet(tmp_path, door):
    (tmp_path / "c").write_text("dhcp-range=10.0.0.10,10.0.0.20,255.255.255.0,1h\n")
    (tmp_path / "hosts").write_text("")
    app = create_app({"dnsmasq_conf": str(tmp_path / "c"), "conf_dir": "", "hosts": str(tmp_path / "hosts"), "state_dir": str(tmp_path / "state")})
    app.users.create("chef", "motdepasse-essai", "admin")
    app.users.create("invite", "motdepasse-essai", "lecture")
    admin, reader, nobody = app.test_client(), app.test_client(), app.test_client()
    for c, who in ((admin, "chef"), (reader, "invite")):
        assert c.post("/api/login", json={"user": who, "password": "motdepasse-essai"}, headers=HEAD).status_code == 200
    todo = {"ip": "127.0.0.1", "ports": [door[0]]}
    assert reader.post("/api/ports/host", json=todo, headers=HEAD).status_code == 403
    assert reader.post("/api/ports/preset", json={}, headers=HEAD).status_code == 403
    assert admin.post("/api/ports/host", json=todo, headers=HEAD).json["ports"]["127.0.0.1"][0]["state"] == "open"
    # Un lecteur peut relancer un test, pas faire tester un port qui n'est pas surveillé.
    assert reader.post("/api/ports/test", json={"ip": "127.0.0.1", "port": door[1]}, headers=HEAD).json["ports"]["127.0.0.1"][0]["port"] == door[0]
    assert nobody.get("/api/ports").status_code == nobody.get("/api/me").status_code == 401
    assert reader.post("/api/me", json={"label": "  Jean   Du ", "role": "admin"}, headers=HEAD).status_code == 200
    me = reader.get("/api/me").json
    assert (me["label"], me["role"], me["previous"]) == ("Jean Du", "lecture", None) and me["last"]
    assert "password" not in me and reader.get("/api/state").json["user"]["label"] == "Jean Du"
