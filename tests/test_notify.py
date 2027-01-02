"""Envoi des alertes, face à un vrai petit serveur ntfy et à un vrai petit serveur SMTP (TLS, STARTTLS, en clair, trois façons de se connecter)."""
import base64
import email
import email.policy
import hashlib
import hmac
import http.server
import json
import os
import socketserver
import ssl
import subprocess
import threading
import time

import pytest

from homenetwork import notify as N
from homenetwork import watch as W
from homenetwork.conf import ConfError
from homenetwork.web import create_app

TOKEN = "tk_" + "a1" * 14 + "b"                     # la forme exacte de ntfy : 32 caractères
SECRET = "mot de passé"                            # accentué : smtplib le refuserait
EVENT = {"type": "service", "ok": False, "id": "tile:photo", "name": "photo", "title": "photo ne répond plus", "message": "photo ne répond plus : panne.", "url": "https://photo.maison.lan"}


@pytest.fixture(scope="session")
def cert(tmp_path_factory):
    folder = tmp_path_factory.mktemp("cert")
    subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-keyout", str(folder / "key"), "-out", str(folder / "cert"), "-days", "2", "-subj", "/CN=localhost",
                    "-addext", "subjectAltName=DNS:localhost"], check=True, capture_output=True)
    return folder


class Smtp(socketserver.StreamRequestHandler):
    def say(self, text):
        self.wfile.write(text.encode() + b"\r\n")

    def read(self):
        return self.rfile.readline().decode().rstrip("\r\n")

    def handle(self):
        try:
            self.talk()
        except (OSError, ValueError):
            pass

    def secure(self):
        self.request = self.server.context.wrap_socket(self.request, server_side=True)
        self.rfile, self.wfile, self.safe = self.request.makefile("rb"), self.request.makefile("wb", 0), True

    def talk(self):
        srv, self.safe, known, d = self.server, False, False, lambda s: base64.b64decode(s).decode()
        if srv.mode == "tls":
            self.secure()
        self.say("220 essai")
        while line := self.read():
            srv.lines.append(line)
            word = line.split()[0].upper()
            if word == "EHLO":
                more = (["STARTTLS"] if srv.mode == "starttls" and not self.safe else []) + (["AUTH " + srv.auth] if srv.auth and (self.safe or srv.mode == "none") else [])
                for i, x in enumerate(["essai", *more]):
                    self.say(("250 " if i == len(more) else "250-") + x)
            elif word == "STARTTLS":
                self.say("220 allez")
                self.secure()
            elif word == "AUTH":
                way = line.split()[1]
                if way == "PLAIN":
                    known = d(line.split()[2]) == f"\0moi\0{SECRET}"
                elif way == "LOGIN":
                    self.say("334 VXNlcm5hbWU6")
                    who = d(self.read())
                    self.say("334 UGFzc3dvcmQ6")
                    known = (who, d(self.read())) == ("moi", SECRET)
                else:
                    self.say("334 " + base64.b64encode(b"<1@essai>").decode())
                    known = d(self.read()) == "moi " + hmac.new(SECRET.encode(), b"<1@essai>", hashlib.md5).hexdigest()
                srv.ways.append(way)
                self.say("235 ok" if known else "535 " + srv.refusal)
            elif word == "MAIL":
                self.say("250 ok" if known or not srv.auth else "530 connectez-vous")
            elif word == "RCPT":
                self.say("550 inconnu" if "absent@" in line else "250 ok")
            elif word == "DATA":
                self.say("354 allez")
                body = b""
                while (row := self.rfile.readline()) != b".\r\n":
                    body += row
                srv.got.append(email.message_from_bytes(body, policy=email.policy.default))
                self.say("250 pris")
            elif word == "QUIT":
                self.say("221 au revoir")
                return
            else:
                self.say("250 ok")


