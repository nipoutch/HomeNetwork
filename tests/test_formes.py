"""Des données absurdes, à chaque adresse de l'interface : un refus expliqué, jamais une erreur interne.

La page n'en envoie pas de pareilles. Une extension du navigateur, un script ou un outil d'administration, si. Les fichiers de dnsmasq se modifient
aussi à la main, et dans NPM l'adresse d'un service est un texte libre : une ligne mal écrite ne doit pas emporter une page entière."""
import inspect
import json
import random
import re
import socket

import pytest

from homenetwork import conf, dashboard, notify, npm, shell
from homenetwork.web import create_app

ODD = [None, [], {}, 0, -1, 1.5, True, "", "x", "é\u0000\n", "10.0.0.20", "../../etc/passwd", "9" * 30, ["x"], [None], [{}], [[1]], {"x": None}, 10**30, "a" * 3000, 1e300]
GOOD = ["nas", "10.0.0.21", "aa:bb:cc:00:00:21", "A", "CNAME", "TXT", "x.maison.lan", "12h", "22", 22, True, False, "", "all", "pick", "ntfy", "mail", "https", "admin"]
NESTED = {"fields", "settings", "channels", "groups", "npm", "lists", "flags", "scalars"}
WORDS = sorted({a or b for m in (conf, dashboard, notify, npm, shell) for a, b in re.findall(r'\.get\("(\w{1,24})"|\["(\w{1,24})"\]', inspect.getsource(m))})


@pytest.fixture
def app(tmp_path, monkeypatch):
    (tmp_path / "c").write_text("domain=maison.lan\ndhcp-range=10.0.0.100,10.0.0.200,1h\ndhcp-host=aa:bb:cc:00:00:20,10.0.0.20,pc\nhost-record=nas.maison.lan,10.0.0.5\n")
    (tmp_path / "hosts").write_text("127.0.0.1 localhost\n10.0.0.9 tel\n")
    (tmp_path / "true").write_text("#!/bin/sh\necho ActiveState=active\n")
    (tmp_path / "true").chmod(0o755)
    app = create_app({"dnsmasq_conf": str(tmp_path / "c"), "conf_dir": "", "hosts": str(tmp_path / "hosts"), "state_dir": str(tmp_path / "state"), "unit_file": str(tmp_path / "unit"),
                      "app_dir": str(tmp_path / "opt"), "github_api": "http://127.0.0.1:9", **{k: str(tmp_path / "true") for k in ("systemctl", "journalctl", "systemd_run")}})
    app.users.create("admin", "motdepasse-essai", "admin")
    app.shells.save(["nas.maison.lan"], app.shells.save_login("", {"user": "root", "password": "x"}))
    app.ports.set_host("10.0.0.20", [22])
    app.testing, app.config["PROPAGATE_EXCEPTIONS"] = False, False
    monkeypatch.setattr("time.sleep", lambda s: None)
    monkeypatch.setattr("homenetwork.setup.rivals", lambda *a, **k: [])
    # Rien ne sort de cette machine pendant l'essai.
    for name in ("homenetwork.web.ping_all", "homenetwork.presence.ping_all"):
        monkeypatch.setattr(name, lambda ips, **k: {})
    for name in ("homenetwork.web.neighbours", "homenetwork.presence.neighbours"):
        monkeypatch.setattr(name, lambda ips: ({}, set()))
    monkeypatch.setattr("homenetwork.ports.probe", lambda ip, port: ("closed", None))
    monkeypatch.setattr(socket, "create_connection", lambda *a, **k: (_ for _ in ()).throw(ConnectionRefusedError()))
    return app


def test_odd_data_is_refused_politely(app):
    dice, head, client = random.Random(2027), {"X-Requested-With": "homenetwork"}, app.test_client()
    enter = lambda: client.post("/api/login", json={"user": "admin", "password": "motdepasse-essai"}, headers=head)  # noqa: E731
    assert enter().status_code == 200
    crashed, count = {}, 0

    def call(rule, method, sent):
        url = re.sub(r"<(?:\w+:)?\w+>", lambda m: dice.choice(["x", "10.0.0.20", "save", "login", "key", "delete", "tile", "page"]), rule)
        res = client.get(url, query_string=sent if isinstance(sent, dict) else {}, headers=head) if method == "GET" \
            else client.post(url, data=json.dumps(sent), content_type="application/json", headers=head)
        if res.status_code == 401:
            enter()
        if res.status_code >= 500:
            crashed.setdefault(f"{method} {rule}", sent)
    for r in app.url_map.iter_rules():
        if not r.rule.startswith("/api") or r.rule in ("/api/logout", "/api/users/<name>/delete"):
            continue
        words = sorted(set(re.findall(r'"(\w{1,20})"', inspect.getsource(inspect.unwrap(app.view_functions[r.endpoint])))))
        for method in r.methods & {"GET", "POST"}:
            tries = [None, [], "x", 3, {}] + [{k: dice.choice(ODD) for k in dice.sample(words, min(len(words), dice.randint(1, 5)))} for _ in range(14)]
            for _ in range(25 if method == "POST" else 0):          # puis des champs plausibles, avec d'autres qui ne le sont pas
                inner = {k: dice.choice(ODD + GOOD) for k in dice.sample(WORDS, dice.randint(1, 12))}
                tries.append({**{k: dice.choice(GOOD) for k in words if dice.random() < .4}, **inner, **{k: inner for k in NESTED & set(words)}})
            for sent in tries:
                call(r.rule, method, sent)
                count += 1
    assert not crashed and count > 3000, crashed


