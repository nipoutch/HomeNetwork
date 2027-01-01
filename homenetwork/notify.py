"""Par où partent les alertes : un webhook (n8n…), un serveur ntfy, un serveur de messagerie. watch.py dit quoi annoncer, ce module l'envoie.

Chaque canal a trois fonctions : clean() contrôle les réglages reçus de l'interface, send() envoie ou lève ConfError avec une explication,
shown() donne ce que l'interface a le droit de voir, sans les secrets.

Un secret enregistré ne ressort jamais du serveur, et ne suit pas un changement de destinataire : il faut alors le redonner. Sinon, une
session volée suffirait à se le faire envoyer. Il est écrit en clair dans alerts.json, lisible par root seulement : il faut bien le présenter.

Les certificats sont toujours vérifiés, et un chiffrement demandé mais absent arrête l'envoi : jamais de repli en clair.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import http.client
import json
import re
import smtplib
import socket
import ssl
import urllib.parse
from email.message import EmailMessage
from email.utils import formataddr, formatdate, make_msgid

from . import VERSION
from .conf import ConfError
from .lang import T

WAIT = 15
SECURITY = {"tls": 465, "starttls": 587, "none": 25}          # et le port habituel
ADDRESS = re.compile(r"[A-Za-z0-9.!#$%&'*+/=?^_`{|}~-]{1,64}@[A-Za-z0-9](?:[A-Za-z0-9.-]{0,250}[A-Za-z0-9])?")
MOST = 10                      # destinataires


def request(url: str, ip: str = "", data: bytes | None = None, timeout: float = WAIT, check: bool = False, headers: dict | None = None) -> tuple[int, bytes]:
    """(code HTTP, début de la réponse), sans suivre les redirections.

    « ip » évite de passer par le DNS : la surveillance doit marcher quand dnsmasq est arrêté.
    """
    u = urllib.parse.urlsplit(url)
    if u.scheme == "https":
        context = ssl.create_default_context()
        if not check:                              # certificat maison : seule compte la réponse, on n'envoie rien
            context.check_hostname, context.verify_mode = False, ssl.CERT_NONE
        conn = http.client.HTTPSConnection(u.hostname, u.port, timeout=timeout, context=context)
    else:
        conn = http.client.HTTPConnection(u.hostname, u.port, timeout=timeout)
    if ip:
        conn._create_connection = lambda address, *rest, **more: socket.create_connection((ip, address[1]), *rest, **more)
    try:
        conn.request("GET" if data is None else "POST", (u.path or "/") + (f"?{u.query}" if u.query else ""), data, {
            "User-Agent": f"HomeNetwork/{VERSION}", "Accept": "*/*", "Connection": "close",
            **({"Content-Type": "application/json"} if data is not None else {}), **(headers or {})})
        res = conn.getresponse()
        return res.status, res.read(2000) if data is not None else b""
    finally:
        conn.close()


def _post(url: str, ip: str, data: dict, headers: dict | None = None) -> tuple[int, bytes]:
    """request(), avec les pannes de connexion expliquées."""
    host = urllib.parse.urlsplit(url).hostname
    try:
        return request(url, ip, json.dumps(data, ensure_ascii=False).encode(), check=True, headers=headers)
    except ssl.SSLCertVerificationError:
        raise ConfError(T("Le certificat de {0} n'est pas reconnu. Utilisez l'adresse directe du service, en http.", host)) from None
    except (OSError, http.client.HTTPException) as e:
        raise ConfError(T("{0} est injoignable ({1}).", host, getattr(e, 'strerror', None) or e or type(e).__name__)) from None


def _answer(host: str, status: int) -> None:
    """Explique une réponse HTTP qui n'est pas un succès."""
    if not 200 <= status < 300:
        raise ConfError(T("{0} a répondu une erreur {1}.", host, status) if status >= 400 else T("{0} redirige ailleurs : indiquez l'adresse finale.", host))


def _web(url: str) -> bool:
    try:
        u = urllib.parse.urlsplit(url)
        return u.scheme in ("http", "https") and bool(u.hostname) and (u.port is None or u.port > 0) and not re.search(r"[\s\x00-\x1f]", url) and len(url) <= 1000
    except ValueError:
        return False


