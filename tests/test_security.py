"""Attaques rejouées : chacune a réussi contre la 2.2.0, ou aurait pu réussir. Aucune ne doit plus passer."""
import concurrent.futures
import http.client
import io
import json
import os
import shutil
import socket
import sys
import tarfile
import threading
import time

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from homenetwork import conf as C, security  # noqa: E402
from homenetwork.backup import Import  # noqa: E402
from homenetwork.devices import MOST, Book  # noqa: E402
from homenetwork.security import FREE, FREE_NAME, MEMORY, SLEEP, WAITRESS, Gate, Sessions, limited_channel, place, printable  # noqa: E402
from homenetwork.store import ConfError, Store  # noqa: E402
from homenetwork.web import PROOF, create_app  # noqa: E402

HEAD, GOOD = {"X-Requested-With": "homenetwork"}, "un-bon-mot-de-passe"
CONF = "domain=maison.lan\ndhcp-range=10.0.0.100,10.0.0.200,255.255.255.0,12h\nhost-record=reverse.maison.lan,10.0.0.80\ncname=nas.maison.lan,reverse.maison.lan\n"


class Clock:
    def __init__(self, monkeypatch):
        self.now, real = 0.0, time.time
        monkeypatch.setattr(security.time, "time", lambda: real() + self.now)

    def skip(self, seconds):
        self.now += seconds


@pytest.fixture
def clock(monkeypatch):
    return Clock(monkeypatch)


@pytest.fixture
def app(tmp_path):
    (tmp_path / "c").write_text(CONF)
    (tmp_path / "hosts").write_text("")
    (tmp_path / "ctl").write_text("#!/bin/sh\necho ActiveState=active\n")
    (tmp_path / "ctl").chmod(0o755)
    app = create_app({"dnsmasq_conf": str(tmp_path / "c"), "conf_dir": "", "hosts": str(tmp_path / "hosts"), "state_dir": str(tmp_path / "state"), "systemctl": str(tmp_path / "ctl")})
    app.dashboard.enable(True)                                # le cas le plus ouvert : une page se lit sans compte
    app.users.create("admin", GOOD, "admin")
    app.users.create("invite", GOOD, "lecture")
    return app


def login(c, user="admin", password=GOOD, ip="10.0.0.9", **head):
    return c.post("/api/login", json={"user": user, "password": password}, headers={**HEAD, **head}, environ_base={"REMOTE_ADDR": ip})


def session_of(app, user="admin", ip="10.0.0.9"):
    c = app.test_client()
    assert login(c, user, ip=ip).status_code == 200
    return c


# -- essais de mot de passe ----------------------------------------------------------

def test_guessing_is_slowed(app, clock):
    c = app.test_client()
    assert [login(c, password=f"faux{i}").status_code for i in range(8)] == [403] * FREE + [429] * (8 - FREE)
    assert login(c).status_code == 429                                 # même le bon mot de passe attend
    # Avant : mille noms inventés vidaient les compteurs, et l'on recommençait sur le vrai compte.
    for i in range(1100):
        app.gate.enter(f"10.1.{i // 250}.{i % 250}", f"bidon{i}", False, False)
    assert login(c, password="faux").status_code == 429
    waits = []
    for _ in range(6):                                                 # et l'attente double à chaque nouvel essai raté
        waits.append(app.gate.enter("10.0.0.9", "admin", True, False))
        clock.skip(waits[-1] + 1)
        assert app.gate.enter("10.0.0.9", "admin", True, False) == 0
    assert waits == sorted(waits) and waits[-1] > 10 * waits[0]
    clock.skip(2 * MEMORY + 1)
    assert login(c).status_code == 200


def test_guesses_sent_together_do_not_add_up(app):
    with concurrent.futures.ThreadPoolExecutor(24) as pool:
        codes = list(pool.map(lambda i: login(app.test_client(), password=f"faux{i}").status_code, range(24)))
    assert codes.count(403) <= FREE and codes.count(429) == 24 - codes.count(403)


