"""Double authentification : norme, QR code, connexion en deux temps, freins, réinitialisation depuis le serveur."""
import hashlib
import json
import os
import re
import subprocess
import sys
import time

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from homenetwork import otp, qr, security  # noqa: E402
from homenetwork.security import FREE, MEMORY  # noqa: E402
from test_security import GOOD, HEAD, app, clock, login, session_of  # noqa: E402,F401

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def test_standard():
    """Valeurs données par la RFC 6238, réduites à six chiffres."""
    secret = "GEZDGNBVGY3TQOJQGEZDGNBVGY3TQOJQ"
    assert {t: otp.code(secret, t // 30) for t in (59, 1111111109, 1111111111, 1234567890, 2000000000, 20000000000)} == {
        59: "287082", 1111111109: "081804", 1111111111: "050471", 1234567890: "005924", 2000000000: "279037", 20000000000: "353130"}
    assert len(otp.new_secret()) == 32 and otp.new_secret() != otp.new_secret()


def test_qr_code():
    """Empreintes de la bibliothèque « qrcode », une par version, masque compris."""
    known = {14: "f45a4d73c34279a2", 26: "f11727e9f08b88b1", 42: "238372df470d7f6b", 62: "c0f9d4589cec0237", 84: "b44e7151b2bb485f", 106: "d58d6e62f596e7b1", 122: "002b3ac613508d72", 152: "862755c464f401b6", 180: "3f5ef3a6a9e70a8e", 213: "151a89ec3b9b754a"}
    for size, digest in known.items():
        text = ("otpauth://totp/HomeNetwork:" * 10)[:size]
        assert hashlib.sha256("\n".join(qr.matrix(text)).encode()).hexdigest()[:16] == digest, size
    with pytest.raises(ValueError):
        qr.matrix("x" * 214)
    qr.matrix(otp.link(otp.new_secret(), "x" * 32, "machine-au-nom-tres-long." * 8))                # le plus long possible tient


def post(c, path, **data):
    return c.post("/api/" + path, json=data, headers=HEAD)


def activate(c, clock):
    """Active la double authentification et renvoie de quoi calculer le code en cours, jamais le même deux fois."""
    x = post(c, "me/otp/start").json
    assert x["secret"] in x["link"] and post(c, "me/otp/enable", code=otp.code(x["secret"], int(time.time()) // 30)).status_code == 200

    def code():
        clock.skip(30)
        return otp.code(x["secret"], int(time.time()) // 30)
    return code


def enter(c, user="admin", password=GOOD, code=None, ip="10.0.0.9"):
    return c.post("/api/login", json={"user": user, "password": password, **({"code": code} if code else {})}, headers=HEAD, environ_base={"REMOTE_ADDR": ip})


def test_login_in_two_steps(app, clock):  # noqa: F811
    here, there = session_of(app), session_of(app, ip="10.0.0.10")
    assert here.get("/api/me").json["otp"] == 0
    code = activate(here, clock)
    assert here.get("/api/me").json["otp"] and there.get("/api/me").status_code == 401                # l'autre session, ouverte sans code, est fermée
    assert {u["name"]: u["otp"] for u in here.get("/api/users").json["users"]} == {"admin": True, "invite": False}
    c = app.test_client()
    first = enter(c)
    assert first.status_code == 403 and first.json["otp"] and c.get("/api/me").status_code == 401 and "Set-Cookie" not in first.headers
    wrong = enter(c, password="faux", code=code())                                                    # mauvais mot de passe : rien ne dit qu'il y a un code
    assert wrong.status_code == 403 and "otp" not in wrong.json and "Identifiant" in wrong.json["error"]
    now = code()
    assert enter(c, code=f" {now[:3]} {now[3:]} ").status_code == 200 and c.get("/api/me").status_code == 200
    assert "déjà servi" in enter(app.test_client(), code=now).json["error"]                           # lu par-dessus l'épaule, il ne sert plus
    clock.skip(29)
    late = otp.code(json.load(open(app.users.path))["admin"]["otp"]["secret"], int(time.time()) // 30 - 2)
    for bad in (late, "12345", "1234567", "abcdef", "²²²²²²"):
        assert enter(app.test_client(), code=bad, ip="10.0.0.77" if bad != late else "10.0.0.78").json["error"] == "Code incorrect."
    assert login(app.test_client(), "invite").status_code == 200                                      # les autres comptes ne changent pas


def test_code_cannot_be_guessed(app, clock):  # noqa: F811
    """Avec le bon mot de passe, il reste à trouver un nombre parmi un million."""
    code = activate(session_of(app), clock)
    c = app.test_client()
    codes = [enter(c, code=f"{i:06d}", ip="10.0.0.66").status_code for i in range(12)]
    assert codes.count(400) <= FREE and set(codes[FREE:]) == {429}
    # Redonner le bon mot de passe, ou se connecter avec un autre compte, ne remet pas ces essais à zéro.
    clock.skip(31)
    enter(c, ip="10.0.0.66")
    login(c, "invite", ip="10.0.0.66")
    assert [enter(c, code="000000", ip="10.0.0.66").status_code for _ in range(2)] == [400, 429]
    # Ni changer d'adresse à chaque essai.
    clock.skip(2 * MEMORY)
    many = [enter(c, code=f"{i:06d}", ip=f"10.0.7.{i}").status_code for i in range(60)]
    assert many.count(400) == 1                                                                       # les refus d'avant comptent toujours
    assert enter(app.test_client(), code=code(), ip="10.0.0.9").status_code == 200                    # le vrai propriétaire, chez lui, entre toujours
    tries = 0
    for i in range(86400 // 20):                                                                      # une journée d'attaque, d'une adresse nouvelle à chaque fois
        tries += app.gate.enter(f"10.1.{i // 250}.{i % 250 + 1}", ("code", "admin"), True, False) == 0
        clock.skip(20)
    assert tries < 120, tries                                                                         # trois codes bons sur un million : moins d'une chance sur trois mille
    tries = 0
    for i in range(86400 // 20):                                                                      # la même, depuis l'adresse habituelle du propriétaire
        tries += app.gate.enter("10.0.0.9", ("code", "admin"), True, True) == 0
        clock.skip(20)
    assert tries < 120, tries
    said = [x for x in app.gate.alarms if x["code"]]
    assert said and said[0]["ip"] == "10.0.0.66" and said[0]["fails"] == 3 and said[0]["name"] == "admin"
    (told,) = app.watch.events([], {"new": [], "certs": [], "logins": said[:1]}, time.time())
    assert "connaît le mot de passe" in told["message"]


def test_right_code_after_mistakes(app, clock):  # noqa: F811
    code = activate(session_of(app), clock)
    c = app.test_client()
    for i in range(FREE + 2):
        while enter(c, code="000000", ip="10.0.0.70").status_code == 429:
            clock.skip(10)
    while (res := enter(c, code=code(), ip="10.0.0.70")).status_code == 429:
        clock.skip(10)
    assert res.status_code == 200, res.json


def test_names_that_look_like_codes(app, clock):  # noqa: F811
    """Un nom de compte tapé par un inconnu ne doit pas toucher les compteurs des codes d'un autre."""
    code = activate(session_of(app), clock)
    for i in range(40):
        for name in ("admin (code)", "code", "('code', 'admin')", "\0code admin"):
            enter(app.test_client(), user=name, password="x", ip=f"10.8.{i}.1")
    assert enter(app.test_client(), code=code(), ip="10.9.0.1").status_code == 200


def test_sensitive_actions_ask_for_a_code(app, clock):  # noqa: F811
    c = session_of(app)
    code = activate(c, clock)
    clock.skip(security.SURE + 1)
    new = {"name": "complice", "password": GOOD, "role": "admin"}
    assert post(c, "users", **new).json["confirm"] == "code"
    assert post(c, "me/password", current=GOOD, password="un-autre-bon-mot").json["confirm"] == "code"
    assert "incorrect" in post(c, "me/confirm", password=GOOD).json["error"]                           # le mot de passe ne suffit plus
    assert post(c, "me/confirm", code=code()).status_code == 200 and post(c, "users", **new).status_code == 200
    assert post(session_of(app, "invite"), "users", **new).status_code == 403


def test_stolen_session(app, clock):  # noqa: F811
    """Une session volée ne peut ni activer la double authentification à la place du propriétaire, ni la retirer."""
    c = session_of(app)
    clock.skip(security.SURE + 1)
    assert post(c, "me/otp/start").json["confirm"] == "password"
    assert post(c, "me/otp/enable", code="123456").status_code == 400 and not app.users.get("admin")["otp"]
    post(c, "me/confirm", password=GOOD)
    code = activate(c, clock)
    assert "déjà active" in post(c, "me/otp/start").json["error"]
    assert post(c, "me/otp/disable").status_code == post(c, "me/otp/disable", code="000000").status_code == 400 and app.users.get("admin")["otp"]
    assert post(c, "me/otp/disable", code=code()).status_code == 200 and not app.users.get("admin")["otp"]
    assert c.get("/api/me").status_code == 200 and login(app.test_client()).status_code == 200


def test_activation_needs_a_working_code(app, clock):  # noqa: F811
    c = session_of(app, "invite")                                                                     # ouvert aussi aux comptes en lecture seule
    x = post(c, "me/otp/start").json
    assert "Code incorrect" in post(c, "me/otp/enable", code="").json["error"]
    far = post(c, "me/otp/enable", code=otp.code(x["secret"], int(time.time()) // 30 + 20)).json["error"]
    assert "10 min d'écart" in far and not app.users.get("invite")["otp"]
    again = post(c, "me/otp/start").json                                                              # un nouveau QR code remplace le précédent
    assert again["secret"] != x["secret"] and post(c, "me/otp/enable", code=otp.code(x["secret"], int(time.time()) // 30)).status_code == 400
    clock.skip(1801)
    assert "plus valable" in post(c, "me/otp/enable", code=otp.code(again["secret"], int(time.time()) // 30)).json["error"]


def command(app, *args, say=""):  # noqa: F811
    path = os.path.join(os.path.dirname(app.users.path), "reglages.json")
    with open(path, "w") as f:
        json.dump({"state_dir": os.path.dirname(app.users.path)}, f)
    p = subprocess.run([sys.executable, "-m", "homenetwork", *args, "--config", path], cwd=ROOT, input=say, capture_output=True, text=True)
    return p.returncode, p.stdout + p.stderr


def test_reset_from_the_server(app, clock):  # noqa: F811
    c = session_of(app)
    activate(c, clock)
    before = json.load(open(app.users.path))
    code, said = command(app, "otp-reset", "personne")
    assert code == 1 and "admin, invite" in said and json.load(open(app.users.path)) == before
    code, said = command(app, "otp-reset", "invite")
    assert code == 0 and "is not on" in said                                                         # un serveur neuf parle anglais
    app.look.save({"lang": "fr"})
    code, said = command(app, "passwd", say="un-autre-bon-mot\n")                                     # changer le mot de passe ne retire pas le code
    assert code == 0 and "otp-reset admin" in said and app.users.get("admin")["otp"]
    code, said = command(app, "otp-reset")                                                           # « admin » par défaut
    assert code == 0 and "retirée pour « admin »" in said
    assert c.get("/api/me").status_code == 401                                                       # le téléphone perdu avait peut-être une session ouverte
    assert login(app.test_client(), password="un-autre-bon-mot").status_code == 200
    after = json.load(open(app.users.path))
    assert "otp" not in after["admin"] and after["invite"] == before["invite"] and oct(os.stat(app.users.path).st_mode)[-3:] == "600"


def test_secret_stays_on_the_server(app, clock, capfd):  # noqa: F811
    c = session_of(app)
    activate(c, clock)
    secret = json.load(open(app.users.path))["admin"]["otp"]["secret"]
    for path in ("me", "users", "state", "alerts"):
        assert secret not in c.get("/api/" + path).get_data(as_text=True)
    assert secret not in capfd.readouterr().out
    assert re.fullmatch("[A-Z2-7]{32}", secret)