@pytest.fixture
def smtp(cert, monkeypatch):
    class Server(socketserver.ThreadingTCPServer):
        allow_reuse_address = daemon_threads = True
    srv = Server(("127.0.0.1", 0), Smtp)
    srv.mode, srv.auth, srv.refusal, srv.got, srv.ways, srv.lines = "tls", "PLAIN LOGIN", "5.7.8 mauvais mot de passe", [], [], []
    srv.context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    srv.context.load_cert_chain(cert / "cert", cert / "key")
    srv.trust = ssl.create_default_context
    monkeypatch.setattr(N.ssl, "create_default_context", lambda *a, f=ssl.create_default_context, **k: f(*a, cafile=str(cert / "cert"), **k))
    srv.settings = lambda **more: {"host": "localhost", "port": srv.server_address[1], "security": srv.mode, "user": "moi", "secret": SECRET, "sender": "maison@exemple.fr", "to": "a@exemple.fr", **more}
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield srv
    srv.shutdown()
    srv.server_close()


@pytest.fixture
def ntfy():
    class Handler(http.server.BaseHTTPRequestHandler):
        def do_POST(self):
            data = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            self.server.got.append((self.path, self.headers.get("Authorization"), data))
            self.send_response(self.server.code)
            self.end_headers()
            # Comme le vrai : il répète tout le message reçu.
            self.wfile.write(self.server.text or json.dumps({"id": "x", "time": 1, "expires": 2, "event": "message", **data}, ensure_ascii=False).encode())

        def log_message(self, *a):
            pass
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    srv.code, srv.text, srv.got, srv.url = 200, b"", [], f"http://127.0.0.1:{srv.server_port}"
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield srv
    srv.shutdown()


@pytest.fixture
def watch(tmp_path):
    return make(tmp_path)


def make(folder, resolve=lambda name: ""):
    return W.Watch(str(folder), lambda: [], lambda: {"new": [], "certs": []}, resolve, "DHCP")


def send(watch, channel, settings, *events):
    watch.post(channel, N.CHANNELS[channel].clean(settings, {}), watch.message(list(events) or [EVENT]))


# -- e-mail ------------------------------------------------------------------------------

@pytest.mark.parametrize("mode", ["tls", "starttls", "none"])
@pytest.mark.parametrize("auth, way", [("PLAIN LOGIN", "PLAIN"), ("LOGIN", "LOGIN"), ("XOAUTH2 CRAM-MD5", "CRAM-MD5")])
def test_mail(watch, smtp, mode, auth, way):
    smtp.mode, smtp.auth = mode, auth
    send(watch, "mail", smtp.settings(to="a@exemple.fr, b@exemple.fr"))
    m = smtp.got[0]
    assert smtp.ways == [way] and m["To"] == "a@exemple.fr, b@exemple.fr" and m["From"] == "HomeNetwork <maison@exemple.fr>"
    assert m["Subject"] == "[HomeNetwork] photo ne répond plus" and m["Auto-Submitted"] == "auto-generated" and m["Date"] and m["Message-ID"].endswith("@exemple.fr>")
    assert "photo ne répond plus : panne." in m.get_content() and "https://photo.maison.lan" in m.get_content()
    assert smtp.lines[0].upper() == "EHLO [127.0.0.1]"


def test_mail_without_account_or_encryption(watch, smtp):
    smtp.mode, smtp.auth = "none", ""
    send(watch, "mail", smtp.settings(user="", secret=""))
    assert len(smtp.got) == 1 and not smtp.ways
    smtp.auth = "CRAM-MD5 PLAIN"                   # en clair, la méthode qui ne montre pas le mot de passe passe devant
    send(watch, "mail", smtp.settings())
    assert smtp.ways == ["CRAM-MD5"]


def test_never_in_clear_by_accident(watch, smtp):
    """STARTTLS retiré par quelqu'un sur le chemin : rien n'est envoyé, surtout pas le mot de passe."""
    smtp.mode = "none"
    with pytest.raises(ConfError, match="ne propose pas STARTTLS"):
        send(watch, "mail", smtp.settings(security="starttls"))
    assert not smtp.ways and not smtp.got


def test_mail_certificate_is_checked(watch, smtp, monkeypatch):
    monkeypatch.setattr(N.ssl, "create_default_context", smtp.trust)
    for smtp.mode in ("tls", "starttls"):
        with pytest.raises(ConfError, match="certificat de localhost"):
            send(watch, "mail", smtp.settings())
    assert not smtp.ways