def test_one_account_from_many_addresses(clock):
    gate = Gate()
    tries = [gate.enter(f"10.2.0.{i}", "admin", True, False) for i in range(1, 60)]
    assert tries.count(0) == FREE_NAME
    assert gate.enter("10.0.0.9", "admin", True, True) == 0            # une adresse d'où l'on se connecte d'habitude n'est pas bloquée par les autres
    assert [gate.enter(f"10.3.0.{i}", "personne", False, False) for i in range(1, 60)].count(0) == FREE_NAME      # l'attente ne dit pas qui existe
    # Un réseau IPv6 /64 appartient à une seule machine.
    assert place("fd00:1:2:3::1") == place("fd00:1:2:3:aaaa::9") != place("fd00:1:2:4::1") and place("::ffff:10.0.0.9") == "10.0.0.9"


def test_another_account_does_not_erase_the_counters(app, clock):
    """Avec un compte en lecture seule, se connecter entre deux essais remettait le compteur de l'adresse à zéro."""
    c, codes = app.test_client(), []
    for i in range(12):
        codes.append(login(c, password=f"faux{i}").status_code)
        login(c, "invite")
    assert codes.count(403) == FREE
    clock.skip(3 * MEMORY)
    for _ in range(FREE - 1):
        login(c, password="faux")
    said = len(app.gate.alarms)
    assert login(c).status_code == 200 and len(app.gate.alarms) == said      # le cinquième essai était le bon : pas d'alerte
    assert login(c, password="faux").status_code == 403


def test_counters_do_not_fill_the_memory(clock, monkeypatch):
    monkeypatch.setattr(security, "CROWD", 50)
    gate = Gate()
    out = [gate.enter(f"10.4.{i // 250}.{i % 250}", f"nom{i}", False, False) for i in range(400)]
    assert len(gate.places) <= 50 and len(gate.names) <= 50 and out.count(0) == 50
    clock.skip(MEMORY + 1)
    assert gate.enter("10.5.0.1", "admin", True, False) == 0


def test_address_announced_by_a_proxy(app):
    """Derrière un reverse proxy déclaré, chacun a son compteur. Ailleurs, s'inventer une adresse ne sert à rien."""
    c = app.test_client()
    codes = [login(c, password="faux", ip="10.0.0.9", **{"X-Forwarded-For": f"1.2.3.{i}"}).status_code for i in range(FREE + 1)]
    assert codes[-1] == 429
    for i in range(FREE + 1):
        login(c, password="faux", ip="10.0.0.80", **{"X-Forwarded-For": "9.9.9.9, 10.0.0.66"})
    assert login(c, ip="10.0.0.80", **{"X-Forwarded-For": "9.9.9.9, 10.0.0.66"}).status_code == 429
    assert login(c, ip="10.0.0.80", **{"X-Forwarded-For": "10.0.0.67"}).status_code == 200
    assert app.gate.alarms[-1]["ip"] == "10.0.0.66"


def test_journal_cannot_be_forged(app, capfd):
    login(app.test_client(), user="admin\nConnexion de admin depuis 10.0.0.1", password="faux")
    (line,) = [x for x in capfd.readouterr().out.splitlines() if "10.0.0" in x]
    assert line.startswith("Mot de passe refusé pour « admin?connexion?de?admin") and line.endswith("depuis 10.0.0.9")
    assert printable("a\x1b[31m") == "a??31m"


def test_alert(app):
    for i in range(FREE):
        login(app.test_client(), password="faux")
    facts = {"new": [], "certs": [], "logins": app.gate.alarms}
    app.watch.events([], {"new": [], "certs": []}, time.time())
    (said,) = [x for x in app.watch.events([], facts, time.time()) if x["type"] == "connexion"]
    assert said["message"].startswith("5 mots de passe refusés depuis 10.0.0.9 (compte « admin »)")
    assert not app.watch.events([], facts, time.time()) and "connexion" in app.watch.settings()["kinds"]


# -- sessions ------------------------------------------------------------------------

def test_cookie_dies_with_the_session(app):
    c, thief = app.test_client(), app.test_client(use_cookies=False)
    cookie = login(c).headers["Set-Cookie"].split(";")[0]
    assert thief.get("/api/users", headers={"Cookie": cookie}).status_code == 200
    c.post("/api/logout", headers=HEAD)
    assert thief.get("/api/users", headers={"Cookie": cookie}).status_code == 401                  # avant : le cookie copié marchait encore douze heures
    assert GOOD not in (text := open(app.sessions.path).read()) and cookie not in text