def _line(text, most: int = 300) -> str:
    """Sur une ligne, sans caractère de contrôle : un titre peut citer un nom choisi par un appareil du réseau."""
    return re.sub(r"[\x00-\x1f\x7f\s]+", " ", str(text)).strip()[:most]


def _secret(new: dict, old: dict, key: str, same: tuple[str, ...]) -> str:
    """Le secret donné, ou celui déjà enregistré si le destinataire est le même."""
    given = str(new.get(key) or "")
    if given:
        if len(given) > 500 or re.search(r"[\x00-\x1f]", given):
            raise ConfError(T("Ce mot de passe ou ce jeton contient des caractères impossibles."))
        return given
    return str(old.get(key) or "") if all(new.get(k) == old.get(k) for k in same) else ""


class Webhook:
    """Le message tel quel, en JSON."""
    name = "webhook"

    @staticmethod
    def clean(x: dict, old: dict) -> dict:
        url = str(x.get("url") or "").strip()
        if not url:
            return {}
        if not _web(url):
            raise ConfError(T("L'adresse du webhook n'est pas valide. Exemple : https://n8n.exemple.fr/webhook/homenetwork"))
        if "/webhook-test/" in url:
            raise ConfError(T("C'est l'adresse d'essai de n8n : elle ne marche que quelques instants. Prenez « Production URL » dans le nœud Webhook."))
        return {"url": url}

    @staticmethod
    def host(x: dict) -> str:
        return urllib.parse.urlsplit(x["url"]).hostname or ""

    @staticmethod
    def shown(x: dict) -> dict:
        return {"url": x.get("url", "")}

    @classmethod
    def send(cls, x: dict, message: dict, ip: str) -> None:
        host = cls.host(x)
        status, text = _post(x["url"], ip, message)
        if status == 404 and b"webhook" in text.lower():
            raise ConfError(T("n8n ne connaît pas ce webhook : activez le workflow, et choisissez la méthode POST dans le nœud Webhook."))
        if status == 403:
            raise ConfError(T("{0} refuse l'accès (403). S'il est derrière une liste d'accès, utilisez son adresse directe.", host))
        _answer(host, status)