def test_mail_errors_are_explained(watch, smtp, monkeypatch):
    monkeypatch.setattr(N, "WAIT", .5)
    for more, said in (({"secret": "faux"}, "mot de passe d'application"), ({"to": "absent@exemple.fr"}, "refuse le destinataire absent@exemple.fr"), ({"user": ""}, "refuse l'expéditeur"),
                       ({"host": "nulle-part.invalid"}, "aucune adresse"), ({"port": 9}, "injoignable"), ({"security": "starttls"}, "ne répond pas|coupé")):
        with pytest.raises(ConfError, match=said):
            send(watch, "mail", smtp.settings(**more))
    smtp.refusal = "5.7.139 Authentication unsuccessful, basic authentication is disabled."
    with pytest.raises(ConfError, match="Microsoft"):
        send(watch, "mail", smtp.settings(secret="faux"))
    smtp.auth = "XOAUTH2"
    with pytest.raises(ConfError, match="XOAUTH2"):
        send(watch, "mail", smtp.settings())
    smtp.mode = "starttls"
    with pytest.raises(ConfError, match="ne parle pas TLS"):
        send(watch, "mail", smtp.settings(security="tls"))
    with pytest.raises(N.Partly, match="absent@"):
        smtp.auth = "PLAIN"
        send(watch, "mail", smtp.settings(to="absent@exemple.fr a@exemple.fr"))
    assert len(smtp.got) == 1


def test_mail_settings():
    good = {"host": "SMTP.exemple.fr ", "sender": "a@b.fr", "to": "a@b.fr;c@d.fr a@b.fr"}
    x = N.Mail.clean(good, {})
    assert x == {"host": "smtp.exemple.fr", "port": 465, "security": "tls", "user": "", "sender": "a@b.fr", "to": ["a@b.fr", "c@d.fr"]}
    assert N.Mail.clean({**good, "security": "starttls"}, {})["port"] == 587
    for bad in ({"host": "a b"}, {"host": ""}, {"host": "x/y"}, {"port": "0"}, {"port": "x"}, {"sender": ""}, {"sender": "a@b.fr\r\nBcc: x@y.fr"}, {"to": ""}, {"to": "a@b.fr>"}, {"user": "moi"},
                {"user": "moi", "secret": "a\nb"}, {"to": " ".join(f"a{i}@b.fr" for i in range(11))}):
        with pytest.raises(ConfError):
            N.Mail.clean({**good, **bad}, {})


def test_names_chosen_by_devices_stay_harmless(watch, smtp, ntfy):
    nasty = {**EVENT, "title": "tel\r\nBcc: x@y.fr\x00 est là", "message": "tel\r\n.\r\nMAIL FROM:<x@y.fr>", "url": ""}
    send(watch, "mail", smtp.settings(), nasty)
    assert smtp.got[0]["Subject"] == "[HomeNetwork] tel Bcc: x@y.fr est là" and not smtp.got[0]["Bcc"]
    assert len(smtp.got) == 1 and sum(r.upper().startswith("MAIL") for r in smtp.lines) == 1
    send(watch, "ntfy", {"url": ntfy.url, "topic": "maison"}, nasty)
    assert ntfy.got[0][2]["title"] == "tel Bcc: x@y.fr est là"


# -- ntfy --------------------------------------------------------------------------------

def test_ntfy(watch, ntfy):
    send(watch, "ntfy", {"url": ntfy.url + "/maison", "priority": 5})                     # l'adresse du sujet, copiée telle quelle
    path, auth, m = ntfy.got.pop()
    assert path == "/" and auth is None and m == {"topic": "maison", "title": "photo ne répond plus", "message": "photo ne répond plus : panne.", "tags": ["warning"], "priority": 5, "click": "https://photo.maison.lan"}
    send(watch, "ntfy", {"url": ntfy.url, "topic": "maison", "auth": "token", "secret": TOKEN}, {**EVENT, "ok": True}, {**EVENT, "ok": True, "url": "https://b", "message": "é" * 4000})
    _, auth, m = ntfy.got.pop()
    assert auth == "Bearer " + TOKEN and m["priority"] == 3 and "click" not in m and 3700 < len(m["message"].encode()) < 4096 and m["message"].endswith("…")
    send(watch, "ntfy", {"url": ntfy.url, "topic": "maison", "auth": "password", "user": "moi", "secret": SECRET})
    assert base64.b64decode(ntfy.got.pop()[1].split()[1]).decode() == f"moi:{SECRET}"