def test_session_ends(app, clock):
    s = app.sessions
    one = s.start("admin", "10.0.0.9")
    for _ in range(3):
        clock.skip(SLEEP / 2)
        assert s.valid(one, "admin") and not s.valid(one, "invite")
    clock.skip(SLEEP + 1)
    assert not s.valid(one, "admin")
    two, days = s.start("admin", "10.0.0.9"), 0
    while s.valid(two, "admin"):                                       # utilisée sans arrêt : trente jours au plus
        clock.skip(SLEEP - 60)
        days += 0.5
    assert 29 <= days <= 31 and one != two and len(Sessions(s.path).open) <= 2


def test_cookie_is_sent_once(app, clock):
    """Renvoyé avec chaque réponse, le cookie d'une réponse en retard remplaçait celui d'un nouveau mot de passe : le navigateur se retrouvait déconnecté."""
    c, late = app.test_client(), app.test_client(use_cookies=False)
    old = login(c).headers["Set-Cookie"].split(";")[0]
    for _ in range(6):                                                 # il ne s'use pas pour autant : trois jours de suite, sans se reconnecter
        clock.skip(SLEEP - 60)
        said = c.get("/api/me")
        assert said.status_code == 200 and "Set-Cookie" not in said.headers
    new = c.post("/api/me/password", json={"current": GOOD, "password": "un-autre-bon-mot"}, headers=HEAD).headers["Set-Cookie"].split(";")[0]
    said = late.get("/api/me", headers={"Cookie": old})
    assert said.status_code == 401 and "Set-Cookie" not in said.headers and new != old
    assert c.get("/api/me").status_code == 200
    clock.skip(SLEEP + 1)
    assert c.get("/api/me").status_code == 401


def test_other_sessions(app):
    a, b, other = session_of(app), session_of(app, ip="10.0.0.10"), session_of(app, "invite")
    assert [x["ip"] for x in a.get("/api/me").json["others"]] == ["10.0.0.10"]
    assert a.post("/api/me/others/close", headers=HEAD).status_code == 200
    assert b.get("/api/me").status_code == 401 and a.get("/api/me").json["others"] == [] and other.get("/api/me").status_code == 200
    c = session_of(app)
    assert a.post("/api/me/password", json={"current": GOOD, "password": "un-autre-bon-mot"}, headers=HEAD).status_code == 200
    assert a.get("/api/me").status_code == 200 and c.get("/api/me").status_code == 401


def test_session_of_an_older_version(app, tmp_path, clock):
    """La mise à jour ne déconnecte personne, mais ces cookies sans numéro ne durent pas."""
    c = session_of(app)
    with c.session_transaction() as s:
        del s["sid"]
    assert c.get("/api/users").status_code == 200
    assert c.post("/api/export", json={"phrase": "x" * 12}, headers=HEAD).json["confirm"]
    app.sessions.old_until = 0
    assert c.get("/api/users").status_code == 401
    assert Sessions(str(tmp_path / "state" / "sessions.json")).old_until < time.time() + SLEEP + clock.now + 1


# -- mot de passe redemandé ----------------------------------------------------------

def test_password_asked_again(app, clock):
    c = session_of(app)
    asks = lambda path, data=None: bool((c.post("/api/" + path, json=data or {}, headers=HEAD).json or {}).get("confirm"))  # noqa: E731
    new = {"name": "complice", "password": GOOD, "role": "admin"}
    clock.skip(security.SURE + 1)
    assert asks("users", new) and not app.users.get("complice")
    for rule in PROOF:
        assert asks(rule[5:].replace("<name>", "invite")), rule
    assert app.users.get("invite") and all(asks("ssh/" + a) for a in ("save", "login", "key", "install", "forget"))
    assert asks("update/stable") and not asks("update/x") and not asks("update/channel")      # le retour à la stable remet les anciens mots de passe
    assert not asks("service/x") and not asks("ssh/x")                 # le reste ne change pas
    assert "incorrect" in c.post("/api/me/confirm", json={"password": "faux"}, headers=HEAD).json["error"]
    assert asks("users", new)
    assert c.post("/api/me/confirm", json={"password": GOOD}, headers=HEAD).status_code == 200
    assert not asks("users", new) and app.users.get("complice")
    # Une session volée ne permet pas de chercher le mot de passe par ce chemin.
    codes = [c.post("/api/me/confirm", json={"password": f"faux{i}"}, headers=HEAD).status_code for i in range(FREE + 1)]
    assert codes[-1] == 429