PAGES = ("dns", "network", "state", "settings", "files", "history", "presence", "dashboard", "alerts/page", "proxies", "setup", "address/10.0.0.20", "pending", "ssh")
KEYS = ("dhcp-host", "dhcp-range", "host-record", "cname", "address", "server", "txt-record", "srv-host", "mx-host", "dhcp-option", "domain", "ptr-record", "addn-hosts", "conf-dir", "listen-address", "interface", "port", "cache-size", "")
BITS = ("10.0.0.20", "10.0.0.100", "300.1.1.1", "a.b.c.d", "255.255.255.0", "12h", "infinite", "static", "fd00::1", "[fd00::1]", "::", "aa:bb:cc:00:00:20", "id:01:aa", "set:salon", "tag:!known", "option:router", "3", "nas", "nas.maison.lan", "*.maison.lan",
        "/maison.lan/", "/a/b/", "#", "1.1.1.1#53", "1.1.1.1@eth0", '"texte, long"', '"', "", " ", "é", "-1", "99999", "eth0", "constructor:eth0", "10.0.0.0/99", "/rien/du/tout", "=", ",,", "ignore", "x" * 70, "# note", "_ldap._tcp")


def signed_in(app):
    client = app.test_client()
    client.environ_base["HTTP_X_REQUESTED_WITH"] = "homenetwork"
    assert client.post("/api/login", json={"user": "admin", "password": "motdepasse-essai"}).status_code == 200
    return client


def test_files_written_by_hand_break_no_page(app, tmp_path, monkeypatch):
    monkeypatch.setattr("homenetwork.dnsquery.query", lambda *a, **k: (_ for _ in ()).throw(TimeoutError()))
    dice, client, broken = random.Random(2028), signed_in(app), {}
    some = lambda most: dice.choice((",", ",", "/", " ")).join(dice.choice(BITS) for _ in range(dice.randint(0, most)))  # noqa: E731
    for _ in range(60):
        conf = "domain=maison.lan\ndhcp-range=10.0.0.100,10.0.0.200,1h\n" + f"dhcp-leasefile={tmp_path}/baux\n" + "".join(f"{dice.choice(('', '', '', '# ', '  '))}{dice.choice(KEYS)}={some(6)}\n" for _ in range(20))
        (tmp_path / "c").write_text(conf)
        (tmp_path / "hosts").write_text("".join(some(4).replace(",", " ") + "\n" for _ in range(5)))
        (tmp_path / "baux").write_text("".join(" ".join((dice.choice(("0", "1999999999", "x")), *(dice.choice(BITS) for _ in range(dice.randint(0, 4))))) + "\n" for _ in range(5)))
        broken.update({page: conf for page in PAGES if client.get("/api/" + page).status_code >= 500})
        app.watch.step()
        if app.watch.broken:
            broken[app.watch.broken] = conf
    assert not broken, broken


def test_a_badly_written_address_in_npm_stays_alone(app, monkeypatch):
    """Avant : une seule, et l'accueil ne s'affichait plus."""
    monkeypatch.setattr("homenetwork.watch.SURE", 0)
    hosts = ["fd00::60", "[fd00::60]", "[fd00::60", "host:8080", "10.0.0.5/app", "", "a b", "user@host", "x" * 300, "%zz", "10.0.0.20"]
    app.dashboard.enable(True)
    app.proxies.items[0].hosts = [{"id": i, "domains": [f"s{i}.maison.lan"], "scheme": "http", "host": h, "port": 80, "certificate_id": 0, "ssl_forced": False, "websocket": False, "block_exploits": False,
                                   "enabled": True, "error": "", "access_list_id": 0, "paths": []} for i, h in enumerate(hosts)]
    client = signed_in(app)
    app.watch.step()
    assert [page for page in PAGES if client.get("/api/" + page).status_code != 200] == [] and not app.watch.broken
    tiles = {t["id"]: t for t in client.get("/api/dashboard").json["tiles"]}
    assert len(tiles) == len(hosts) and tiles["s0.maison.lan"]["direct"] == "http://[fd00::60]:80"
    assert all(app.watch.state[f"tile:s{i}.maison.lan"]["ok"] is False for i in range(len(hosts))) and "mal écrite" in app.watch.state["tile:s2.maison.lan"]["why"]