def test_ntfy_errors_are_explained(watch, ntfy):
    for ntfy.code, ntfy.text, said in ((403, b'{"code":40301}', "n'autorise pas l'écriture"), (401, b'{"code":40101}', "ce nom ou ce mot de passe"),
                                       (401, b"<html>401", "liste d'accès du reverse proxy"), (403, b"<html>403", "adresse directe"), (429, b"", "trop de messages"), (301, b"", "redirige"), (500, b"", "erreur 500"),
                                       (200, b"<html>", "pas comme un serveur ntfy"), (200, b"[]", "pas comme un serveur ntfy")):
        with pytest.raises(ConfError, match=said):
            send(watch, "ntfy", {"url": ntfy.url, "topic": "maison"})
    for bad in ({"url": "ntfy.exemple.fr"}, {"url": "https://x/a/b"}, {"url": "https://x/autre", "topic": "maison"}, {"topic": "é"}, {"topic": "a/b"}, {"url": "https://moi:secret@x"}, {"auth": "token"},
                {"auth": "password", "secret": "x"}):
        with pytest.raises(ConfError):
            N.Ntfy.clean({"url": "https://x", "topic": "maison", **bad}, {})


def test_ntfy_token(watch, ntfy):
    x = {"url": ntfy.url, "topic": "maison", "auth": "token"}
    assert N.Ntfy.clean({**x, "secret": f" {TOKEN}\t"}, {})["secret"] == TOKEN                          # collé avec un espace
    for bad in ("motdepasse-de-homenetwork", TOKEN[:-1], TOKEN + "x"):
        with pytest.raises(ConfError, match=f"32 caractères, celui-ci en a {len(bad)}"):
            N.Ntfy.clean({**x, "secret": bad}, {})
    ntfy.code, ntfy.text = 401, b'{"code":40101,"http":401,"error":"unauthorized"}'
    with pytest.raises(ConfError, match="ne connaît pas ce jeton"):
        send(watch, "ntfy", {**x, "secret": TOKEN})


# -- plusieurs canaux --------------------------------------------------------------------

def test_a_broken_channel_does_not_hold_the_others(tmp_path, ntfy, smtp):
    w = make(tmp_path)
    w.save({"ntfy": {"on": True, "url": ntfy.url, "topic": "maison"}, "mail": {"on": True, **smtp.settings(secret="faux")}}, W.KINDS)
    now = time.time()
    w.queue = [{"to": k, "message": w.message([EVENT]), "at": now, "next": 0, "tries": 0} for k in ("mail", "ntfy")]
    w.flush()
    s = w.settings()["channels"]
    assert len(ntfy.got) == 1 and s["ntfy"]["sent"] and not s["ntfy"]["waiting"] and s["mail"]["waiting"] == 1 and "mot de passe" in s["mail"]["error"]
    w = make(tmp_path)                             # un redémarrage garde le message et les réglages
    w.save({"mail": {"on": True, **smtp.settings()}}, W.KINDS)
    w.queue[0]["next"] = 0
    w.flush()
    assert len(smtp.got) == 1 and not w.queue and not w.errors
    w.queue = [{"to": "ntfy", "message": {}, "at": now, "next": 0, "tries": 0}, {"to": "mail", "message": w.message([EVENT]), "at": now, "next": 0, "tries": 0}]
    w.flush()                                      # un message abîmé non plus
    assert len(smtp.got) == 2 and "inattendu" in w.errors["ntfy"]


def test_switched_off_keeps_its_settings(tmp_path, ntfy):
    w = make(tmp_path)
    w.save({"ntfy": {"on": True, "url": ntfy.url, "topic": "maison", "auth": "token", "secret": TOKEN}, "webhook": {"on": True, "url": "http://10.0.0.1/a"}}, ["service"])
    w.queue = [{"to": "ntfy", "message": {}, "at": time.time(), "next": 9e9, "tries": 0}]
    w.save({"ntfy": {"on": False, "url": "n'importe quoi"}, "webhook": {"on": False, "url": ""}}, ["service"])
    w = make(tmp_path)
    assert not w.active and not w.queue and w.ways["ntfy"]["secret"] == TOKEN and w.ways["webhook"] == {"url": "http://10.0.0.1/a"}
    w.save({"ntfy": {"on": True, "url": ntfy.url, "topic": "maison", "auth": "token", "secret": ""}}, ["service"])
    assert w.on == ["ntfy"]
    with pytest.raises(ConfError):
        w.save({"pigeon": {"on": True}}, [])