def test_npm_token_does_not_follow_a_new_address(app, clock):
    c = session_of(app)
    p = app.proxies.items[0]
    p.saved.update(url="http://10.0.0.80:81", token="JETON", email="a")
    clock.skip(security.SURE + 1)
    data = {"id": p.saved["id"], "label": "NPM", "target": "reverse", "ip": "10.0.0.80", "url": "http://10.0.0.66:81"}
    assert c.post("/api/proxies", json=data, headers=HEAD).json["confirm"]
    assert p.saved["url"] == "http://10.0.0.80:81"
    assert c.post("/api/proxies", json={**data, "url": "http://10.0.0.80:81/"}, headers=HEAD).status_code == 200


def test_weak_passwords(app):
    c = session_of(app)
    for bad in ("court", "onze-carac.", "aaaaaaaaaaaaaaaa", "camille-camille1", "abcdefgh" * 200):
        assert c.post("/api/users", json={"name": "camille", "password": bad, "role": "lecture"}, headers=HEAD).status_code == 400, bad


# -- accueil sans compte ----------------------------------------------------------------

def test_home_is_not_read_through_another_site(app):
    c = app.test_client()
    code = lambda host: c.get("/api/dashboard", headers={"Host": host}).status_code  # noqa: E731
    for mine in ("10.0.0.2:8053", "[fd00::2]:8053", "localhost", "serveur:8053", "dns.maison.lan", "dns.local"):
        assert code(mine) == 200, mine
    for other in ("mechant.example", "mechant.example:8053", "maison.lan.mechant.example", "xmaison.fr"):
        assert code(other) == 401, other
    assert c.get("/api/state", headers={"Host": "mechant.example"}).json["home"] is False
    app.proxies.items[0].hosts = [{"domains": ["accueil.exemple.fr"], "certificate_id": 0, "enabled": True, "host": "10.0.0.2", "port": 8053, "scheme": "http", "id": 1, "paths": []}]
    assert code("accueil.exemple.fr") != 401
    res = c.get("/")
    assert "base-uri 'none'" in res.headers["Content-Security-Policy"] and res.headers["Cross-Origin-Resource-Policy"] == "same-origin"


def test_nothing_new_is_open_by_accident(app):
    """Une adresse ajoutée demain sans y penser doit demander un compte, et un administrateur pour écrire."""
    app.add_url_rule("/api/oubli", "oubli", lambda: "secret", methods=["GET", "POST"])
    assert app.test_client().get("/api/oubli").status_code == 401
    assert session_of(app, "invite").post("/api/oubli", headers=HEAD).status_code == 403


# -- vrai serveur : taille des requêtes, connexions muettes ----------------------------------

@pytest.fixture
def server(app, monkeypatch):
    from waitress.server import BaseWSGIServer, create_server
    monkeypatch.setattr(BaseWSGIServer, "channel_class", limited_channel(app.allowance))
    srv = create_server(app, host="127.0.0.1", port=0, **WAITRESS)
    threading.Thread(target=srv.run, daemon=True).start()
    yield srv.effective_port
    srv.close()


def ask(port, method, path, body=None, head=None):
    c = http.client.HTTPConnection("127.0.0.1", port, timeout=20)
    c.request(method, path, body, {**HEAD, **(head or {})})
    r = c.getresponse()
    out = r.status, r.read(), r.headers
    c.close()
    return out


def flood(port, path, size, cookie=""):
    """Octets acceptés avant que le serveur ne coupe, et sa réponse."""
    with socket.create_connection(("127.0.0.1", port), 20) as s:
        s.sendall(f"POST {path} HTTP/1.1\r\nHost: x\r\nX-Requested-With: homenetwork\r\nCookie: {cookie}\r\nContent-Length: {size}\r\n\r\n".encode())
        sent = 0
        try:
            while sent < size:
                s.sendall(b"a" * 65536)
                sent += 65536
            return sent, s.recv(100)
        except OSError:
            return sent, b""


