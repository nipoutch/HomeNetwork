"""API web et page unique. Toute la logique est dans conf.py et store.py."""
from __future__ import annotations

import base64
import errno
import hashlib
import io
import ipaddress
import json
import os
import re
import secrets
import socket
import threading
import time
import urllib.parse
import zipfile
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone

from flask import Flask, Request, g, jsonify, request, send_from_directory, session
from flask.sessions import SecureCookieSessionInterface
from itsdangerous import BadSignature
from werkzeug.http import parse_cookie

from . import VERSION, conf as C, credits, devices as D, diagnostic, dnsquery, health as H, otp, qr, services as S, setup as G
from .address import Address, cards, links
from .backup import LIMIT, Imports, export
from .dashboard import BASE, Dashboard, host_of, port_of
from .npm import Expired, NeedCode, Npm, Proxies, clean_url
from .package import Package
from .ports import KNOWN, Ports
from .presence import MOST, Presence, neighbours, ping_all
from .security import LIFE, STRANGER, USUAL, Gate, Sessions, printable
from .shell import Shells
from .store import CONFIG, NAME, ConfError, Store
from .system import run
from .update import Updater, read_json
from .users import Users
from .watch import Watch, look, touch
from .lang import T, again, fill, later, log, reason, several, use
from .look import Look, valid

# Seules écritures permises au rôle « lecture ».
READER_POSTS = {"/api/logout", "/api/dns/query", "/api/presence/scan", "/api/me", "/api/me/look", "/api/me/password", "/api/me/others/close", "/api/me/confirm", "/api/me/otp/start", "/api/me/otp/enable", "/api/me/otp/disable", "/api/ports/test"}

# Réservé aux administrateurs, même en lecture.
ADMIN_ONLY = ("/api/users", "/api/update", "/api/ssh", "/api/alerts", "/api/export", "/api/import", "/api/dnsmasq", "/api/setup")

# Adresses servies sans compte. Tout le reste demande une session : une adresse oubliée ici est fermée, pas ouverte.
PAGES, OPEN, GUEST = {"index", "terminal", "static_file"}, {"login", "health", "import_result"}, {"dashboard_get", "dashboard_icon"}

# Ce qui donne un accès durable ou fait sortir des secrets : le mot de passe est redemandé, s'il n'a pas été tapé depuis dix minutes.
# Une session volée, ou un navigateur laissé ouvert, n'y suffit donc pas.
PROOF = {"/api/users", "/api/users/<name>", "/api/users/<name>/delete", "/api/export", "/api/import/run", "/api/me/otp/start"}
PROOF_SSH = {"save", "login", "key", "install", "forget"}      # forget : le mot de passe enregistré partirait à une machine d'identité inconnue

# Domaines qu'un inconnu ne peut pas acheter (voir familiar).
LOCAL = (".local", ".lan", ".home", ".home.arpa", ".internal", ".localdomain", ".intranet")

HERE = os.path.dirname(os.path.abspath(__file__))


class Req(Request):
    """8 Mo suffisent partout, sauf pour un export complet."""

    @property
    def max_content_length(self):
        return LIMIT if self.path == "/api/import/open" and session.get("user") else USUAL


class NeedProof(ConfError):
    """Il faut redonner son mot de passe, ou un code si la double authentification est active."""


class TooMany(ConfError):
    """Trop d'essais de mot de passe."""


class Cookies(SecureCookieSessionInterface):
    """Cookie marqué Secure quand on passe en HTTPS par le reverse proxy."""

    def read(self, app, cookie: str) -> dict:
        """Contenu du cookie de session d'après l'en-tête brut, avant que la requête n'existe pour Flask."""
        jar = parse_cookie(cookie)
        try:
            return dict(self.get_signing_serializer(app).loads(jar.get(NAME) or "", max_age=LIFE))
        except (BadSignature, ValueError, TypeError):
            return {}

    def get_cookie_secure(self, app):
        return request.is_secure or request.headers.get("X-Forwarded-Proto") == "https"


def _secret(path: str) -> str:
    try:
        with open(path, encoding="ascii") as f:
            return f.read().strip()
    except OSError:
        value = secrets.token_hex(32)
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w") as f:
            f.write(value)
        return value


def _host_addresses() -> tuple[list[str], str]:
    """Adresses IPv4 de cette machine et passerelle par défaut."""
    own, gateway = [], ""
    try:
        for itf in json.loads(run(["ip", "-j", "-4", "addr"])[1] or "[]"):
            own += [a["local"] for a in itf.get("addr_info", []) if not a["local"].startswith("127.")]
        for route in json.loads(run(["ip", "-j", "-4", "route", "show", "default"])[1] or "[]"):
            gateway = route.get("gateway", "")
    except (ValueError, KeyError):
        pass
    return own, gateway