class Ntfy:
    """Publication en JSON à la racine du serveur : https://docs.ntfy.sh/publish/#publish-as-json"""
    name = "ntfy"
    LIMIT = 3800                                   # au-delà de 4096 octets, ntfy en fait une pièce jointe

    @staticmethod
    def clean(x: dict, old: dict) -> dict:
        url, topic = str(x.get("url") or "").strip().rstrip("/"), str(x.get("topic") or "").strip()
        if not _web(url) or "?" in url or "#" in url or "@" in url:
            raise ConfError(T("L'adresse du serveur ntfy n'est pas valide. Exemple : https://ntfy.exemple.fr"))
        u = urllib.parse.urlsplit(url)
        if not topic and u.path.count("/") == 1:    # l'adresse complète d'un sujet, copiée depuis ntfy
            topic = u.path[1:]
        if u.path not in ("", "/" + topic):
            raise ConfError(T("L'adresse du serveur ntfy n'est pas valide. Exemple : https://ntfy.exemple.fr"))
        if not re.fullmatch(r"[-_A-Za-z0-9]{1,64}", topic):
            raise ConfError(T("Le sujet ntfy n'a que des lettres sans accent, des chiffres, « - » et « _ » (64 au plus)."))
        auth = x.get("auth") if x.get("auth") in ("token", "password") else "none"
        out = {"url": f"{u.scheme}://{u.netloc}", "topic": topic, "auth": auth, "user": _line(x.get("user") or "") if auth == "password" else ""}
        try:
            out["priority"] = min(5, max(1, int(x.get("priority") or 4)))
        except (TypeError, ValueError):
            out["priority"] = 4
        if auth != "none":
            out["secret"] = _secret({**x, **out, "secret": str(x.get("secret") or "").strip() if auth == "token" else x.get("secret")}, old, "secret", ("url", "auth", "user"))
            if not out["secret"]:
                raise ConfError(T("Donnez le jeton d'accès ntfy.") if auth == "token" else T("Donnez le mot de passe du compte ntfy."))
            if auth == "token" and not re.fullmatch(r"tk_[-_A-Za-z0-9]{29}", out["secret"]):
                raise ConfError(T("Ce n'est pas un jeton ntfy : il commence par « tk_ » et compte 32 caractères, celui-ci en a {0}. Votre navigateur a peut-être rempli le champ à votre place.", len(out["secret"])))
            if auth == "password" and not out["user"]:
                raise ConfError(T("Donnez le nom du compte ntfy."))
        return out

    @staticmethod
    def host(x: dict) -> str:
        return urllib.parse.urlsplit(x["url"]).hostname or ""

    @staticmethod
    def shown(x: dict) -> dict:
        return {**{k: x.get(k, d) for k, d in (("url", ""), ("topic", ""), ("auth", "none"), ("user", ""), ("priority", 4))}, "secret": bool(x.get("secret"))}

    @classmethod
    def send(cls, x: dict, message: dict, ip: str) -> None:
        host, alarm = cls.host(x), message["level"] == "alerte"
        text = message["message"].encode()
        if len(text) > cls.LIMIT:
            text = text[:cls.LIMIT].decode("utf-8", "ignore").encode() + "…".encode()
        data = {"topic": x["topic"], "title": _line(message["title"]), "message": text.decode(), "tags": ["warning" if alarm else "white_check_mark"],
                "priority": x["priority"] if alarm else min(3, x["priority"])}
        links = [e["url"] for e in message["events"] if e.get("url")]
        if len(links) == 1:
            data["click"] = links[0]
        secret = x.get("secret", "")
        head = {"none": {}, "token": {"Authorization": f"Bearer {secret}"},
                "password": {"Authorization": "Basic " + base64.b64encode(f"{x['user']}:{secret}".encode()).decode()}}[x["auth"]]
        if any(ord(c) > 255 for v in head.values() for c in v):
            raise ConfError(T("Ce mot de passe ou ce jeton contient des caractères impossibles."))
        status, answer = _post(x["url"] + "/", ip, data, head)
        if status in (401, 403):
            try:
                own = json.loads(answer)["code"] // 100 == status      # 40101, 40301 : c'est bien ntfy qui parle, pas un reverse proxy devant lui
            except (ValueError, KeyError, TypeError):
                own = False
            if not own:
                raise ConfError(T("{0} demande un mot de passe avant ntfy : sans doute une liste d'accès du reverse proxy. Utilisez l'adresse directe de ntfy.", host) if status == 401
                                else T("{0} refuse l'accès (403). S'il est derrière une liste d'accès, utilisez son adresse directe.", host))
            if status == 401:
                raise ConfError(T("ntfy ne connaît pas ce jeton. Recollez-le en entier, ou créez-en un autre avec « ntfy token add ».") if x["auth"] == "token" else T("ntfy refuse ce nom ou ce mot de passe."))
            raise ConfError(T("ntfy n'autorise pas l'écriture sur le sujet « {0} ». Donnez ce droit au compte avec « ntfy access ».", x["topic"]))
        if status == 429:
            raise ConfError(T("ntfy reçoit trop de messages de ce serveur, et fait attendre."))
        _answer(host, status)
        try:
            good = json.loads(answer).get("topic") == x["topic"]
        except (ValueError, AttributeError):
            good = False
        if not good:                               # une page web a répondu « 200 » à sa place
            raise ConfError(T("{0} a répondu, mais pas comme un serveur ntfy. Vérifiez l'adresse.", host))