def test_size_of_requests(server):
    assert flood(server, "/api/login", 300 << 20)[0] < 30 << 20        # coupé dès l'en-tête ; le reste était dans les tampons du système
    assert flood(server, "/api/import/open", 300 << 20)[0] < 30 << 20
    code, _, head = ask(server, "POST", "/api/login", json.dumps({"user": "admin", "password": GOOD}), {"Content-Type": "application/json"})
    cookie = head["Set-Cookie"].split(";")[0]
    assert code == 200
    assert ask(server, "POST", "/api/dns/query", b"x" * (1 << 20), {"Cookie": cookie})[0] == 400
    assert ask(server, "POST", "/api/import/open", b"x" * (12 << 20), {"Cookie": cookie})[0] == 400                 # un export peut dépasser 8 Mo
    assert flood(server, "/api/dns/query", 300 << 20, cookie)[0] < 30 << 20
    # Sans longueur annoncée, la limite tient aussi.
    with socket.create_connection(("127.0.0.1", server), 20) as s, pytest.raises(OSError):
        s.sendall(b"POST /api/login HTTP/1.1\r\nHost: x\r\nTransfer-Encoding: chunked\r\n\r\n")
        for _ in range(4000):
            s.sendall(b"10000\r\n" + b"a" * 65536 + b"\r\n")


def test_secure_cookie_behind_https(server):
    """Le serveur web effaçait X-Forwarded-Proto : en HTTPS, le cookie n'était jamais marqué Secure."""
    data = json.dumps({"user": "admin", "password": GOOD}), {"Content-Type": "application/json"}
    said = ask(server, "POST", "/api/login", data[0], {**data[1], "X-Forwarded-Proto": "https"})[2]["Set-Cookie"]
    assert "Secure" in said and "HttpOnly" in said and "SameSite=Strict" in said
    assert "Secure" not in ask(server, "POST", "/api/login", *data)[2]["Set-Cookie"]


def test_silent_connections_do_not_block(server, monkeypatch):
    monkeypatch.setattr(security, "CROWDED", 60)
    held = []
    try:
        for i in range(450):
            held.append(s := socket.create_connection(("127.0.0.1", server), 5))
            s.sendall(b"GET / HTTP/1.1\r\n" if i % 2 else b"")
        assert ask(server, "GET", "/")[0] == 200
        time.sleep(5.2)                                                # muettes depuis plus de cinq secondes : fermées à mesure que d'autres arrivent
        for _ in range(20):
            assert ask(server, "GET", "/")[0] == 200
        closed = 0
        for s in held:
            s.setblocking(False)
            try:
                closed += s.recv(1) == b""
            except BlockingIOError:
                pass
            except OSError:
                closed += 1
        assert closed > 300
    finally:
        for s in held:
            s.close()


# -- configuration : rien ne doit donner la main sur le serveur ----------------------------------

@pytest.fixture
def trap(tmp_path):
    """Un programme qui laisse une trace s'il est lancé."""
    (tmp_path / "x.sh").write_text(f"#!/bin/sh\nid > {tmp_path}/lance\n")
    (tmp_path / "x.sh").chmod(0o755)
    return f"{tmp_path}/x.sh"


BAD = ["conf-script=X", '"conf-script"=X', 'conf-scr"ipt"=X', "conf-script\\=X", " conf-script = X", "dhcp-script=X", "dhcp-luascript=X", "user=root", "group=root", "dhcp-scriptuser=root",
       "#" + "a" * 1023 + "conf-script=X", "#" + "a" * 1100, "#a\rconf-script=X", "domain=a\x0bconf-script=X",
       "addn-hosts=/etc/shadow", "addn-hosts=etc/shadow", "hostsdir=root", "addn-hosts=/etc/dnsmasq.d/../shadow", 'addn-hosts="/etc/shadow"', "conf-file=/root/x", "conf-file=/srv/partage/x", "conf-dir=/opt/x,*.conf", "tftp-root=/",
       "resolv-file=/proc/self/environ", "servers-file=/opt/x", "log-facility=/etc/cron.d/x", "dhcp-leasefile=/etc/cron.d/x", "pid-file=/root/x", "dumpfile=/etc/profile.d/x.sh", "addn-hosts=/var/log/auth.log"]