def test_settings_of_the_stable_version(tmp_path):
    """Dans les deux sens : ses réglages sont repris, et elle relit les nôtres."""
    (tmp_path / "alerts.json").write_text('{"url": "http://10.0.0.1/a", "kinds": ["service"], "all": ["service"]}')
    (tmp_path / "alerts-state.json").write_text('{"told": {}, "queue": [{"message": {"title": "x"}, "at": 1, "next": 0, "tries": 0}]}')
    w = make(tmp_path)
    assert w.on == ["webhook"] and w.settings()["channels"]["webhook"]["waiting"] == 1
    w.save({"webhook": {"on": True, "url": "http://10.0.0.1/a"}}, ["service"])
    saved = json.loads((tmp_path / "alerts.json").read_text())
    assert saved["url"] == "http://10.0.0.1/a" and saved["kinds"] == ["service"] and os.stat(tmp_path / "alerts.json").st_mode & 0o777 == 0o600


def test_alert_when_dnsmasq_stops(tmp_path, ntfy, monkeypatch):
    """Plus aucun nom ne se résout : l'alerte part quand même, à la dernière adresse connue."""
    w, url = make(tmp_path), ntfy.url.replace("127.0.0.1", "ntfy.exemple.fr")
    answers, real = [[(2, 1, 6, "", ("127.0.0.1", 0))]], W.socket.getaddrinfo

    def lookup(host, *a, **k):
        if host != "ntfy.exemple.fr":
            return real(host, *a, **k)
        if not answers:
            raise W.socket.gaierror("plus de DNS")
        return answers[0]
    monkeypatch.setattr(W.socket, "getaddrinfo", lookup)
    w.save({"ntfy": {"on": True, "url": url, "topic": "maison"}}, W.KINDS)
    assert w.where("ntfy.exemple.fr") == ""
    w._remember()
    answers.clear()
    w = make(tmp_path)
    w.queue = [{"to": "ntfy", "message": w.message([EVENT]), "at": time.time(), "next": 0, "tries": 0}]
    w.flush()
    assert len(ntfy.got) == 1 and not w.errors


# -- secrets -----------------------------------------------------------------------------

def test_secrets_stay_on_the_server(tmp_path, ntfy, smtp):
    app = create_app({"dnsmasq_conf": str(tmp_path / "c"), "conf_dir": "", "hosts": str(tmp_path / "hosts"), "state_dir": str(tmp_path / "state")})
    app.users.create("admin", "motdepasse-essai", "admin")
    c, head = app.test_client(), {"X-Requested-With": "homenetwork"}
    c.post("/api/login", json={"user": "admin", "password": "motdepasse-essai"}, headers=head)
    mail, token = smtp.settings(), {"url": ntfy.url, "topic": "maison", "auth": "token", "secret": TOKEN}
    r = c.post("/api/alerts", json={"channels": {"mail": {"on": True, **mail}, "ntfy": {"on": True, **token}}, "kinds": ["service"]}, headers=head)
    assert r.status_code == 200 and r.json["channels"]["mail"]["secret"] is True
    for path in ("alerts", "setup", "state"):
        text = c.get("/api/" + path).get_data(as_text=True)
        assert TOKEN not in text and "mot de pass" + "\\u00e9" not in text and SECRET not in text
    again = lambda channel, **x: c.post("/api/alerts/test", json={"channel": channel, "settings": {**(mail if channel == "mail" else token), "secret": "", **x}}, headers=head)  # noqa: E731
    assert again("mail").status_code == 200 and again("ntfy").status_code == 200                   # même serveur : le secret gardé sert
    assert len(smtp.got) == 1 and ntfy.got[0][1] == "Bearer " + TOKEN
    for channel, other in (("mail", {"host": "127.0.0.1"}), ("mail", {"security": "none"}), ("mail", {"user": "autre"}), ("ntfy", {"url": "http://10.0.0.66"}), ("ntfy", {"auth": "password", "user": "x"})):
        r = again(channel, **other)
        assert r.status_code == 400 and "Donnez" in r.json["error"], other                          # il ne part pas ailleurs