class Mail:
    """Un serveur d'envoi (SMTP), avec ou sans compte. Le chiffrement est celui qu'on a choisi, jamais moins."""
    name = "mail"

    @staticmethod
    def clean(x: dict, old: dict) -> dict:
        host = str(x.get("host") or "").strip().lower()
        if not re.fullmatch(r"[a-z0-9]([a-z0-9.-]{0,251}[a-z0-9])?|[0-9a-f:]+", host):
            raise ConfError(T("Le nom du serveur d'envoi n'est pas valide. Exemple : smtp.exemple.fr"))
        security = x.get("security") if x.get("security") in SECURITY else "tls"
        try:
            port = int(x.get("port") or SECURITY[security])
        except (TypeError, ValueError):
            port = 0
        if not 0 < port < 65536:
            raise ConfError(T("Le port va de 1 à 65535."))
        sender, to = str(x.get("sender") or "").strip(), x.get("to") or ""
        to = list(dict.fromkeys(a for a in re.split(r"[\s,;]+", to if isinstance(to, str) else " ".join(map(str, to))) if a))
        for a in (sender, *to):
            if not ADDRESS.fullmatch(a):
                raise ConfError(T("« {0} » n'est pas une adresse e-mail.", a[:100]) if a else T("Donnez l'adresse e-mail de l'expéditeur."))
        if not 0 < len(to) <= MOST:
            raise ConfError(T("Donnez de une à {0} adresses de destinataires.", MOST))
        out = {"host": host, "port": port, "security": security, "user": _line(x.get("user") or ""), "sender": sender, "to": to}
        if out["user"]:
            out["secret"] = _secret({**x, **out}, old, "secret", ("host", "security", "user"))
            if not out["secret"]:
                raise ConfError(T("Donnez le mot de passe du serveur d'envoi."))
        return out

    @staticmethod
    def host(x: dict) -> str:
        return x["host"]

    @staticmethod
    def shown(x: dict) -> dict:
        return {**{k: x.get(k, d) for k, d in (("host", ""), ("port", 465), ("security", "tls"), ("user", ""), ("sender", ""), ("to", []))}, "secret": bool(x.get("secret"))}

    @staticmethod
    def compose(x: dict, message: dict) -> EmailMessage:
        m = EmailMessage()
        m["From"], m["To"] = formataddr(("HomeNetwork", x["sender"])), ", ".join(x["to"])
        m["Subject"] = "[HomeNetwork] " + _line(message["title"], 200)
        m["Date"], m["Message-ID"] = formatdate(localtime=True), make_msgid(domain=x["sender"].split("@")[1])
        m["Auto-Submitted"] = "auto-generated"     # pas de réponse d'absence
        links = list(dict.fromkeys(e["url"] for e in message["events"] if e.get("url")))
        m.set_content("\n".join([message["message"], *(["", *links] if links else []), "", "-- ", T("Envoyé par HomeNetwork, sur {0}.", _line(message["host"]))]) + "\n")
        return m

    @staticmethod
    def login(smtp: smtplib.SMTP, user: str, secret: str, safe: bool) -> None:
        """Les trois méthodes usuelles, selon ce que le serveur annonce. smtplib refuserait un mot de passe accentué."""
        offered = smtp.esmtp_features.get("auth", "").upper().split()
        b64 = lambda text: base64.b64encode(text if isinstance(text, bytes) else text.encode()).decode()  # noqa: E731
        ways = [w for w in (("PLAIN", "LOGIN", "CRAM-MD5") if safe else ("CRAM-MD5", "PLAIN", "LOGIN")) if w in offered]      # en clair, la seule qui cache le mot de passe d'abord
        if not ways:
            raise ConfError(T("Ce serveur d'envoi ne propose aucune connexion par mot de passe sur ce port. Essayez un autre chiffrement, ou laissez l'identifiant vide.")
                            if not offered else T("Ce serveur d'envoi demande une connexion que HomeNetwork ne connaît pas ({0}).", ", ".join(offered)))
        if ways[0] == "PLAIN":
            code, text = smtp.docmd("AUTH", "PLAIN " + b64(f"\0{user}\0{secret}"))
        elif ways[0] == "LOGIN":
            code, text = smtp.docmd("AUTH", "LOGIN")
            for answer in (user, secret):
                if code == 334:
                    code, text = smtp.docmd(b64(answer))
        else:
            code, text = smtp.docmd("AUTH", "CRAM-MD5")
            if code == 334:
                code, text = smtp.docmd(b64(user + " " + hmac.new(secret.encode(), base64.b64decode(text), hashlib.md5).hexdigest()))
        if code not in (235, 503):
            raise smtplib.SMTPAuthenticationError(code, text)

    @classmethod
    def send(cls, x: dict, message: dict, ip: str) -> None:
        host, where = x["host"], f"{x['host']}:{x['port']}"
        context, sock, smtp = ssl.create_default_context(), None, smtplib.SMTP(timeout=WAIT, local_hostname="homenetwork")
        said = lambda e: _line(e.smtp_error.decode("utf-8", "replace") if isinstance(e.smtp_error, bytes) else e.smtp_error)  # noqa: E731
        try:
            sock = socket.create_connection((ip or host, x["port"]), WAIT)
            own = sock.getsockname()[0]
            smtp.local_hostname = f"[IPv6:{own}]" if ":" in own else f"[{own}]"      # le nom de la machine ne dit rien dehors, et le chercher demande le DNS
            if x["security"] == "tls":
                sock = context.wrap_socket(sock, server_hostname=host)
            smtp.sock, smtp._host = sock, host
            code, text = smtp.getreply()
            if code != 220:
                raise smtplib.SMTPConnectError(code, text)
            smtp.ehlo()
            if x["security"] == "starttls":
                if not smtp.has_extn("starttls"):
                    raise ConfError(T("{0} ne propose pas STARTTLS. Essayez TLS, sur le port 465.", where))
                smtp.starttls(context=context)
                sock = smtp.sock
                smtp.ehlo()
            if x["user"]:
                cls.login(smtp, x["user"], x["secret"], x["security"] != "none")
            refused = smtp.send_message(cls.compose(x, message), x["sender"], x["to"])
            try:
                smtp.quit()
            except (smtplib.SMTPException, OSError):
                pass                               # il est déjà parti
        except smtplib.SMTPAuthenticationError as e:
            if re.search(r"5\.7\.(139|30)\b|basic auth", said(e), re.I):
                raise ConfError(T("Microsoft refuse la connexion par mot de passe pour ce compte. Prenez un autre fournisseur pour l'envoi. Réponse : {0}", said(e))) from None
            raise ConfError(T("{0} refuse l'identifiant ou le mot de passe. Gmail, Yahoo et iCloud demandent un « mot de passe d'application », à créer dans votre compte. Réponse : {1}", host, said(e))) from None
        except smtplib.SMTPSenderRefused as e:
            raise ConfError(T("{0} refuse l'expéditeur {1}. C'est souvent l'adresse du compte qu'il faut mettre. Réponse : {2}", host, x["sender"], said(e))) from None
        except smtplib.SMTPRecipientsRefused as e:
            who, (code, text) = next(iter(e.recipients.items()))
            raise ConfError(T("{0} refuse le destinataire {1}. Réponse : {2}", host, who, _line(text.decode("utf-8", "replace") if isinstance(text, bytes) else text))) from None
        except smtplib.SMTPResponseException as e:
            raise ConfError(T("{0} a refusé l'envoi. Réponse : {1} {2}", host, e.smtp_code, said(e))) from None
        except smtplib.SMTPServerDisconnected:
            raise ConfError(T("{0} a coupé la connexion. Le chiffrement ne correspond peut-être pas au port : TLS va avec 465, STARTTLS avec 587.", where)) from None
        except ssl.SSLCertVerificationError:
            raise ConfError(T("Le certificat de {0} n'est pas reconnu. Indiquez le nom exact du serveur, celui de son certificat.", host)) from None
        except ssl.SSLError:
            raise ConfError(T("{0} ne parle pas TLS dès la connexion. Essayez STARTTLS, sur le port 587.", where) if x["security"] == "tls" else T("Le chiffrement avec {0} a échoué.", where)) from None
        except TimeoutError:
            raise ConfError(T("{0} ne répond pas. Vérifiez le port et le chiffrement : TLS va avec 465, STARTTLS avec 587. Le port 25 est souvent bloqué par les fournisseurs d'accès.", where)) from None
        except socket.gaierror:
            raise ConfError(T("Le nom {0} ne mène à aucune adresse.", host)) from None
        except (OSError, smtplib.SMTPException) as e:
            raise ConfError(T("{0} est injoignable ({1}).", where, getattr(e, 'strerror', None) or e or type(e).__name__)) from None
        finally:
            smtp.close()
            if sock:
                sock.close()
        if refused:                                # parti, mais pas à tous : le renvoyer doublerait les autres
            raise Partly(T("{0} refuse le destinataire {1}. Les autres ont reçu le message.", host, ", ".join(refused)))


class Partly(ConfError):
    """Envoyé à une partie des destinataires : à signaler, pas à recommencer."""


CHANNELS = {c.name: c for c in (Webhook, Ntfy, Mail)}