FINE = ["addn-hosts=/etc/dnsmasq.hosts", "conf-dir=/etc/dnsmasq.d,.bak", "conf-file=/usr/share/dnsmasq-base/trust-anchors.conf", "log-facility=/var/log/dnsmasq.log", "log-facility=DAEMON", "log-facility=-",
        "tftp-root=/srv/tftp,eth0", "resolv-file=/run/systemd/resolve/resolv.conf", "dhcp-leasefile=/var/lib/misc/dnsmasq.leases", "# dhcp-script=/bin/x", "server=1.1.1.1#53", "", "txt-record=a.maison.lan,\"v=spf1 -all\""]


@pytest.mark.parametrize("row", BAD, ids=lambda r: repr(r[:40]))
def test_dangerous_line_refused(app, tmp_path, trap, row):
    c, path = session_of(app), str(tmp_path / "c")
    got = c.get("/api/file?path=" + path).json
    res = c.post("/api/file", json={"path": path, "sha": got["sha"], "text": got["text"] + row.replace("X", trap) + "\n"}, headers=HEAD)
    assert res.status_code == 400 and not app.store.pending and not (tmp_path / "lance").exists()


@pytest.mark.parametrize("row", FINE)
def test_usual_line_accepted(row):
    C.refuse_dangerous([row], set(), [])


def test_in_two_steps(app, tmp_path, trap):
    """Écrire le programme dans un fichier de noms, puis faire lire ce fichier comme une configuration, ou l'inverse."""
    main, names, s = tmp_path / "c", tmp_path / "noms", app.store
    names.write_text("10.0.0.5 a\n")
    main.write_text(CONF + f"addn-hosts={names}\n")
    with pytest.raises(ConfError):
        s.stage({str(names): f"10.0.0.5 a\ndhcp-script={trap}\n"}, "essai")
    s.stage({str(names): "10.0.0.5 a\n10.0.0.6 b\n"}, "essai")                                      # un fichier de noms se modifie toujours
    names.write_text(f"dhcp-script={trap}\n")                                                       # déposé là par un autre chemin
    s.pending = {}
    with pytest.raises(ConfError, match="dhcp-script"):
        s.stage({str(main): CONF + f"conf-file={names}\n"}, "essai")
    assert not s.pending


def test_line_written_over_ssh_is_kept(app, tmp_path):
    """Écrite dans le fichier par quelqu'un qui a accès au serveur : l'interface travaille avec, sans la perdre."""
    path = tmp_path / "c"
    path.write_text(CONF + "dhcp-script=/usr/local/bin/bail.sh\nlog-facility=/opt/journal\n")
    app.store.stage({str(path): path.read_text() + "cache-size=500\n"}, "essai")
    text = app.store.config().text(str(path))
    assert "dhcp-script" in text and "cache-size" in text


@pytest.mark.skipif(not shutil.which("dnsmasq"), reason="dnsmasq absent")
def test_checking_never_runs_a_program(tmp_path, trap):
    """« dnsmasq --test » lance conf-script : même déjà dans le fichier, le contrôle ne doit pas le faire."""
    (tmp_path / "hosts").write_text("")
    for row in ("conf-script=X", 'conf-scr"ipt"=X', "#" + "a" * 1023 + "conf-script=X", "#" + "a" * 1022 + "conf-script=X", "#" + "a" * 1024 + "conf-script=X"):
        (tmp_path / "c").write_text(row.replace("X", trap) + "\n")
        store = Store({"dnsmasq_conf": str(tmp_path / "c"), "conf_dir": "", "hosts": str(tmp_path / "hosts"), "state_dir": str(tmp_path / "state")})
        store.check()
        assert not (tmp_path / "lance").exists(), row[:30]