def create_app(settings: dict, config: str = CONFIG) -> Flask:
    settings = dict(settings)
    legacy = settings.pop("password", "")
    store = Store(settings)
    s = store.s
    os.chmod(s["state_dir"], 0o700)
    app = Flask(__name__, static_folder=None)
    app.secret_key = _secret(os.path.join(s["state_dir"], "secret"))
    app.session_interface = Cookies()
    # Le cookie part une fois, à la connexion : c'est Sessions qui ferme une session inactive. Renvoyé à chaque réponse, celui d'une réponse en retard remplacerait le nouveau.
    app.config.update(SESSION_COOKIE_NAME=NAME, SESSION_COOKIE_HTTPONLY=True, SESSION_COOKIE_SAMESITE="Strict",
                      PERMANENT_SESSION_LIFETIME=timedelta(seconds=LIFE), SESSION_REFRESH_EACH_REQUEST=False)
    app.request_class = Req
    app.store = store
    server_address = app.address = Address(store)
    style = app.look = Look(s["state_dir"])
    style.settle()
    users = app.users = Users(os.path.join(s["state_dir"], "users.json"), legacy)
    presence = app.presence = Presence(store)
    ports = app.ports = Ports(s["state_dir"])
    presence.after = lambda: recheck() if presence.interval < 60 else watch.glance()      # à une minute ou plus, la surveillance teste déjà les ports plus souvent
    updater = app.updater = Updater(s)
    proxies = app.proxies = Proxies(os.path.join(s["state_dir"], "proxies.json"), s["reverse_name"])
    dashboard = app.dashboard = Dashboard(s["state_dir"])
    shells = app.shells = Shells(s["state_dir"])
    imports = app.imports = Imports(store, config)
    gate = app.gate = Gate()
    sessions = app.sessions = Sessions(os.path.join(s["state_dir"], "sessions.json"))
    package = app.package = Package(store)
    hostname = socket.gethostname()

    # -- sécurité -----------------------------------------------------------

    def account(data) -> dict | None:
        """Compte d'une session, si elle est encore ouverte."""
        user = users.get(data.get("user", ""))
        # L'empreinte change avec le mot de passe : les anciennes sessions tombent alors d'elles-mêmes.
        if not user or data.get("stamp") != user["stamp"]:
            return None
        good = sessions.valid(data["sid"], user["name"]) if "sid" in data else time.time() < sessions.old_until
        return user if good else None

    def allowance(path: str, cookie: str) -> int:
        """Taille permise pour une requête, demandée par le serveur web dès l'en-tête reçu."""
        if not account(app.session_interface.read(app, cookie)):
            return STRANGER
        return LIMIT + STRANGER if path.startswith("/api/import/open") else USUAL

    app.allowance = allowance
    front = {"at": 0.0, "ips": set()}

    def visitor() -> str:
        """Adresse de qui se connecte. Derrière un reverse proxy déclaré ici, celle qu'il annonce ; venant d'ailleurs, l'annonce ne vaut rien."""
        peer, told = request.remote_addr or "", request.headers.get("X-Forwarded-For", "").rpartition(",")[2].strip()
        if not told:
            return peer
        if time.time() - front["at"] > 60:
            try:
                conf, resolve = store.config(live=True), live_names().resolve
                front.update(at=time.time(), ips={resolve(conf.fqdn(p.saved["target"])) for p in proxies.items} | {"127.0.0.1", "::1"})
            except (OSError, ConfError):
                pass
        try:
            return str(ipaddress.ip_address(told)) if peer in front["ips"] else peer
        except ValueError:
            return peer

    def knock(name: str, key) -> str:
        """Compte un essai, et le refuse s'il y en a eu trop. Renvoie l'adresse du visiteur."""
        ip = visitor()
        if wait := gate.enter(ip, key, bool(users.get(name)), sessions.trusts(name, ip)):
            left = T("{0} secondes", round(wait) + 1) if wait < 90 else T("{0} minutes", round(wait / 60) + 1)
            raise TooMany(T("Trop d'essais. Attendez {0}.", left))
        return ip

    def prove_code(name: str, typed) -> None:
        """Vérifie un code à six chiffres, avec le même frein."""
        ip = knock(name, ("code", name))
        if why := users.otp_check(name, typed):
            gate.failed(ip, ("code", name))
            log("Code refusé pour « {0} » depuis {1}", printable(name), ip)
            raise ConfError(why)
        gate.passed(ip, ("code", name))

    def prove(name: str, password) -> dict | None:
        """Vérifie un mot de passe, en freinant les essais répétés. Seul endroit où un mot de passe est comparé."""
        name = str(name or "").strip().lower()[:64]
        ip = knock(name, name)
        if not gate.slots.acquire(timeout=3):
            raise TooMany(T("Trop d'essais en même temps. Réessayez dans quelques secondes."))
        try:
            user = users.check(name, password)
        finally:
            gate.slots.release()
        if user:
            gate.passed(ip, name)
        else:
            gate.failed(ip, name)
            log("Mot de passe refusé pour « {0} » depuis {1}", printable(name), ip)
        return user

    def familiar() -> bool:
        """Le nom demandé par le navigateur mène-t-il vraiment ici ?

        Un site malveillant peut faire pointer son propre nom vers cette adresse (« DNS rebinding ») : le navigateur d'une personne
        du réseau lui lirait alors l'accueil. Une adresse IP, un nom local ou un nom que ce réseau déclare ne lui appartiennent pas.
        """
        try:
            name = (urllib.parse.urlsplit("//" + request.host).hostname or "").rstrip(".")
        except ValueError:
            return False
        try:
            ipaddress.ip_address(name)
            return True
        except ValueError:
            pass
        if "." not in name or name.endswith(LOCAL) or name == hostname.lower():
            return True
        conf = store.config(live=True)
        return bool(conf.domain and name.endswith("." + conf.domain)) or name in {r["name"] for r in C.records(conf)} or any(
            name in h["domains"] for p in proxies.items for h in p.hosts or [])

    def sure() -> bool:
        return sessions.sure(session.get("sid"))

    @app.before_request
    def guard():
        use(request.headers.get("X-Language", ""))
        if request.endpoint in PAGES or not request.path.startswith("/api/") and not request.endpoint:
            return None
        # Un autre site ne peut pas ajouter cet en-tête : protège des requêtes forgées.
        if request.method != "GET" and request.headers.get("X-Requested-With") != NAME:
            return jsonify(error=T("Requête refusée.")), 403
        if request.endpoint in OPEN:
            return None
        user, rule = account(session), request.url_rule.rule if request.url_rule else request.path
        if not user:
            home = dashboard.enabled and familiar()
            # L'accueil se voit sans compte, et lui seul.
            if home and request.method == "GET" and request.endpoint in GUEST:
                g.user = None
                return None
            return jsonify(error=T("Connectez-vous."), login=True, configured=users.any(), home=home), 401
        g.user = user
        if user["role"] != "admin" and (rule.startswith(ADMIN_ONLY) or request.method != "GET" and rule not in READER_POSTS):
            return jsonify(error=T("Votre compte est en lecture seule.")), 403
        if request.method != "GET" and (rule in PROOF or request.endpoint == "ssh_change" and request.view_args["action"] in PROOF_SSH or rule == "/api/me/password" and user["otp"]
                                            or request.endpoint == "update_run" and request.view_args["action"] == "stable") and not sure():
            raise NeedProof(T("Confirmez que c'est bien vous."))
        # HomeNetwork va redémarrer : on ne commence pas une écriture qui serait coupée en route.
        if request.method != "GET" and updater.busy():
            return jsonify(error=T("Mise à jour de HomeNetwork en cours, réessayez dans quelques secondes.")), 409
        return None

    def open_session(user):
        session.clear()
        session.permanent = True
        session["user"], session["stamp"], session["sid"] = user["name"], user["stamp"], sessions.start(user["name"], visitor())

    @app.after_request
    def headers(res):
        res.headers["X-Content-Type-Options"] = "nosniff"
        res.headers["X-Frame-Options"] = "DENY"
        res.headers["Referrer-Policy"] = "no-referrer"
        res.headers["Content-Security-Policy"] = "default-src 'self'; img-src 'self' data:; frame-ancestors 'none'; base-uri 'none'; form-action 'self'"
        res.headers["Cross-Origin-Resource-Policy"] = "same-origin"
        if res.headers.pop("X-Icon", ""):          # image venue d'ailleurs : elle s'affiche, rien de plus
            res.headers["Content-Security-Policy"] = "default-src 'none'; style-src 'unsafe-inline'; sandbox"
            res.headers["Cache-Control"] = "private, max-age=604800"
            return res
        if request.path == "/terminal":            # xterm.js pose ses couleurs dans une balise <style>
            res.headers["Content-Security-Policy"] += "; style-src 'self' 'unsafe-inline'"
        res.headers["Cache-Control"] = "no-store" if request.path.startswith("/api/") else "no-cache"
        return res

    @app.errorhandler(ConfError)
    def conf_error(e):
        if isinstance(e, NeedProof):
            return jsonify(error=str(e), confirm="code" if g.user["otp"] else "password"), 403
        return jsonify(error=str(e), log=getattr(e, "log", "")), 429 if isinstance(e, TooMany) else 400

    @app.errorhandler(OSError)
    def os_error(e):
        if e.errno in (errno.ENOSPC, errno.EDQUOT):
            return jsonify(error=T("Le disque de ce serveur est plein : rien n'a été enregistré. Libérez de la place, puis recommencez.")), 507
        return jsonify(error=T("Accès impossible : {0}.", reason(e))), 500

    @app.errorhandler(500)
    def crash(e):
        return jsonify(error=T("Erreur interne. Le détail est dans « journalctl -u {0} ».", NAME)), 500

    @app.route("/api/login", methods=["POST"])
    def login():
        data = body()
        if not users.any():
            return jsonify(error=T("Aucun compte défini. Lancez « homenetwork passwd » sur le serveur.")), 403
        user = prove(data.get("user"), data.get("password"))
        if not user:
            return jsonify(error=T("Identifiant ou mot de passe incorrect."), wrong=True), 403
        if user["otp"]:
            if not otp.clean(data.get("code")):
                return jsonify(error=T("Donnez le code à six chiffres."), otp=True), 403
            prove_code(user["name"], data["code"])
        users.seen(user["name"])
        sessions.end(session.get("sid"))
        open_session(user)
        log("Connexion de {0} depuis {1}", user['name'], visitor())
        return jsonify(ok=True)

    @app.route("/api/logout", methods=["POST"])
    def logout():
        sessions.end(session.get("sid"))
        session.clear()
        return jsonify(ok=True)

    # -- comptes ----------------------------------------------------------------

    @app.route("/api/me")
    def me():
        return jsonify(**users.sheet(g.user["name"]), others=sessions.others(session.get("sid"), g.user["name"]))

    @app.route("/api/me", methods=["POST"])
    def me_save():
        users.rename(g.user["name"], body().get("label"))
        return jsonify(ok=True)

    @app.route("/api/me/look", methods=["POST"])
    def my_look():
        """Langue et couleurs de ce compte. « everyone » : aussi celles du serveur, si on l'administre."""
        data = body()
        users.look(g.user["name"], valid(data))
        if data.get("everyone") and g.user["role"] == "admin":
            style.save(data)
        return jsonify(ok=True)

    @app.route("/api/me/password", methods=["POST"])
    def my_password():
        data, name = body(), g.user["name"]
        if not prove(name, data.get("current")):
            raise ConfError(T("Le mot de passe actuel est incorrect."))
        if not data.get("password"):
            raise ConfError(T("Indiquez le nouveau mot de passe."))
        users.update(name, password=data["password"])
        sessions.end_others(None, name)
        open_session(users.get(name))        # cette session continue, les autres sont fermées
        log("Mot de passe de {0} changé depuis {1}", name, visitor())
        return jsonify(ok=True)

    @app.route("/api/me/confirm", methods=["POST"])
    def my_confirm():
        """Redonne son mot de passe avant une action sensible (voir PROOF), ou un code si la double authentification est active : il prouve davantage."""
        if g.user["otp"]:
            prove_code(g.user["name"], body().get("code"))
        elif not prove(g.user["name"], body().get("password")):
            raise ConfError(T("Mot de passe incorrect."))
        if not sessions.confirm(session.get("sid")):       # session ouverte avant la 2.2.1 : elle reçoit son numéro
            open_session(g.user)
        return jsonify(ok=True)

    offered: dict[str, tuple[str, float]] = {}      # compte -> secret montré, pas encore confirmé par un code

    @app.route("/api/me/otp/start", methods=["POST"])
    def otp_start():
        """Un secret tout neuf, à montrer au téléphone. Rien n'est actif avant le premier code."""
        name = g.user["name"]
        if g.user["otp"]:
            raise ConfError(T("La double authentification est déjà active. Désactivez-la d'abord pour changer de téléphone."))
        secret = otp.new_secret()
        offered[name] = secret, time.time()
        link = otp.link(secret, name, hostname)
        return jsonify(secret=secret, link=link, qr=qr.matrix(link))

    @app.route("/api/me/otp/enable", methods=["POST"])
    def otp_enable():
        name = g.user["name"]
        secret, at = offered.get(name, ("", 0.0))
        if g.user["otp"] or not secret or time.time() - at > 1800:
            raise ConfError(T("Ce QR code n'est plus valable. Fermez cette fenêtre et recommencez."))
        counter = otp.match(secret, body().get("code"))
        if counter is None:
            # Le bon code d'une autre heure : c'est l'horloge du serveur ou du téléphone qui est fausse.
            far = otp.match(secret, body().get("code"), 360)
            if far is not None:
                gap = round(abs(far - time.time() / otp.STEP) * otp.STEP / 60) or 1
                raise ConfError(T("Ce code est le bon, mais les horloges du téléphone et du serveur ont environ {0} min d'écart. Heure du serveur : {1}. Remettez-les à l'heure, puis réessayez.", gap, time.strftime('%H:%M:%S %Z')))
            raise ConfError(T("Code incorrect. Vérifiez que l'application affiche bien « HomeNetwork », et donnez le code en cours."))
        del offered[name]
        users.otp_set(name, secret, counter)
        sessions.end_others(None, name)
        open_session(users.get(name))        # celle-ci continue ; les autres, ouvertes sans code, sont fermées
        log("Double authentification activée pour {0} depuis {1}", name, visitor())
        return jsonify(ok=True)

    @app.route("/api/me/otp/disable", methods=["POST"])
    def otp_disable():
        name = g.user["name"]
        if g.user["otp"]:
            prove_code(name, body().get("code"))
            users.otp_remove(name)
            sessions.end_others(None, name)
            open_session(users.get(name))
            log("Double authentification désactivée pour {0} depuis {1}", name, visitor())
        return jsonify(ok=True)

    @app.route("/api/me/others/close", methods=["POST"])
    def my_others_close():
        """Ferme les autres sessions de ce compte : un appareil perdu, un navigateur resté ouvert ailleurs."""
        sessions.end_others(session.get("sid"), g.user["name"])
        return jsonify(ok=True)

    @app.route("/api/users")
    def users_list():
        return jsonify(users=users.list())

    @app.route("/api/users", methods=["POST"])
    def users_create():
        data = body()
        users.create(data.get("name"), data.get("password"), data.get("role"))
        log("Compte {0} ({1}) créé par {2}", printable(data.get('name')), printable(data.get('role')), g.user['name'])
        return jsonify(ok=True)

    @app.route("/api/users/<name>", methods=["POST"])
    def users_update(name):
        data = body()
        if name == g.user["name"]:
            raise ConfError(T("Votre propre compte se modifie dans le menu à votre nom, en haut à droite."))
        users.update(name, password=data.get("password"), role=data.get("role"))
        log("Compte {0} modifié par {1}", printable(name), g.user['name'])
        return jsonify(ok=True)

    @app.route("/api/users/<name>/delete", methods=["POST"])
    def users_delete(name):
        if name == g.user["name"]:
            raise ConfError(T("Vous ne pouvez pas supprimer votre propre compte."))
        users.delete(name)
        sessions.end_others(None, name)
        log("Compte {0} supprimé par {1}", printable(name), g.user['name'])
        return jsonify(ok=True)

    def body() -> dict:
        data = request.get_json(silent=True)
        return data if isinstance(data, dict) else {}

    def sent(key: str, kind: type = str) -> list:
        """La liste envoyée sous ce nom. Ce qui n'a pas la forme attendue est écarté."""
        found = body().get(key)
        return [x for x in found if isinstance(x, kind)] if isinstance(found, list) else []

    # -- page et fichiers statiques -----------------------------------------

    def page(name: str) -> str:
        """La page, avec la langue et la couleur par défaut du serveur : elles servent tant que ce navigateur n'a pas les siennes."""
        with open(os.path.join(HERE, "static", name), encoding="utf-8") as f:
            return f.read().replace('<html lang="en" data-couleur="orange">', f'<html lang="{style.lang}" data-couleur="{style.color}">', 1)

    @app.route("/")
    def index():
        return page("index.html")

    @app.route("/terminal")
    def terminal():
        return page("terminal.html")

    @app.route("/static/<path:name>")
    def static_file(name):
        return send_from_directory(os.path.join(HERE, "static"), name)

    # -- état général ---------------------------------------------------------

    def moved() -> dict | None:
        """L'adresse de ce serveur a changé : ce qu'il faut en dire, et ce qui la cite ailleurs que dans dnsmasq."""
        found = server_address.status()
        if found and "old" in found:
            found["proxied"] = sorted({d for p in proxies.items for x in p.hosts or [] if x["host"] == found["old"] for d in x["domains"]})
            found["tiles"] = sorted(t["title"] for t in dashboard.custom.values() if t.get("own") and not t.get("clock") and host_of(t["url"]) == found["old"])
            found["keys"] = bool(shells.keys)
        return found

    def newer() -> dict | None:
        """Nouvelle version de dnsmasq, pour le bandeau et la pastille."""
        found = package.available()
        return {"version": found["version"], "security": found["security"]} if found else None

    @app.route("/api/state")
    def state():
        admin = g.user["role"] == "admin"
        if admin:
            updater.check_daily()
        return jsonify(user={k: g.user[k] for k in ("name", "label", "role", "lang", "color")}, look={"lang": style.lang, "color": style.color}, home=dashboard.enabled, update=updater.available() if admin else "", package=newer() if admin else None, host=hostname, version=VERSION, repo=s["repo"], dnsmasq=package.version, service=store.status(),
                       newcomers=presence.book.newcomers(), address=moved(), setup=guide.status() if admin else "",
                       pending={"labels": store.labels, "files": sorted(store.pending), "conflicts": store.conflicts()})

    @app.route("/api/credits")
    def parts():
        return jsonify(installed=credits.installed(package.version), shipped=credits.shipped())

    # -- configuration guidée ------------------------------------------------------------

    guide = app.guide = G.Setup(s["state_dir"], store.config(live=True), bool(store.history()))
    probing = threading.Lock()

    @app.route("/api/setup")
    def setup_get():
        """De quoi remplir l'assistant : la machine, les réglages déjà là, et l'avancement."""
        conf = store.config()
        resolve = S.Names(conf, *dns_rows(conf)).resolve
        return jsonify(**G.facts(conf), progress=guide.saved, home=dashboard.enabled, hosts=C.read_hosts(conf), alerts=watch.settings(), otp=bool(g.user["otp"]),
                       proxies=[{"id": p.saved["id"], "label": p.saved["label"], "target": p.saved["target"], "ip": resolve(conf.fqdn(p.saved["target"])), "url": p.saved.get("url", ""), "connected": p.connected} for p in proxies.items])

    @app.route("/api/setup", methods=["POST"])
    def setup_progress():
        guide.update(body())
        return jsonify(ok=True)

    @app.route("/api/setup/<step>", methods=["POST"])
    def setup_step(step):
        """Une étape qui règle dnsmasq. Le résultat attend « Appliquer », comme tout autre réglage."""
        work = {"noms": G.names, "dhcp": G.dhcp, "ecoute": G.listen}.get(step)
        if not work:
            raise ConfError(T("Étape inconnue."))
        data = body()
        out = work(store.config(), data)
        store.edit(C.save_settings, out, said=G.said(step, data, out), topic=G.topic_of(step))
        return jsonify(ok=True)

    @app.route("/api/setup/rivals", methods=["POST"])
    def setup_rivals():
        """Un autre serveur DHCP répond-il encore ? Trois secondes, une demande à la fois."""
        if not probing.acquire(blocking=False):
            raise ConfError(T("Une vérification est déjà en cours."))
        try:
            return jsonify(found=G.rivals())
        finally:
            probing.release()

    healthy, health_lock = {"at": 0.0, "dnsmasq": False}, threading.Lock()

    @app.route("/api/health")
    def health():
        """Tout se lit-il correctement ? Interrogé après une mise à jour, et utilisable par un outil de surveillance."""
        with health_lock:                          # ouvert à tous et coûteux : la réponse sert cinq secondes
            if time.time() - healthy["at"] > 5:
                service_list()
                shells.list()
                healthy.update(at=time.time(), dnsmasq=store.status()["active"])
        return jsonify(ok=True, dnsmasq=healthy["dnsmasq"])

    @app.route("/api/address-moved/adapt", methods=["POST"])
    def address_adapt():
        server_address.adapt(str(body().get("old") or ""), str(body().get("new") or ""))
        return jsonify(ok=True)

    @app.route("/api/address-moved/keep", methods=["POST"])
    def address_keep():
        server_address.keep()
        return jsonify(ok=True)

    @app.route("/api/pending")
    def pending():
        return jsonify(labels=store.labels, files=store.changes())

    @app.route("/api/pending/apply", methods=["POST"])
    def apply():
        return jsonify(store.apply(g.user["name"]))

    @app.route("/api/pending/discard", methods=["POST"])
    def discard():
        store.discard()
        return jsonify(ok=True)

    @app.route("/api/service/<action>", methods=["POST"])
    def service(action):
        store.control(action)
        return jsonify(ok=True)

    @app.route("/api/journal")
    def journal():
        # Les requêtes disent qui visite quoi : seul un administrateur les voit, et s'il le demande.
        queries, path = bool(request.args.get("queries")) and g.user["role"] == "admin", store.log_file()
        size = os.path.getsize(path) if path and os.path.exists(path) else 0
        return jsonify(text=store.journal(C.check_int(request.args.get("lines", 300), 1, 5000, T("Le nombre de lignes")), queries), file=path, size=size,
                       hidden=not queries and store.config(live=True).has("log-queries"))

    @app.route("/api/cache")
    def cache():
        """Compteurs internes de dnsmasq, exposés en DNS dans la classe CHAOS."""
        out = {}
        try:
            for key in ("cachesize", "insertions", "evictions", "hits", "misses"):
                res = dnsquery.query(key + ".bind", "TXT", *resolver(), klass=3, timeout=1)
                out[key] = int(res["answers"][0]["value"])
        except (OSError, ValueError, IndexError):
            return jsonify(available=False)
        return jsonify(available=True, **out)

    # -- réseau : baux et réservations ---------------------------------------

    def live_lines() -> set[tuple[str, str]]:
        return {(ln.path, ln.raw) for ln in store.config(live=True).lines}

    def dns_rows(conf) -> tuple[list[dict], dict[str, str]]:
        """Enregistrements déclarés, annotés, et noms donnés par le DHCP {nom: adresse}."""
        live, rows, leases = live_lines(), C.records(conf), store.leases()
        fixed = [x for x in C.reservations(conf) if x["name"]]
        dhcp = {conf.fqdn(x["name"]): x["ip"] for x in fixed} | {conf.fqdn(le["name"]): le["ip"] for le in leases if le["name"] and not le["v6"]}
        C.annotate(conf, rows, set(dhcp) | {conf.fqdn(le["name"]) for le in leases if le["name"]}, reverse_names(conf), s["direct_label"])
        raws = {(ln.path, ln.no + 1): (ln.path, ln.raw) for ln in conf.lines}
        for row in rows:
            row["pending"] = raws[(row["file"], row["line"])] not in live
        for le in leases:
            if le["name"]:
                rows.append({"id": "lease:" + le["ip"], "type": "DHCP", "name": conf.fqdn(le["name"]), "value": le["ip"],
                             "fields": {}, "note": "", "file": "", "line": 0, "readonly": True, "warn": [], "pending": False})
        return rows, {name: ip for name, ip in dhcp.items() if ip}

    def reverse_names(conf, p: Npm | None = None) -> set[str]:
        """Noms DNS, actuels et anciens, d'un reverse proxy ou de tous."""
        return {conf.fqdn(n) for x in ([p] if p else proxies.items) for n in (x.saved["target"], *x.saved["was"])}

    def all_services(conf, rows, dhcp) -> list[dict]:
        return S.build(conf, rows, dhcp, [
            {"id": p.saved["id"], "label": p.saved["label"], "target": conf.fqdn(p.saved["target"]),
             "was": [conf.fqdn(n) for n in p.saved["was"]], "hosts": p.snapshot()} for p in proxies.items], s["direct_label"])

    def dns_context(conf, rows, dhcp, services) -> dict:
        """Ce dont les formulaires ont besoin : domaine et reverse proxies, avec ce qui pointe vers chacun."""
        names, out = S.Names(conf, rows, dhcp), []
        cnames = [x["value"].lower().rstrip(".") for x in rows if x["type"] == "CNAME"]
        for p in proxies.items:
            status, target, lists = p.status(), conf.fqdn(p.saved["target"]), p.lists
            ip, mine = names.resolve(target), [x for x in services if x["proxy"] == p.saved["id"]]
            if g.user["role"] != "admin":
                status = {k: v for k, v in status.items() if k not in ("email", "url")}
                lists = lists and [{**x, "users": [{"username": ""}] * len(x["users"])} for x in lists]        # combien de comptes, pas lesquels
            out.append({
                "id": p.saved["id"], "label": p.saved["label"], "target": target, "ip": ip, **status, "certificates": p.certs, "lists": lists,
                "services": len(mine), "cnames": sum(x in reverse_names(conf, p) for x in cnames),
                "stale": sum(x in reverse_names(conf, p) and x != target for x in cnames),
                # Autres enregistrements qui portent son adresse : ils peuvent suivre quand elle change.
                "others": [x["name"] for x in rows if ip and x["type"] in ("A", "ZONE") and ip in x["value"].split(", ") and x["name"] != target],
                "reservation": next((h["name"] or h["ip"] for h in C.reservations(conf) if ip and h["ip"] == ip), "")})
        return {"domain": conf.domain, "direct": s["direct_label"], "proxies": out}

    def overview() -> tuple[dict, list[dict], list[dict]]:
        conf, live = store.config(), live_lines()
        raws = {ln.id(): (ln.path, ln.raw) for ln in conf.lines}
        hosts, leases = C.reservations(conf), store.leases()
        own, gateway = _host_addresses()
        devices, used = [], set()
        for h in hosts:
            h["pending"] = raws[h["id"]] not in live
            mine = [le for le in leases if not le["v6"] and (le["mac"] in h["macs"] or (
                h["clientid"] and h["clientid"].lower() == le["clientid"]))]
            lease = next((le for le in mine if le["ip"] == h["ip"]), mine[0] if mine else None)
            used |= {le["ip"] for le in mine}
            warn = []
            if lease and h["ip"] and lease["ip"] != h["ip"]:
                warn.append(T("A encore {0} ; prendra {1} au prochain renouvellement de son bail.", lease['ip'], h['ip']))
            squatter = next((le for le in leases if le["ip"] == h["ip"] and le not in mine), None)
            if squatter:
                warn.append(T("{0} est encore louée à {1} : supprimez ce bail pour la libérer.", h['ip'], squatter['name'] or squatter['mac']))
            devices.append({"kind": "ignore" if h["ignore"] else "fixe", "ip": h["ip"] or (lease or {}).get("ip", ""),
                            "name": h["name"] or (lease or {}).get("name", ""), "macs": h["macs"],
                            "reservation": h, "lease": lease, "warn": warn})
        for le in leases:
            if le["ip"] not in used:
                devices.append({"kind": "dynamique", "ip": le["ip"], "name": le["name"], "macs": [le["mac"]] if le["mac"]
                                else [], "reservation": None, "lease": le, "warn": []})
        dns: dict[str, list[str]] = {}
        for r in C.records(conf):
            if r["type"] == "A":
                for ip in r["value"].split(", "):
                    dns.setdefault(ip, []).append(r["name"])
        nets = [{"cidr": str(n["net"]), "pools": n["pools"]} for n in C.networks(conf)]
        options = [C.parse_option(ln) for ln in conf.get("dhcp-option")]
        tags = {o["tag"] for o in options if o.get("tag")} | {t for h in hosts for t in h["sets"]}
        for o in options:
            if o.get("option") in ("3", "option:router") and not o["tag"]:
                gateway = o["value"].split(",")[0]
        rows, dhcp = dns_rows(conf)
        services, reverses = all_services(conf, rows, dhcp), reverse_names(conf)
        short = lambda name: name.removesuffix("." + conf.domain)  # noqa: E731
        names, published, titles = {}, {}, {}
        for ip in {x for h in devices for x in (h["ip"],) if x} | set(dns) | set(presence.hosts):
            known = [x for x in S.at(ip, rows, services, reverses) if x["type"] != "DHCP"]
            names[ip] = [short(x["name"]) for x in known]
            published[ip] = [x["short"] for x in services if ip in x["ips"]]
            # Pour nommer une machine, « photo » vaut mieux que « photo.ip ».
            plain = [short(x["name"]) for x in known if not x["name"].endswith(f".{s['direct_label']}.{conf.domain}")]
            titles[ip] = ", ".join((plain or published[ip] or names[ip])[:3])
        titles[gateway] = titles.get(gateway) or "passerelle"
        now = time.time()
        D.complete(devices, presence.book.all(), presence.hosts, titles, now)
        # Vue avant que la vérification ne soit réduite : elle n'est plus à surveiller.
        devices = [d for d in devices if d["kind"] != "hors DHCP" or d["new"] or presence.watches(d["ip"])]
        for d in devices:
            ip, shown = "" if d["gone"] else d["ip"], d["name"].split(", ")
            d["names"] = [n for n in names.get(ip, []) if n not in shown]
            d["services"] = published.get(ip, [])
        resolve = live_names().resolve
        remote = {ip: x["host"] for x in shells.list() if (ip := resolve(x["host"]))} if g.user["role"] == "admin" else {}
        text = lambda a: str(ipaddress.IPv4Address(a))  # noqa: E731
        views = [{**v, "first": text(v["first"]), "last": text(v["last"]), "edges": [text(a) for a in v["edges"]]} for v in presence.views(conf)]
        net = dict(networks=nets, views=views, ranges=presence.ranges(), devices=devices, dns=dns, own=own, gateway=gateway, ssh=remote, **dns_context(conf, rows, dhcp, services),
                   busy=D.busy(devices, presence.hosts, now), tags=sorted(tags), lease_file=store.lease_file())
        for d in devices:                          # ni bail, ni réservation, ni réponse : on peut l'oublier
            d["forget"] = d["kind"] == "parti" or d["kind"] == "hors DHCP" and not d["gone"] and silent(d["ip"], net)
        return net, rows, services

    def silent(ip: str, net: dict) -> bool:
        """Rien n'y a répondu au dernier passage. Jamais vrai pour ce serveur, la passerelle, un reverse proxy ou une adresse qu'on ne vérifie pas."""
        return bool(presence.last) and presence.watches(ip) and not (presence.hosts.get(ip) or {}).get("up") and ip not in (*net["own"], net["gateway"]) \
            and all(p["ip"] != ip for p in net["proxies"])

    def sheet(ip: str) -> dict:
        """Une adresse : la machine, les noms DNS, les services, et ce qu'on peut en supprimer si plus rien n'y répond."""
        net, rows, services = overview()
        device = next((d for d in net["devices"] if not d["gone"] and ip in (d["ip"], (d["lease"] or {}).get("ip"))), None)
        records, mine = S.at(ip, rows, services, reverse_names(store.config())), [x for x in services if ip in x["ips"]]
        return {"net": net, "device": device, "records": records, "services": mine, "leftovers": S.leftovers(ip, device, records, mine, rows) if silent(ip, net) else None}

    @app.route("/api/network")
    def network():
        return jsonify(overview()[0])

    @app.route("/api/address/<ip>")
    def address(ip):
        """Tout ce qu'on sait d'une adresse : machine, bail, noms DNS, services derrière le reverse proxy."""
        ip = C.check_ip(ip)
        found, ssh = sheet(ip), None
        net, records, mine = found["net"], found["records"], found["services"]
        if g.user["role"] == "admin":
            # Le nom proposé est l'accès direct : contrairement au nom du service, il mène à la machine et non au reverse proxy.
            names, resolve = [x["name"] for x in records if x["type"] == "A"], live_names().resolve
            direct = [n for n in names if n.endswith(f".{s['direct_label']}.{net['domain']}")]
            ssh = {"suggested": next(iter([x["direct_name"] for x in mine if x["direct_id"] and x["ip"] == ip] + direct + names), ip),
                   "names": [*dict.fromkeys([*direct, *names, ip])], "logins": shells.login_list(), "keys": shells.key_list(), "list": [x for x in shells.list() if resolve(x["host"]) == ip]}
        else:
            found["leftovers"] = None
        return jsonify(**found, ip=ip, ssh=ssh, own=ip in net["own"], router=ip == net["gateway"], presence=seen_now(),
                       bell=watch.bells.get(ip, {"machine": False, "ports": []}) if ssh is not None else None, waits=watch.waits if ssh is not None else None, channels=len(watch.on))

    @app.route("/api/address/forget", methods=["POST"])
    def address_forget():
        """Supprime une adresse hors DHCP où rien ne répond, avec ce qui est demandé parmi ses noms DNS, ses services et ses ports surveillés."""
        data = body()
        ip = C.check_ip(str(data.get("ip") or ""), 4)
        rest = sheet(ip)["leftovers"]
        if not rest:
            raise ConfError(T("{0} sert encore, ou répond de nouveau. Rechargez la page.", ip))
        names, wanted = ({str(x).lower() for x in data[k]} if isinstance(data.get(k), list) else set() for k in ("names", "services"))
        ids = [x["id"] for x in rest["names"] if x["name"] in names]
        for x in rest["services"]:
            if x["name"] in wanted:
                if x["npm"]:                       # NPM d'abord : s'il ne répond pas, rien d'autre n'a changé
                    proxies.get(x["proxy"]).remove(x["npm"], x["name"])
                ids += x["ids"]
        if ids:
            store.edit(C.delete_records, list(dict.fromkeys(ids)))
        if data.get("ports"):
            ports.set_host(ip, [])
            watch.trim(ip, [])
        if rest["device"]:
            presence.book.forget(ip, [], declared(), time.time())
        presence.forget(ip)
        watch.forget(ip)
        return jsonify(ok=True)

    @app.route("/api/devices/known", methods=["POST"])
    def devices_known():
        return jsonify(count=presence.book.acknowledge(sent("macs"), time.time()))

    @app.route("/api/devices/forget", methods=["POST"])
    def devices_forget():
        """Oublie des appareils repartis."""
        macs = [D.norm_mac(m) for m in sent("macs")][:50]
        if any(m in macs for x in presence.hosts.values() if x["up"] for m in x["macs"]):
            raise ConfError(T("Cette machine répond encore : elle reviendrait au prochain passage."))
        return jsonify(count=presence.book.forget("", macs, declared(), time.time()))

    def declared() -> set[str]:
        """Cartes réseau que dnsmasq connaît : elles gardent leur place dans le carnet, on n'oublie que leur adresse."""
        return {D.norm_mac(m) for r in C.reservations(store.config(live=True)) for m in r["macs"]} | {D.norm_mac(le["mac"]) for le in store.leases() if le["mac"]}

    def seen_now(only=None) -> dict:
        """Tout ce que l'interface montre d'un état : machines, ports surveillés, pannes. « only » : pour ces adresses seulement, les pannes restant toutes.

        Le bandeau, le plan, la fiche, le menu et la page Notifications se dessinent d'après cette seule réponse. Ils ne peuvent donc pas se contredire.
        """
        now, tested = presence.status(), ports.status()
        faults = {ip: what for ip in followed() if (what := failing(ip))}
        if only is not None:
            now["hosts"], tested = ({ip: x for ip, x in table.items() if ip in only} for table in (now["hosts"], tested))
        return {**now, "ports": tested, "faults": faults, "alerts": ongoing()}

    def followed() -> list[str]:
        """Machines surveillées : celles qui ont une cloche, et celles dont un port est surveillé."""
        return sorted({*ports.hosts, *watch.bells}, key=lambda ip: int(ipaddress.IPv4Address(ip)))

    def failing(ip: str) -> str:
        """Ce qui ne va pas chez une machine surveillée, à la dernière mesure : « machine » si elle est hors ligne, « port », ou rien."""
        x = presence.find(ip)
        return "machine" if x and not x["up"] else "port" if any(r["down"] for r in ports.of(ip)) else ""

    def ongoing() -> list[dict] | None:
        """Les pannes en cours, telles que la surveillance les a confirmées, sauf celles qu'une mesure plus récente dément. None : elle n'a pas encore fait son premier passage."""
        if watch.standing is None:
            return None
        out, mine = [], set(followed())
        for ident, x in watch.standing.items():
            ip, port = x.get("ip", ""), x.get("port", 0)
            last = ports.results.get((ip, port)) if port else None
            if ident.startswith("port:") and (port not in ports.hosts.get(ip, ()) or not last or not last["down"]) \
                    or ident.startswith("machine:") and (ip not in mine or failing(ip) != "machine") or x.get("on") and x["on"] not in ports.hosts:
                continue
            kind = "port" if port else "machine" if ident.startswith("machine:") else x["kind"]
            out.append({"id": ident, "kind": kind, "ip": ip, "port": port, "service": T(KNOWN.get(port, "")), "name": x.get("machine") or x["name"],
                        "state": last["state"] if last else "", "why": again(x["why"]), "for": max(0.0, time.time() - x["since"])})
        return out

    def survey(wanted: set[str] | None = None) -> None:
        """Mesure les ports et les machines surveillés, et range le résultat là où toute l'interface le lit.

        « wanted » : sujets à revérifier, avec toute leur machine. Sinon tout, sauf ce qu'un passage de présence ou un test vient de mesurer.
        """
        mine, now = followed(), time.time()
        presence.keep(mine)
        if wanted is not None:
            mine = [ip for ip in mine if any(x.split(":")[1:2] == [ip] for x in wanted if x.startswith(("port:", "machine:")))]
        if not mine:
            return
        old = lambda x: wanted is not None or not x or now - x["at"] >= 20  # noqa: E731
        ips, doors = [ip for ip in mine if old(presence.find(ip))], lambda ips: {(ip, p) for ip in ips for p in ports.hosts.get(ip, ())}

        def ping() -> tuple[dict, dict] | None:
            """Un ping, puis une demande ARP : un pare-feu peut taire le premier, jamais la seconde. None : ce serveur ne peut faire ni l'un ni l'autre."""
            try:
                found = ping_all(ips) if ips else {}
                rest = [ip for ip in ips if ip not in found]
                return found, neighbours(rest)[0] if rest else {}
            except OSError:
                return None
        with ThreadPoolExecutor(1) as side:        # en même temps : un port ou une machine qui se tait fait attendre quelques secondes
            first = {k for k in doors(mine) if old(ports.results.get(k))}
            heard = side.submit(ping)
            ports.check(only=first)
            found, macs = heard.result() or ({}, {})
        silent = {ip for ip in ips if ip not in found and ip not in macs}
        if anew := doors(silent) - first:          # un port vu ouvert il y a dix secondes ne prouve plus rien
            ports.check(only=anew)
        presence.vouched = presence.vouched - set(ips) | {ip for ip in silent if any(r["state"] in ("open", "closed") for r in ports.of(ip))}
        if heard.result():
            # Un silence ne veut dire « hors ligne » que pour une machine qu'on a déjà vue, ou qu'on a demandé de surveiller elle-même.
            known = {x["ip"] for x in presence.book.all().values()} | {ip for ip, x in watch.bells.items() if x["machine"]}
            presence.note(ips, found, macs, time.time(), known)

    def recheck(ip: str = "", port: int = 0) -> None:
        """Teste des ports à la demande, ou après un passage de présence. Si l'état a changé, la surveillance le confirme tout de suite."""
        ports.check(ip, port)
        watch.glance()

    @app.route("/api/ports")
    def ports_get():
        return jsonify(presets=[{**p, "name": T(p["name"])} for p in ports.presets], known={k: T(v) for k, v in KNOWN.items()})

    @app.route("/api/ports/host", methods=["POST"])
    def ports_host():
        ip = ports.set_host(body().get("ip"), body().get("ports"))
        watch.trim(ip, ports.hosts.get(ip, []))
        recheck(ip)
        watch.wake.set()                           # un port de plus ou de moins à suivre
        return jsonify(seen_now())

    @app.route("/api/ports/test", methods=["POST"])
    def ports_test():
        """Teste maintenant des ports déjà surveillés : tous ceux d'une adresse, ou un seul."""
        ip, port = C.check_ip(str(body().get("ip") or ""), 4), body().get("port")
        recheck(ip, C.check_int(port, 1, 65535, T("Le numéro de port")) if port else 0)
        return jsonify(seen_now())

    @app.route("/api/ports/preset", methods=["POST"])
    def ports_preset():
        data = body()
        return jsonify(id=ports.save_preset(str(data.get("id") or ""), data.get("name"), data.get("ports")))

    @app.route("/api/ports/preset/delete", methods=["POST"])
    def ports_preset_delete():
        ports.delete_preset(str(body().get("id") or ""))
        return jsonify(ok=True)

    @app.route("/api/presence")
    def presence_get():
        """Lu toutes les trois secondes par chaque page ouverte. « only » : les adresses qu'elle montre, si ce n'est pas le plan entier."""
        return jsonify(seen_now(None if "only" not in request.args else set(request.args["only"].split(","))))

    @app.route("/api/presence/scan", methods=["POST"])
    def presence_scan():
        presence.scan()
        threading.Thread(target=recheck, daemon=True).start()              # le résultat suit : l'interface relit toutes les 3 s
        return jsonify(seen_now())

    @app.route("/api/presence/interval", methods=["POST"])
    def presence_interval():
        presence.set_interval(body().get("interval"))
        return jsonify(seen_now())

    @app.route("/api/presence/scope")
    def presence_scope():
        """Adresses surveillées, et de quoi les choisir d'un clic : les réseaux entiers d'un côté, les plages DHCP de l'autre."""
        conf = store.config()
        near = {ipaddress.ip_interface(a).network: c["name"] for c in cards() for a in c["addresses"]}
        nets = {**near, **{n["net"]: near.get(n["net"], "") for n in C.networks(conf)}}
        whole = [{"cidr": str(n), "card": card, "first": str(n[1]), "last": str(n[-2])} for n, card in nets.items() if 4 <= n.num_addresses <= MOST]
        pools = [{"first": a, "last": b} for n in C.networks(conf) for a, b in n["pools"]]
        now = []
        for v in presence.views(conf):
            a, b = v["first"], v["last"]
            now.append({"first": str(ipaddress.IPv4Address(a + (a in v["edges"] and a < b))), "last": str(ipaddress.IPv4Address(b - (b in v["edges"] and a < b)))})
        return jsonify(now=now, whole=whole, pools=pools, most=MOST)

    @app.route("/api/presence/scope", methods=["POST"])
    def presence_scope_save():
        presence.set_scope(body().get("scope"))
        return jsonify(ok=True)

    @app.route("/api/reservations", methods=["POST"])
    def reservation_save():
        data = body()
        store.edit(C.save_reservation, data, data.get("id"))
        macs = data.get("macs", [])          # on ne signale plus comme nouveau un appareil qu'on vient de déclarer
        presence.book.acknowledge(re.split(r"[,\s]+", macs.strip()) if isinstance(macs, str) else macs, time.time())
        return jsonify(ok=True)

    @app.route("/api/reservations/delete", methods=["POST"])
    def reservation_delete():
        def remove(conf, managed, idents):
            edits = C.Edits(conf, managed)
            names = []
            for ident in idents:
                line, _ = conf.resolve_id(ident)
                h = C.parse_host(line)
                names.append(h["name"] or h["ip"] or ", ".join(h["macs"]))
                edits.set(line)
            return edits, T("Bail fixe supprimé : ") + ", ".join(names)
        store.edit(remove, sent("ids"))
        return jsonify(ok=True)

    @app.route("/api/leases/delete", methods=["POST"])
    def leases_delete():
        return jsonify(count=store.delete_leases(sent("ips")))

    # -- DNS ------------------------------------------------------------------

    def resolver() -> tuple[str, int]:
        """Adresse et port où dnsmasq répond, d'après la configuration en service."""
        conf = store.config(live=True)
        port = conf.first("port") or ""
        listen = [a.strip() for ln in conf.get("listen-address") for a in ln.value.split(",")]
        return ("127.0.0.1" if not listen or "127.0.0.1" in listen else listen[0]), int(port) if port.isdecimal() and int(port) < 65536 else 53

    @app.route("/api/dns")
    def dns_list():
        conf = store.config()
        rows, dhcp = dns_rows(conf)
        services = all_services(conf, rows, dhcp)
        context = dns_context(conf, rows, dhcp, services)
        by_cname = {x["cname_id"]: x for x in services if x["cname_id"]}
        for row in rows:
            if row["id"] in by_cname:
                row["service"] = by_cname[row["id"]]
                row["warn"] = row["warn"] + row["service"]["warn"]
        # Noms connus de NPM seulement : montrés ici pour pouvoir les ajouter au DNS.
        for x in services:
            if x["npm"] and not x["cname_id"] and x["local"] and not x["dns"]:
                rows.append({"id": f"npm:{x['name']}", "type": "NPM", "name": x["name"], "value": x["ip"] or x["npm"]["host"], "fields": {},
                             "note": "", "file": x["label"], "line": 0, "readonly": True, "warn": x["warn"], "pending": False, "service": x})
        return jsonify(records=rows, **context)

    @app.route("/api/dns", methods=["POST"])
    def dns_save():
        data = body()
        typ, fields = str(data.get("type", "")), data["fields"] if isinstance(data.get("fields"), dict) else {}
        store.edit(C.save_record, typ, fields, data.get("id"), s["direct_label"])
        return jsonify(ok=True)

    @app.route("/api/dns/delete", methods=["POST"])
    def dns_delete():
        store.edit(C.delete_records, sent("ids"))
        return jsonify(ok=True)

    # -- services et reverse proxies : DNS et Nginx Proxy Manager ensemble ------------

    number = lambda value: C.check_int(value, 1, 2**31, T("L'hôte NPM"))  # noqa: E731

    @app.route("/api/services", methods=["POST"])
    def service_save():
        """Crée ou modifie un service. NPM est écrit tout de suite, le DNS attend « Appliquer »."""
        data, conf = body(), store.config()
        proxy, dns = proxies.get(data.get("proxy")), bool(data.get("dns", True))
        fields = {k: str(data.get(k) or "") for k in ("name", "ip", "note")} | {
            "move": True, "direct": None if data.get("direct") is None else str(data["direct"])}
        name, target = C.check_name(fields["name"]), conf.fqdn(proxy.saved["target"])
        if dns:
            name = name if name.endswith("." + conf.domain) else f"{name}.{conf.domain}"
            # Un service resté sur l'ancien nom du proxy garde sa cible : elle se change pour tous à la fois.
            target = next((v for x in C.records(conf) if x["type"] == "CNAME" and x["name"] == name
                           and (v := x["value"].lower().rstrip(".")) in reverse_names(conf, proxy)), target)
            try:                                   # le DNS est vérifié avant d'écrire quoi que ce soit dans NPM
                C.save_service(conf, store.managed(conf), fields, target, s["direct_label"])
            except C.Unchanged:
                dns = False
        if data.get("npm"):
            if data.get("npm_id"):
                proxy.update(number(data["npm_id"]), data["npm"])
            else:
                proxy.create(name, data["npm"])
        elif not dns:
            raise ConfError(T("Ce service est déjà déclaré."))
        if dns:
            store.edit(C.save_service, fields, target, s["direct_label"])
        return jsonify(ok=True, dns=dns, npm=bool(data.get("npm")))

    @app.route("/api/services/delete", methods=["POST"])
    def service_delete():
        data = body()
        for x in sent("hosts", dict):
            proxies.get(x.get("proxy")).remove(number(x.get("id")), str(data.get("name", "")).lower())
        ids = [x for x in sent("ids") if x]
        if ids:
            store.edit(C.delete_records, ids)
        return jsonify(ok=True)

    # -- tableau de bord -----------------------------------------------------------------

    def service_list(live: bool = False) -> list[dict]:
        conf = store.config(live)
        return all_services(conf, *dns_rows(conf))

    def live_names() -> S.Names:
        """Résolveur d'après la configuration en service, sans interroger le DNS."""
        conf = store.config(live=True)
        return S.Names(conf, *dns_rows(conf))

    def resolve_live(name: str) -> str:
        return live_names().resolve(name)

    # -- surveillance -------------------------------------------------------------------

    def subjects() -> list[dict]:
        """Ce que la surveillance teste : les services affichés, les reverse proxies et dnsmasq."""
        conf = store.config(live=True)
        rows, dhcp = dns_rows(conf)
        services, resolve = all_services(conf, rows, dhcp), S.Names(conf, rows, dhcp).resolve

        def service(url):
            try:
                u = urllib.parse.urlsplit(url)
                ip, _ = resolve(u.hostname), u.port              # un port impossible est refusé ici
            except (ValueError, AttributeError):   # dans NPM, l'adresse est un texte libre. Les autres services se testent quand même
                return lambda: (False, 0, later("son adresse est mal écrite ({0})", url))

            def test():
                good, ms, why = look(url, ip)
                if not good and ip and (here := reach(ip)) is not None:
                    why = later("la machine est en ligne, mais {0}", why) if here else later("la machine est hors ligne")
                return good, ms, why
            return test

        def dnsmasq():
            start = time.perf_counter()
            try:
                dnsquery.query("version.bind", "TXT", *resolver(), klass=3, timeout=3)
                return True, round((time.perf_counter() - start) * 1000), ""
            except (OSError, ValueError, IndexError):
                return False, 0, later("il ne répond pas aux requêtes DNS") if store.active() else later("le service est arrêté")

        out = [{"id": "dnsmasq", "kind": "dnsmasq", "name": "dnsmasq", "test": dnsmasq, "quiet": False, "tail": T("Le réseau n'a plus de DNS ni de DHCP.")}]
        out += health_subjects(conf)
        named = namer(conf, rows)
        for ip in followed():
            bell, mine, name, machine = watch.bells.get(ip, {"machine": False, "ports": []}), ports.hosts.get(ip, []), named(ip), "machine:" + ip
            rung, plain = [p for p in mine if p in bell["ports"]], {"ip": ip, "machine": name}
            # Hors ligne, une machine parle pour ses ports : l'alerte part aussi si seul l'un d'eux a une cloche.
            out.append({"id": machine, "kind": "machine" if bell["machine"] or not rung else "port", "name": name, "ip": ip, "quiet": not bell["machine"] and not rung, "read": True,
                        "test": lambda ip=ip: machine_reading(ip), "say": machine_words(name, mine), "heirs": [f"port:{ip}:{p}" for p in rung], "plain": plain})
            for port in mine:
                out.append({"id": f"port:{ip}:{port}", "kind": "port", "under": machine, "name": port_name(port, name), "ip": ip, "quiet": port not in rung, "read": True,
                            "test": lambda ip=ip, port=port: port_reading(ip, port), "plain": {**plain, "port": port}})
        for p in proxies.items:
            ip, count = resolve(conf.fqdn(p.saved["target"])), sum(x["proxy"] == p.saved["id"] for x in services)
            if ip and count:
                out.append({"id": "proxy:" + p.saved["id"], "kind": "proxy", "name": T("Le reverse proxy {0}", p.saved['label']), "quiet": False,
                            "test": lambda ip=ip: touch(ip), "tail": several(count, T("{0} service passe par lui."), T("{0} services passent par lui."))})
        # Accueil désactivé : ses services ne sont plus testés, sauf si des alertes sont envoyées.
        for t in dashboard.tiles(services)[0] if dashboard.enabled or watch.active else ():
            if t["watched"]:
                ip, port = resolve(host_of(t["direct"])), port_of(t["direct"])
                out.append({"id": "tile:" + t["id"], "kind": "service", "name": t["title"], "url": t["proxy"] or t["direct"], "quiet": t["quiet"] or not minded(t, ip), "test": service(t["direct"]),
                            "same": ["machine:" + ip, f"port:{ip}:{port}"], "plain": {"on": "" if away(t, ip) else ip}})
        return out

    def away(t: dict, ip: str) -> bool:
        """Un site d'ailleurs, ajouté à la main : il n'a pas de machine ici."""
        return t["own"] and not (ip and ipaddress.IPv4Address(ip).is_private)

    def minded(t: dict, ip: str) -> bool:
        """Un service n'est une panne que si un port de sa machine est surveillé : on éteint exprès des machines qui restent déclarées dans NPM. Sa tuile, elle, montre toujours son état."""
        return ip in ports.hosts or away(t, ip)

    def namer(conf, rows: list[dict]):
        """De quoi nommer une machine : « nas (192.168.1.5) », un nom court, et l'adresse qui lève le doute."""
        end, direct, known = "." + conf.domain, "." + s["direct_label"], {}
        for x in rows:
            if x["type"] in ("A", "DHCP"):
                for ip in x["value"].split(", "):
                    known.setdefault(ip, []).append(x["name"].removesuffix(end))
        fixed = {r["ip"]: r["name"] for r in C.reservations(conf) if r["ip"] and r["name"]}          # bail fixe dont l'appareil n'est pas encore venu
        met = {e["ip"]: e["name"] for e in presence.book.all().values() if e["name"]}

        def name(ip: str) -> str:
            mine = known.get(ip, [])
            plain = [n for n in mine if not n.endswith(direct)] or [n.removesuffix(direct) for n in mine]
            found = plain[0] if plain else fixed.get(ip) or met.get(ip, "")
            return f"{found} ({ip})" if found else ip
        return name

    def port_name(port: int, machine: str) -> str:
        kind = T(KNOWN.get(port, ""))
        return T("Le port {0} ({1}) de {2}", port, kind, machine) if kind else T("Le port {0} de {1}", port, machine)

    def port_label(port: int) -> str:
        """« HTTPS (443) », ou « 8123 »."""
        kind = T(KNOWN.get(port, ""))
        return f"{kind} ({port})" if kind else str(port)

    def machine_words(name: str, mine: list[int]):
        """Ce que dit l'alerte d'une machine hors ligne, avec les ports qu'on surveille chez elle."""
        tail = " " + T("Ports surveillés : {0}.", ", ".join(map(port_label, mine))) if mine else ""

        def say(ok: bool, why: str, lasted: str) -> tuple[str, str]:
            if ok:
                return T("{0} est de nouveau en ligne", name), T("{0} est de nouveau en ligne, après {1} hors ligne.", name, lasted)
            return T("{0} est hors ligne", name), (T("{0} est hors ligne depuis {1} : {2}.", name, lasted, why) if lasted else T("{0} est hors ligne : {1}.", name, why)) + tail
        return say

    def reach(ip: str) -> bool | None:
        """Cette machine est-elle en ligne en ce moment ? Un ping, puis une demande ARP : un pare-feu peut taire le premier, jamais la seconde. None : on ne peut pas le dire."""
        x = presence.find(ip)
        if x and time.time() - x["at"] < 90:
            return x["up"]
        try:
            return bool(ping_all([ip]) or neighbours([ip])[0]) or (False if x else None)
        except OSError:
            return None

    def machine_reading(ip: str) -> tuple[bool, int, str]:
        """Dernière mesure d'une machine surveillée, faite par survey()."""
        x = presence.find(ip)
        if not x or time.time() - x["at"] > 180:
            raise H.Unknown
        return x["up"], round(x["ms"] or 0), "" if x["up"] else later("aucune réponse sur le réseau")

    def port_reading(ip: str, port: int) -> tuple[bool, int, str]:
        x, machine = ports.results.get((ip, port)), presence.find(ip)
        if not x:
            raise H.Unknown
        return x["state"] == "open", round(x["ms"] or 0), "" if x["state"] == "open" else later("la machine est en ligne, mais refuse la connexion") if x["state"] == "closed" \
            else later("la machine est en ligne, mais ce port ne répond pas") if machine and machine["up"] else later("aucune réponse")

    rivals = app.rivals = H.Rivals(lambda: G.rivals())

    def health_subjects(conf) -> list[dict]:
        """Ce serveur et son DHCP. Annoncés même si c'était déjà le cas au démarrage : un disque plein ne doit pas passer pour normal."""
        bad = lambda k: (watch.state.get(k) or {}).get("ok") is False  # noqa: E731
        host, own = hostname, {a.split("/")[0] for c in links() for a in c["addresses"]}
        rows = [
            ("disque", lambda: H.disk(["/", s["state_dir"], os.path.dirname(store.lease_file()) or "/"], bad("disque")), T("Disque presque plein"), T("Le disque de {0} est presque plein : {1}."),
             T("Le disque a de nouveau de la place"), T("Le disque de {0} a de nouveau de la place : {1}.")),
            ("memoire", lambda: H.memory(bad("memoire")), T("Mémoire presque pleine"), T("La mémoire de {0} est presque pleine : {1}."), T("La mémoire est de nouveau suffisante"), T("La mémoire de {0} est de nouveau suffisante : {1}.")),
            ("plage", lambda: H.pool(conf, store.leases(), time.time(), bad("plage")), T("Plage DHCP presque pleine"), T("Bientôt plus d'adresse pour un nouvel appareil : {1}."),
             T("La plage DHCP a de nouveau de la place"), T("La plage DHCP a de nouveau de la place : {1}.")),
            ("amont", lambda: H.internet_dns(H.upstream(conf, own)), T("Plus de DNS vers Internet"), T("Les noms d'Internet ne se résolvent plus : {1}. Les noms de la maison marchent encore."),
             T("DNS vers Internet rétabli"), T("Les noms d'Internet se résolvent de nouveau : {1}."))]
        if C.networks(conf) and watch.wants("dhcp"):   # une vraie demande sur le réseau : seulement si quelqu'un veut le savoir, et si ce serveur distribue
            rows.append(("dhcp", rivals.look, T("Un autre serveur DHCP répond"), T("Un autre serveur DHCP est actif sur le réseau : {1}. Des appareils peuvent recevoir de mauvais réglages. Coupez-le, souvent dans la box."),
                         T("Plus d'autre serveur DHCP"), T("L'autre serveur DHCP ne répond plus : {0} est de nouveau le seul.")))
        return [{"id": k, "kind": k, "name": k, "quiet": False, "first": True, "test": test,
                 "say": lambda ok, why, lasted, a=(t1, m1), b=(t2, m2): (b[0], fill(b[1], (host, why))) if ok else (a[0], fill(a[1], (host, why)))} for k, test, t1, m1, t2, m2 in rows]

    def facts() -> dict:
        certs = []
        for p in proxies.items:
            used = {h["certificate_id"] for h in p.hosts or [] if h["enabled"]}
            for c in p.certs:
                try:
                    at = datetime.fromisoformat(str(c["expires"]).replace(" ", "T").replace("Z", "+00:00"))
                except ValueError:
                    continue
                if c["id"] in used:
                    certs.append({"id": f"{p.saved['id']}:{c['id']}", "name": c["name"], "expires": c["expires"],
                                  "at": (at if at.tzinfo else at.replace(tzinfo=timezone.utc)).timestamp()})
        versions, found, ours = [], package.available(), updater.available()
        if found:
            versions.append({"id": "dnsmasq:" + found["version"], "name": "dnsmasq", "title": T("Mise à jour de sécurité de dnsmasq") if found["security"] else T("Nouvelle version de dnsmasq"),
                             "message": T("dnsmasq {0} est disponible. À installer depuis HomeNetwork, page Service.", found['version'])})
        if ours:
            versions.append({"id": "homenetwork:" + ours, "name": "HomeNetwork", "title": T("Nouvelle version de HomeNetwork"), "message": T("HomeNetwork {0} est disponible. À installer depuis sa page Service.", ours)})
        return {"new": presence.book.newcomers(), "certs": certs, "logins": list(gate.alarms), "versions": versions, "boot": H.boot(),
                "clashes": [{"ip": ip, "macs": x["macs"]} for ip, x in presence.hosts.items() if x["up"] and len(x["macs"]) > 1]}

    watch = app.watch = Watch(s["state_dir"], subjects, facts, resolve_live, hostname, survey)

    @app.route("/api/alerts")
    def alerts_get():
        return jsonify(watch.settings())

    @app.route("/api/alerts/page")
    def alerts_page():
        """Tout ce que la page Notifications montre : canaux, choix, machines, ports et services."""
        conf = store.config(live=True)
        rows, _ = dns_rows(conf)
        seen, tested = presence.status()["hosts"], ports.status()
        order, resolve = lambda ip: int(ipaddress.IPv4Address(ip)), live_names().resolve
        devices, named = {ip for ip in {*seen, *(r["ip"] for r in C.reservations(conf) if r["ip"])} if ":" not in ip}, namer(conf, rows)
        shown = sorted({*watch.bells, *tested}, key=order)
        return jsonify(**watch.settings(), presence=seen_now(set(shown)), machines=[{
            "ip": ip, "name": named(ip), "on": watch.bells.get(ip, {}).get("machine", False),
            "ports": [{**p, "on": p["port"] in watch.bells.get(ip, {"ports": ()})["ports"]} for p in tested.get(ip, [])]} for ip in shown],
            others=[{"ip": ip, "name": named(ip)} for ip in sorted(devices - {*watch.bells, *tested}, key=order)],
            services=[{"id": t["id"], "title": t["title"], "on": not t["quiet"], "minded": minded(t, resolve(host_of(t["direct"]))), "ok": (watch.state.get("tile:" + t["id"]) or {}).get("ok")} for t in dashboard.tiles(service_list())[0] if t["watched"]])

    @app.route("/api/alerts/channel", methods=["POST"])
    def alerts_channel():
        """Coupe ou rétablit tout ce qui part par ce canal."""
        watch.save({str(body().get("channel")): {"on": bool(body().get("on"))}})
        return jsonify(watch.settings())

    @app.route("/api/alerts/route", methods=["POST"])
    def alerts_route():
        watch.route(body().get("kind"), body().get("channel"), bool(body().get("on")))
        return jsonify(watch.settings())

    def known_service(ident) -> str:
        if ident not in [t["id"] for t in dashboard.tiles(service_list())[0] if t["watched"]]:
            raise ConfError(T("Ce service n'existe plus. Rechargez la page."))
        return ident

    @app.route("/api/alerts/bell", methods=["POST"])
    def alerts_bell():
        """La cloche d'une machine, d'un de ses ports surveillés, ou d'un service."""
        data, on = body(), bool(body().get("on"))
        if data.get("service"):
            dashboard.silence(known_service(data["service"]), not on)
            return jsonify(ok=True)
        ip, port = C.check_ip(str(data.get("ip") or ""), 4), C.check_int(data["port"], 1, 65535, T("Le numéro de port")) if data.get("port") else 0
        if port and port not in ports.hosts.get(ip, ()):
            raise ConfError(T("Ce port n'est plus surveillé."))
        watch.ring(ip, port, on)
        watch.wake.set()                           # une machine de plus à suivre : sa première mesure n'attend pas la minute suivante
        return jsonify(ok=True, bell=watch.bells.get(ip))

    @app.route("/api/alerts/wait", methods=["POST"])
    def alerts_wait():
        """Délai avant d'annoncer une panne : commun, ou celui d'une machine, d'un de ses ports ou d'un service. « minutes » absent : comme les autres."""
        data, key = body(), ""
        if data.get("service"):
            key = "tile:" + known_service(data["service"])
        elif data.get("ip"):
            ip, port = C.check_ip(str(data["ip"]), 4), C.check_int(data["port"], 1, 65535, T("Le numéro de port")) if data.get("port") else 0
            if port and port not in ports.hosts.get(ip, ()):
                raise ConfError(T("Ce port n'est plus surveillé."))
            key = f"port:{ip}:{port}" if port else "machine:" + ip
        watch.delay(key, data.get("minutes"))
        return jsonify(waits=watch.waits)

    @app.route("/api/alerts", methods=["POST"])
    def alerts_save():
        watch.save(body().get("channels"), body().get("kinds"))
        return jsonify(watch.settings())

    @app.route("/api/alerts/test", methods=["POST"])
    def alerts_test():
        watch.test(body().get("channel"), body().get("settings"))
        return jsonify(ok=True)

    # -- connexions SSH -------------------------------------------------------------------

    @app.route("/api/ssh")
    def ssh_page():
        """Identifiants, machines qui s'en servent, et machines du réseau qu'on pourrait ajouter."""
        conf = store.config(live=True)
        rows, dhcp = dns_rows(conf)
        resolve, end = S.Names(conf, rows, dhcp).resolve, f".{s['direct_label']}.{conf.domain}"
        machines = [{**x, "ip": resolve(x["host"])} for x in shells.list()]
        taken, names = {x["ip"] for x in machines}, {}
        # Un nom par adresse, de préférence l'accès direct (« nas.ip ») ; les autres sont rappelés à côté.
        for name in sorted({r["name"] for r in rows if r["type"] == "A"} | set(dhcp)):
            if ip := resolve(name):
                names.setdefault(ip, []).append(name)
        free = [{"host": min(found, key=lambda n: (not n.endswith(end), n)), "ip": ip, "names": found} for ip, found in names.items()
                if ip not in taken and not ip.startswith("127.")]
        return jsonify(presence=seen_now({x["ip"] for x in [*machines, *free]}), logins=shells.login_list(), keys=shells.key_list(), own=_host_addresses()[0], machines=machines, free=sorted(free, key=lambda x: tuple(int(n) for n in x["ip"].split("."))), domain=conf.domain)

    @app.route("/api/ssh/<action>", methods=["POST"])
    def ssh_change(action):
        data = body()
        host = str(data.get("host") or "").strip().lower()
        if action == "save":
            login = str(data.get("login") or "")
            hosts = [host] if host else [shells.clean_host(h) for h in sent("hosts")]
            resolve = live_names().resolve
            for h in hosts:
                if not resolve(h):
                    raise ConfError(T("« {0} » ne mène à aucune adresse. Choisissez un nom déclaré dans le DNS, ou une adresse IP.", h))
            C.check_int(data.get("port") or 22, 1, 65535, T("Le port SSH"))       # avant de créer l'identifiant
            if login == "new" and hosts:
                login = shells.save_login("", data)
            shells.save(hosts, login, data.get("port"), str(data.get("old") or ""))
        elif action == "login":
            return jsonify(id=shells.save_login(str(data.get("id") or ""), data))
        elif action == "login-delete":
            shells.delete_login(str(data.get("id") or ""))
        elif action == "key":
            return jsonify(id=shells.save_key(str(data.get("id") or ""), data))
        elif action == "key-delete":
            shells.delete_key(str(data.get("id") or ""))
        elif action in ("script", "install"):
            key, user, sources = str(data.get("key") or ""), str(data.get("user") or "").strip(), _host_addresses()[0] if data.get("limit") else []
            if action == "script":
                return jsonify(text=shells.script(key, user, sources))
            return jsonify(job=shells.install(host, resolve_live(host), key, user, sources, g.user["name"]))
        elif action == "delete":
            shells.delete(host)
        elif action == "forget":
            shells.forget(host)
        elif action == "open":
            size = [C.check_int(data.get(k) or n, 2, 1000, T("La taille du terminal")) for k, n in (("cols", 80), ("rows", 24))]
            x = shells.start(host, resolve_live(host), g.user["name"], *size)
            return jsonify(id=x.id, title=x.title)
        else:
            raise ConfError(T("Action inconnue."))
        return jsonify(ok=True)

    @app.route("/api/ssh/install/<ident>")
    def ssh_installed(ident):
        if not (job := shells.jobs.get(ident)):
            raise ConfError(T("Cette installation n'est plus suivie. Rechargez la page."))
        return jsonify({k: job.get(k) for k in ("host", "done", "ok", "text", "lines", "notice")})

    @app.route("/api/ssh/session/<ident>")
    def ssh_read(ident):
        """Affichage du terminal, en octets. Attend jusqu'à 20 secondes qu'il y ait du nouveau."""
        x = shells.get(ident, g.user["name"])
        data, after = x.read(C.check_int(request.args.get("at", 0), 0, 2**62, T("La position")), 20)
        res = app.response_class(data, mimetype="application/octet-stream")
        res.headers.update({"X-Next": str(after), "X-Ended": "1" if x.ended else "", "X-Changed": "1" if x.changed else ""})
        return res

    @app.route("/api/ssh/session/<ident>/<action>", methods=["POST"])
    def ssh_write(ident, action):
        x, data = shells.get(ident, g.user["name"]), body()
        if action == "type":
            x.write(str(data.get("text") or ""))
        elif action == "size":
            x.resize(*[C.check_int(data.get(k), 2, 1000, T("La taille du terminal")) for k in ("cols", "rows")])
        elif action == "close":
            x.close()
        else:
            raise ConfError(T("Action inconnue."))
        return jsonify(ok=True)

    # -- export complet ---------------------------------------------------------------------

    @app.route("/api/export")
    def export_last():
        return jsonify(last=(read_json(os.path.join(s["state_dir"], "export.json")) or {}).get("time", 0))

    @app.route("/api/export", methods=["POST"])
    def export_make():
        name, data, made = export(store, str(body().get("phrase") or ""), config)
        log("Export complet téléchargé par {0}", g.user['name'])
        res = app.response_class(data, mimetype="application/octet-stream")
        res.headers["Content-Disposition"] = f'attachment; filename="{name}"'
        res.headers["X-Left-Out"] = urllib.parse.quote(json.dumps(made["left"]))
        return res

    @app.route("/api/import/open", methods=["POST"])
    def import_open():
        """Ouvre un export : ce qu'il contient, et ce qu'il faut demander avant de l'importer."""
        if "file" not in request.files:
            raise ConfError(T("Choisissez le fichier d'export."))
        return jsonify(imports.open(request.files["file"].read(), str(request.form.get("phrase") or "")))

    @app.route("/api/import/run", methods=["POST"])
    def import_run():
        data = body()
        with store.lock:                     # attend la fin d'une application en cours
            imports.run(str(data.get("id") or ""), bool(data.get("keep")), bool(data.get("cards", True)))
        log("Import d'une configuration complète demandé par {0}", g.user['name'])
        return jsonify(ok=True)

    @app.route("/api/import/result")
    def import_result():
        return jsonify(result=imports.result(str(request.args.get("id") or "")))

    @app.route("/api/dashboard")
    def dashboard_get():
        services = service_list()
        shown, hidden = dashboard.tiles(services)
        for t in shown:
            x = t["watched"] and watch.state.get("tile:" + t["id"]) or {"ok": None, "fails": 0, "ms": 0, "why": ""}
            t["state"] = "" if x["ok"] is None else "down" if not x["ok"] else "lost" if x["fails"] else "up"
            t["why"] = T("Répond en {0} ms", x['ms']) if t["state"] == "up" else (said := again(x["why"]))[:1].upper() + said[1:]
        pages = dashboard.layout(shown)
        dashboard.search(shown)
        if g.user and g.user["role"] == "admin":
            # Terminal SSH de la machine qui fait tourner le service, si une connexion est enregistrée.
            resolve, known = live_names().resolve, {}
            for x in shells.list():
                known.setdefault(resolve(x["host"]), []).append(x)
            direct = {x["name"]: x["direct_name"] for x in services}
            for t in shown:
                found = known.get(resolve(host_of(t["direct"])) or "-", [])
                best = next((x for x in found if x["host"] == direct.get(t["id"])), found[0] if found else None)
                t["ssh"] = best and {"host": best["host"], "user": best["user"]}
        if not g.user:                             # sans compte : le lien affiché, pas l'autre adresse ni les tuiles retirées
            hidden = []
            for p in pages:
                del p["words"]
                for x in p["groups"].values():
                    x["title"] = x["title"] if x["named"] else ""
            for t in shown:
                t["direct" if t["first"] == "proxy" else "proxy"] = ""
                t["why"] = {"up": T("En service"), "lost": T("Un essai raté, vérification en cours"), "down": T("Service en panne")}.get(t["state"], "")
                del t["quiet"]
                t.pop("look", None)
        return jsonify(tiles=shown, hidden=hidden, pages=pages, grid=dashboard.grid, labels=dashboard.labels, working=dashboard.working, linked=any(p.connected for p in proxies.items),
                       problem=next((p.error for p in proxies.items if p.error), "") if g.user else "",
                       reading=any(p.connected and p.hosts is None and not p.error for p in proxies.items))

    @app.route("/api/dashboard/icon/<path:ident>")
    def dashboard_icon(ident):
        try:
            if not g.user and ident in dashboard.hidden and ident not in dashboard.picked():
                raise KeyError(ident)
            data, mime = dashboard.icon(ident)
        except (OSError, KeyError):
            return jsonify(error=T("Pas d'icône.")), 404
        res = app.response_class(data, mimetype=mime)
        res.headers["X-Icon"] = "1"
        return res

    @app.route("/api/dashboard/order", methods=["POST"])
    def dashboard_order():
        data = body()
        dashboard.reorder(sent("ids"), str(data.get("page") or BASE), data.get("groups"))
        return jsonify(ok=True)

    @app.route("/api/dashboard/<action>", methods=["POST"])
    def dashboard_change(action):
        data = body()
        ident, page = str(data.get("id") or ""), str(data.get("page") or BASE)
        if action == "hide":
            dashboard.hide(ident)
        elif action == "show":
            dashboard.show(ident)
        elif action == "tile":
            new, ident = not ident, dashboard.edit(ident, data, {x["name"] for x in service_list()})
            try:
                if isinstance(data.get("icon"), dict):
                    dashboard.choose(ident, data["icon"])
                if new and data.get("pick"):       # tuile ajoutée depuis une page choisie à la main
                    dashboard.pick(page, ident, True)
                    dashboard.only_there(ident)
                if isinstance(data.get("group"), str):
                    dashboard.place(page, ident, data["group"])
            except ConfError:
                if new:                            # icône introuvable : le formulaire reste ouvert, et un second essai ne doit pas donner deux tuiles
                    dashboard.hide(ident)
                raise
        elif action == "group":
            ident = dashboard.save_group(page, ident, data)
        elif action == "group-delete":
            dashboard.delete_group(page, ident)
        elif action == "resize":
            dashboard.resize(page, ident, data.get("width"), data.get("height"))
        elif action == "unpick":
            dashboard.pick(page, ident, False)
        elif action == "page":
            ident = dashboard.save_page(ident, data)
        elif action == "grid":
            dashboard.set_grid(data)
        elif action == "enabled":
            dashboard.enable(bool(data.get("on")))
        elif action == "page-delete":
            dashboard.delete_page(ident)
        else:
            raise ConfError(T("Action inconnue."))
        return jsonify(ok=True, id=ident)

    @app.route("/api/proxies")
    def proxies_get():
        conf = store.config()
        rows, dhcp = dns_rows(conf)
        services = all_services(conf, rows, dhcp)
        return jsonify(services=services, **dns_context(conf, rows, dhcp, services))

    @app.route("/api/proxies", methods=["POST"])
    def proxy_save():
        """Ajoute un reverse proxy ou change ses paramètres. Ce qui pointe vers lui dans le DNS suit, en attente."""
        data, conf = body(), store.config()
        p = proxies.get(data["id"]) if data.get("id") else None
        label = proxies.check_label(data.get("label"), data.get("id") or "")
        target = conf.fqdn(C.check_name(data.get("target"), T("Le nom DNS")))
        if any(x is not p and conf.fqdn(x.saved["target"]) == target for x in proxies.items):
            raise ConfError(T("{0} est déjà le nom d'un autre reverse proxy.", target))
        ip = C.check_ip(data["ip"], 4) if str(data.get("ip") or "").strip() else ""
        rows, dhcp = dns_rows(conf)
        resolve = S.Names(conf, rows, dhcp).resolve
        taken = {conf.fqdn(x.saved["target"]) for x in proxies.items if x is not p}
        olds = [conf.fqdn(p.saved["target"]), *(n for x in p.saved["was"] if (n := conf.fqdn(x)) not in taken)] if p else []
        change = (olds, target, resolve(olds[0] if p else target), ip, resolve(target) if p and target != olds[0] else "", bool(data.get("follow", True)))
        edits, _ = C.retarget(conf, store.managed(conf), *change)
        dns = bool(edits.replace or edits.append)

        url, linked = str(data.get("url") or "").strip(), p is not None and p.connected
        if url and not linked and not data.get("password"):
            raise ConfError(T("Pour relier NPM, indiquez aussi l'e-mail et le mot de passe. Sinon, laissez son adresse vide."))
        if linked and url and not data.get("password") and clean_url(url) != p.saved.get("url") and not sure():
            raise NeedProof(T("Confirmez que c'est bien vous."))                  # le jeton de NPM partirait à cette nouvelle adresse
        item = p or proxies.add(label, target)
        try:
            if data.get("password"):
                item.connect(url, data.get("email"), data["password"], data.get("code"))
            elif url and linked:
                item.set_url(url)
            if dns:
                store.edit(C.retarget, *change)
        except Exception as e:
            if not p:
                proxies.remove(item.saved["id"])
            if isinstance(e, NeedCode):
                return jsonify(error=str(e), code=True), 400
            raise
        if not url and linked:
            item.disconnect()
        # Un ancien nom reste reconnu tant qu'un CNAME l'utilise, en service ou en attente.
        used = {x["value"].lower().rstrip(".") for c in (store.config(), store.config(live=True)) for x in C.records(c) if x["type"] == "CNAME"}
        item.saved.update(label=label, target=target, was=[n for n in olds if n != target and n in used])
        proxies.save()
        return jsonify(ok=True, dns=dns)

    @app.route("/api/proxies/<ident>/delete", methods=["POST"])
    def proxy_delete(ident):
        proxies.remove(ident)
        return jsonify(ok=True)

    @app.route("/api/proxies/<ident>/refresh", methods=["POST"])
    def proxy_refresh(ident):
        p = proxies.get(ident)
        if not p.connected:
            raise ConfError(T("« {0} » n'est pas relié à Nginx Proxy Manager.", p.saved['label']))
        p.refresh()
        if p.error:
            raise ConfError(p.error)
        return jsonify(count=len(p.hosts or []))

    @app.route("/api/proxies/<ident>/move", methods=["POST"])
    def proxy_move(ident):
        """Fait passer des services par un autre reverse proxy. L'ancien garde ses hôtes, pour pouvoir revenir."""
        data, conf = body(), store.config()
        source, dest = proxies.get(ident), proxies.get(data.get("to"))
        rows, dhcp = dns_rows(conf)
        resolve, target = S.Names(conf, rows, dhcp).resolve, conf.fqdn(dest.saved["target"])
        wanted = set(sent("names"))
        chosen = [x for x in all_services(conf, rows, dhcp) if x["proxy"] == source.saved["id"] and x["cname_id"] and x["name"] in wanted]
        if source is dest or not chosen:
            raise ConfError(T("Choisissez au moins un service et un autre reverse proxy."))
        if not resolve(target):
            raise ConfError(T("{0} n'a pas d'adresse : complétez d'abord les paramètres de « {1} ».", target, dest.saved['label']))
        skipped, copied = {}, 0
        if data.get("copy"):
            dest.refresh()
            if dest.error or dest.hosts is None:
                raise ConfError(dest.error or T("« {0} » n'est pas relié à Nginx Proxy Manager.", dest.saved['label']))
            there = {d for h in dest.hosts for d in h["domains"]}
            groups: dict[int, tuple[dict, list[str]]] = {}
            for x in chosen:
                if x["npm"] and x["name"] not in there:
                    groups.setdefault(x["npm"]["id"], (x["npm"], []))[1].append(x["name"])
            for host, names in groups.values():
                try:
                    if not resolve(host["host"]):
                        raise ConfError(T("vise « {0} », un nom que seul « {1} » connaît", host['host'], source.saved['label']))
                    dest.copy(source, host["id"], names)
                    copied += len(names)
                except Expired:
                    raise
                except ConfError as e:
                    skipped.update(dict.fromkeys(names, str(e)))
            dest.refresh()
        ids = [x["cname_id"] for x in chosen if x["name"] not in skipped]
        if ids:
            store.edit(C.repoint, ids, target)
        return jsonify(moved=len(ids), copied=copied, skipped=[{"name": n, "why": why} for n, why in skipped.items()])

    @app.route("/api/proxies/<ident>/lists", methods=["POST"])
    def list_save(ident):
        data = body()
        proxies.get(ident).save_list(number(data["id"]) if data.get("id") else None, data)
        return jsonify(ok=True)

    @app.route("/api/proxies/<ident>/lists/<int:item>/delete", methods=["POST"])
    def list_delete(ident, item):
        proxies.get(ident).drop_list(item)
        return jsonify(ok=True)

    @app.route("/api/proxies/<ident>/hosts/<int:host>/<action>", methods=["POST"])
    def proxy_toggle(ident, host, action):
        if action not in ("enable", "disable"):
            raise ConfError(T("Action inconnue."))
        proxies.get(ident).enable(host, action == "enable")
        return jsonify(ok=True)

    @app.route("/api/dns/query", methods=["POST"])
    def dns_query():
        data = body()
        name, typ = str(data.get("name", "")).strip(), str(data.get("type", "A"))
        if typ not in dnsquery.TYPES:
            raise ConfError(T("Type de requête inconnu."))
        try:
            name, typ = ipaddress.ip_address(name).reverse_pointer, "PTR"
        except ValueError:
            pass
        server, port = resolver()
        start = time.perf_counter()
        try:
            res = dnsquery.query(name, typ, server, port)
        except socket.timeout:
            raise ConfError(T("dnsmasq n'a pas répondu en 3 secondes."))
        except OSError as e:
            raise ConfError(T("dnsmasq ne répond pas sur {0}:{1} ({2}).", server, port, reason(e)))
        except (ValueError, UnicodeError):
            raise ConfError(T("« {0} » n'est pas un nom DNS valide.", name))
        ms = round((time.perf_counter() - start) * 1000, 1)
        why, others = "", []
        if typ in ("A", "AAAA", "CNAME"):
            live = store.config(live=True)
            rows, dhcp = dns_rows(store.config())
            why = diagnostic.explain(name, bool(res["answers"]), live, store.config(), set(dhcp))
            # Un appareil peut demander à un autre serveur que dnsmasq : on compare avec ceux que donne le DHCP.
            mine = sorted(a["value"] for a in res["answers"] if a["type"] == typ)
            if res["answers"] and typ != "CNAME":
                labels = {ip: x["name"] for x in rows if x["type"] == "A" for ip in x["value"].split(", ")}
                others = [{**o, "name": labels.get(o["server"], ""), "same": o["values"] == mine}
                          for o in diagnostic.ask_all(name, typ, diagnostic.dns_servers(live, _host_addresses()[0]))]
        return jsonify(name=name, type=typ, ms=ms, why=why, others=others, **res)

    # -- dossier de diagnostic --------------------------------------------------------

    @app.route("/api/diagnostic", methods=["POST"])
    def diagnostic_collect():
        """Fichiers à transmettre : leur texte, pour les relire avant, et le même contenu en ZIP."""
        conf = store.config()
        rows, dhcp = dns_rows(conf)
        files = diagnostic.collect(store, presence, proxies, watch, ports, s, resolver(), rows, all_services(conf, rows, dhcp), dhcp, body())
        name, data = time.strftime("homenetwork-diagnostic-%Y%m%d-%H%M"), io.BytesIO()
        with zipfile.ZipFile(data, "w", zipfile.ZIP_DEFLATED) as z:
            for path, text in files.items():
                z.writestr(f"{name}/{path}", text)
        return jsonify(name=name, files=[{"name": k, "text": v} for k, v in files.items()], zip=base64.b64encode(data.getvalue()).decode())

    # -- réglages ---------------------------------------------------------------

    @app.route("/api/settings")
    def settings_get():
        conf = store.config()
        return jsonify(**C.read_settings(conf), hosts=C.read_hosts(conf), cards=links())

    @app.route("/api/settings/hosts", methods=["POST"])
    def settings_hosts():
        """Lire ou non /etc/hosts. Sans lui, ses noms passent dans la configuration de dnsmasq."""
        if body().get("used"):
            store.edit(C.save_settings, {"flags": {"no-hosts": False}})
        else:
            store.edit(C.adopt_hosts)
        return jsonify(ok=True)

    @app.route("/api/settings", methods=["POST"])
    def settings_save():
        store.edit(C.save_settings, body())
        return jsonify(ok=True)

    # -- fichiers ---------------------------------------------------------------

    @app.route("/api/files")
    def files():
        conf = store.config()
        return jsonify(files=[{"path": p, "role": r, "pending": p in store.pending,
                               "active": sum(1 for ln in conf.lines if ln.path == p)} for p, r in conf.files.items()])

    @app.route("/api/file")
    def file_get():
        conf, path = store.config(), request.args.get("path", "")
        if path not in conf.files:
            raise ConfError(T("Ce fichier ne fait pas partie de la configuration de dnsmasq."))
        if C.CRITICAL.match(os.path.realpath(path)):        # « addn-hosts=/etc/shadow » : dnsmasq le lirait, l'interface ne le montre pas
            raise ConfError(T("Ce fichier appartient au système : il ne se lit pas depuis l'interface."))
        text = conf.text(path) or ""
        return jsonify(path=path, text=text, sha=hashlib.sha1(text.encode("utf-8", "surrogateescape")).hexdigest())

    @app.route("/api/file", methods=["POST"])
    def file_save():
        data = body()
        path, text = str(data.get("path", "")), str(data.get("text", ""))
        with store.lock:
            conf = store.config()
            if path not in conf.files:
                raise ConfError(T("Ce fichier ne fait pas partie de la configuration de dnsmasq."))
            current = conf.text(path) or ""
            if hashlib.sha1(current.encode("utf-8", "surrogateescape")).hexdigest() != data.get("sha"):
                raise ConfError(T("Ce fichier a changé entre-temps. Rechargez-le avant d'enregistrer."))
            # Les navigateurs normalisent les fins de ligne : on garde celles du fichier.
            if "\r\n" in current:
                text = re.sub(r"\r?\n", "\r\n", text)
            store.stage({path: text}, T("Édition de {0}", path))
        return jsonify(ok=True)

    # -- version de dnsmasq --------------------------------------------------------------

    @app.route("/api/dnsmasq")
    def package_status():
        return jsonify(package.status())

    @app.route("/api/dnsmasq/<action>", methods=["POST"])
    def package_run(action):
        """Recherche ou mise à jour, en arrière-plan : la page relit l'état jusqu'à la fin."""
        if action == "check":
            package.launch(package.check)
        elif action == "update":
            package.launch(package.update, g.user["name"])
        else:
            raise ConfError(T("Action inconnue."))
        return jsonify(package.status())

    # -- mise à jour de HomeNetwork ----------------------------------------------------

    @app.route("/api/update")
    def update_status():
        return jsonify(updater.status())

    @app.route("/api/update/check", methods=["POST"])
    def update_check():
        updater.check()
        return jsonify(updater.status())

    @app.route("/api/update/channel", methods=["POST"])
    def update_channel():
        updater.choose(body().get("channel"))
        return jsonify(updater.status())

    @app.route("/api/update/<action>", methods=["POST"])
    def update_run(action):
        run = {"install": updater.install, "rollback": updater.rollback, "stable": updater.back_to_stable}.get(action)
        if not run:
            raise ConfError(T("Action inconnue."))
        with store.lock:                     # attend la fin d'une application en cours
            return jsonify(version=run())

    # -- historique ---------------------------------------------------------------

    @app.route("/api/history")
    def history():
        return jsonify(versions=store.history())

    @app.route("/api/history/<ident>/restore", methods=["POST"])
    def restore(ident):
        store.restore(ident)
        return jsonify(ok=True)

    return app