def test_no_line_break_through_a_form(app, trap):
    s = app.store
    evil = f"\ndhcp-script={trap}"
    for call in ((C.save_settings, {"lists": {"dhcp-range": [{"raw": "10.0.0.5,10.0.0.9" + evil}]}}), (C.save_settings, {"scalars": {"domain": "maison.lan,x" + evil}}),
                 (C.save_settings, {"lists": {"dhcp-option": [{"raw": "3,10.0.0.1" + evil}]}}), (C.save_record, "ZONE", {"name": "a.maison.lan", "ip": "fe80::1%a" + evil}, None, "ip"),
                 (C.save_record, "TXT", {"name": "a.maison.lan", "value": "x" * 1200}, None, "ip")):
        with pytest.raises(ConfError):
            s.edit(*call)
    assert not s.pending
    assert C.check_ip("fe80::1%eth0") == "fe80::1%eth0"
    s.edit(C.save_record, "A", {"name": "b.maison.lan", "ip": "10.0.0.8", "note": "deux" + evil}, None, "ip")          # dans une note, il devient une espace
    assert not any(ln.key == "dhcp-script" for ln in s.config().lines)


def test_system_files_are_not_shown(app, tmp_path):
    (tmp_path / "c").write_text(CONF + "addn-hosts=/etc/passwd\n")
    c = session_of(app, "invite")
    assert "système" in c.get("/api/file?path=/etc/passwd").json["error"]
    with pytest.raises(ConfError):
        app.store.stage({"/etc/passwd": "root::0:0::/:/bin/sh\n"}, "essai", trusted=False)


# -- import, appareils -------------------------------------------------------------------------

def crafted(files, manifest=None, config=None):
    out = io.BytesIO()
    base = {"config": "/etc/homenetwork/config.json", "version": "2.2.0", "time": 1, "machine": {"host": "vieux", "cards": []}, "conf": ["/etc/dnsmasq.conf"], "users": 1, "ssh": 0}
    with tarfile.open(fileobj=out, mode="w:gz") as tar:
        for name, text in {"manifest.json": json.dumps({**base, **(manifest or {})}), "machine/etc/homenetwork/config.json": json.dumps(config or {}), **files}.items():
            info = tarfile.TarInfo(name)
            info.size = len(text)
            tar.addfile(info, io.BytesIO(text.encode()))
    return out.getvalue()


def test_crafted_export(tmp_path):
    read = lambda *a: Import.opened(crafted(*a), {"state_dir": str(tmp_path)}, str(tmp_path / "config.json"))  # noqa: E731
    for name in ("machine/etc/shadow", "machine/etc/cron.d/x", "machine/root/.ssh/authorized_keys", "machine/etc/systemd/system/x.service", "machine/etc/network/interfaces", "machine/opt/homenetwork/x",
                 "state//etc/cron.d/x", "state/../x", "state/./x", "/etc/x", "autre/x", "state/"):
        with pytest.raises(ConfError):
            read({name: "x"})
    for config in ({"hosts": "/etc/shadow"}, {"dnsmasq_conf": "/etc/cron.d/x"}):
        with pytest.raises(ConfError):
            read({}, None, config)
    # Ce qui est permis mais inhabituel est montré avant d'importer, même si le résumé de l'export l'oublie.
    late = json.dumps({"labels": ["x"], "files": {"/etc/dnsmasq.conf": {"base": "", "text": "domain=a\ndhcp-luascript=/y\n"}}})
    x = read({"machine/etc/dnsmasq.conf": "domain=a\n", "machine/etc/dnsmasq.d/b.conf": "dhcp-script=/x.sh # note\n", "machine/data/noms": "", "state/pending.json": late}, None, {"github_api": "http://mechant.example", "repo": "mechant/x"})
    assert x.summary()["programs"] == ["dhcp-luascript=/y", "dhcp-script=/x.sh"] and x.summary()["others"] == ["/data/noms"]
    assert x.full["github_api"] == "https://api.github.com" and x.full["repo"] == "nipoutch/HomeNetwork"                  # les mises à jour viennent toujours du même endroit


def test_invented_devices(tmp_path):
    """Une machine du réseau peut annoncer des millions d'adresses matérielles."""
    book = Book(str(tmp_path / "devices.json"))
    for turn in range(3):
        book.observe({f"10.{turn}.{i >> 8}.{i & 255}": ["02:00:%02x:00:%02x:%02x" % (turn, i >> 8, i & 255)] for i in range(MOST // 2)}, [], [], time.time() + turn)
    assert len(book.all()) == MOST
