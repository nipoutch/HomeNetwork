"""Reverse proxies du réseau, et lien avec Nginx Proxy Manager par la même API que sa propre interface.

Chaque reverse proxy a un nom affiché, un nom DNS (la cible des CNAME) et, s'il est relié, l'adresse
et le compte de son NPM. Ils sont dans /var/lib/homenetwork/proxies.json, lisible par root.

On ne garde jamais le mot de passe : il sert une fois, à obtenir un jeton de 30 jours que
HomeNetwork renouvelle chaque jour.

La liste des hôtes est gardée en mémoire et rafraîchie en arrière-plan : un NPM lent ou
arrêté ne doit jamais ralentir les pages de HomeNetwork.
"""
from __future__ import annotations

import ipaddress
import json
import os
import re
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

from . import VERSION
from .conf import ConfError, check_int, fields
from .update import read_json, write_private
from .lang import T, reason

FRESH = 30                     # secondes avant de relire la liste des hôtes
DAY = 86400


class Expired(ConfError):
    """Le jeton n'est plus accepté : il faut se reconnecter."""


class NeedCode(ConfError):
    """Le compte NPM demande un code de double authentification."""


class Forbidden(ConfError):
    """Le compte NPM n'a pas ce droit."""


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """Une redirection emporterait le jeton vers une autre adresse : on la refuse."""

    def redirect_request(self, *args, **kwargs):
        return None


def clean_url(value: str) -> str:
    value = str(value or "").strip()
    if "://" not in value:
        value = "http://" + value
    try:
        u = urllib.parse.urlsplit(value)
        port = u.port
    except ValueError:
        raise ConfError(T("L'adresse de NPM n'est pas valide. Exemple : http://192.168.1.10:81"))
    if u.scheme not in ("http", "https") or not u.hostname or u.username or not re.fullmatch(r"[\w.:-]+", u.hostname):
        raise ConfError(T("L'adresse de NPM n'est pas valide. Exemple : http://192.168.1.10:81"))
    host = f"[{u.hostname}]" if ":" in u.hostname else u.hostname
    return f"{u.scheme}://{host}" + (f":{port}" if port else "")


def covers(cert: dict, name: str) -> bool:
    """Vrai si le certificat vaut pour ce nom, directement ou par son joker."""
    return any(d.lower() == name or (d.startswith("*.") and name.partition(".")[2] == d[2:].lower())
               for d in cert["domains"])


class Proxies:
    """La liste des reverse proxies. Au départ il y en a un, nommé d'après le réglage « reverse_name »."""

    def __init__(self, path: str, reverse_name: str):
        self.path = path
        saved = (read_json(path) or {}).get("list")
        if not isinstance(saved, list):
            saved = [{"id": "1", "label": "NPM", "target": reverse_name, "was": []}] if reverse_name else []
        self.items = [Npm(x, self.save) for x in saved]
        # Dernière lecture de chaque NPM : l'accueil reste rempli si NPM est arrêté quand HomeNetwork redémarre.
        self.cache = os.path.join(os.path.dirname(path), "npm-cache.json")
        past = read_json(self.cache) or {}
        for p in self.items:
            seen = past.get(p.saved["id"])
            if p.connected and seen and seen["url"] == p.saved.get("url"):
                p.hosts, p.certs, p.lists = seen["hosts"], seen["certs"], seen["lists"]
            p.keep = self.keep

    def keep(self) -> None:
        now = {p.saved["id"]: {"url": p.saved.get("url"), "hosts": p.hosts, "certs": p.certs, "lists": p.lists} for p in self.items if p.connected and p.hosts is not None}
        if now != read_json(self.cache):
            write_private(self.cache, json.dumps(now, ensure_ascii=False))

    def save(self) -> None:
        write_private(self.path, json.dumps({"list": [p.saved for p in self.items]}, ensure_ascii=False))

    def get(self, ident: str) -> Npm:
        for p in self.items:
            if p.saved["id"] == str(ident):
                return p
        raise ConfError(T("Ce reverse proxy n'existe plus. Rechargez la page."))

    def add(self, label: str, target: str) -> Npm:
        taken = [int(p.saved["id"]) for p in self.items]
        p = Npm({"id": str(max(taken, default=0) + 1), "label": label, "target": target, "was": []}, self.save)
        p.keep = self.keep
        self.items = [*self.items, p]
        self.save()
        return p

    def remove(self, ident: str) -> None:
        gone = self.get(ident)
        self.items = [p for p in self.items if p is not gone]
        self.save()

    def check_label(self, label: str, ident: str = "") -> str:
        label = re.sub(r"\s+", " ", str(label or "")).strip()
        if not label or len(label) > 40:
            raise ConfError(T("Donnez un nom à ce reverse proxy (40 caractères au maximum)."))
        if any(p.saved["label"].lower() == label.lower() and p.saved["id"] != str(ident) for p in self.items):
            raise ConfError(T("Un reverse proxy s'appelle déjà « {0} ».", label))
        return label


class Npm:
    """Un reverse proxy. « saved » est son enregistrement : id, label, target, was, url, email, token, renewed.

    « was » garde ses anciens noms DNS : un CNAME resté sur l'un d'eux est encore reconnu.
    """

    def __init__(self, saved: dict, store):
        self.store = store                         # écrit tous les reverse proxies sur le disque
        self.keep = lambda: None                   # écrit ce qui vient d'être lu dans NPM
        self.lock = threading.Lock()               # une seule lecture à la fois
        self.saved = saved
        self.hosts: list[dict] | None = None       # None : pas encore lus
        self.certs: list[dict] = []
        self.lists: list[dict] | None = None       # listes d'accès ; None : le compte n'a pas le droit de les voir
        self.error = ""
        self.read_at = 0.0
        self.opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirect)

    # -- échanges -------------------------------------------------------------

    def _call(self, method: str, path: str, data: dict | None = None, token: str | None = None, url: str = "",
              timeout: float = 8):
        url = url or self.saved.get("url", "")
        req = urllib.request.Request(f"{url}/api/{path}", method=method, headers={
            "User-Agent": f"HomeNetwork/{VERSION}", "Accept": "application/json",
            **({"Content-Type": "application/json"} if data is not None else {}),
            **({"Authorization": f"Bearer {token}"} if token else {})},
            data=None if data is None else json.dumps(data).encode())
        try:
            with self.opener.open(req, timeout=timeout) as res:
                return json.loads(res.read(16 * 1024 * 1024) or b"null")
        except urllib.error.HTTPError as e:
            if 300 <= e.code < 400:
                raise ConfError(T("{0} redirige vers {1} : indiquez directement cette adresse.", url, e.headers.get('Location', '?'))) from None
            try:
                message = str(json.loads(e.read(100_000))["error"]["message"])
            except (ValueError, KeyError, TypeError, OSError):
                raise ConfError(T("{0} a répondu une erreur {1}. Est-ce bien l'adresse d'administration de NPM (port 81) ?", url, e.code)) from None
            raise self._explain(e.code, message) from None
        except ValueError:
            raise ConfError(T("{0} ne répond pas comme NPM. Il faut l'adresse de sa page d'administration (port 81).", url)) from None
        except OSError as e:
            cause = e.reason if isinstance(getattr(e, "reason", None), BaseException) else e
            if "CERTIFICATE_VERIFY_FAILED" in str(cause):
                raise ConfError(T("Le certificat de {0} n'est pas reconnu. Utilisez plutôt l'adresse directe, en http sur le port 81.", url)) from None
            raise ConfError(T("NPM est injoignable sur {0} ({1}).", url, reason(cause))) from None

    @staticmethod
    def _explain(code: int, message: str) -> ConfError:
        low = message.lower()
        if "invalid email" in low or "no relevant user" in low:
            return ConfError(T("NPM refuse cet e-mail ou ce mot de passe."))
        if "verification code" in low:
            return NeedCode(T("Ce code n'est pas le bon, ou il a expiré. Saisissez le suivant."))
        if code == 401 or "token" in low:
            return Expired(T("NPM n'accepte plus la connexion de HomeNetwork. Reliez-le de nouveau."))
        if code == 403:
            return Forbidden(T("Le compte NPM utilisé n'a pas le droit de faire cela. Il lui faut « Proxy Hosts : Manage »."))
        if code == 429:
            return ConfError(T("NPM a reçu trop d'essais. Attendez une minute."))
        if m := re.match(r"(\S+) is already in use", message):
            return ConfError(T("{0} est déjà utilisé par un autre hôte de NPM.", m.group(1)))
        if code == 500:
            return ConfError(T("NPM a rencontré une erreur interne. S'il a été réinstallé, reliez-le de nouveau."))
        return ConfError(T("NPM a répondu : {0}", message))

    def _token(self) -> str:
        if not self.saved.get("token"):
            raise ConfError(T("« {0} » n'est pas relié à Nginx Proxy Manager.", self.saved['label']))
        return self.saved["token"]

    def _extend(self, token: str, url: str = "") -> str:
        """Échange un jeton valide contre un neuf de 30 jours."""
        return self._call("GET", "tokens?expiry=30d", token=token, url=url)["token"]

    # -- connexion ------------------------------------------------------------

    def connect(self, url: str, email: str, password: str, code: str = "") -> None:
        url = clean_url(url)
        if not str(email or "").strip() or not password:
            raise ConfError(T("Indiquez l'e-mail et le mot de passe du compte NPM."))
        res = self._call("POST", "tokens", {"identity": str(email).strip(), "secret": str(password)}, url=url)
        if isinstance(res, dict) and res.get("requires_2fa"):
            if not str(code or "").strip():
                raise NeedCode(T("Ce compte demande un code de double authentification."))
            res = self._call("POST", "tokens/2fa", {"challenge_token": res["challenge_token"], "code": str(code).strip()}, url=url)
        if not isinstance(res, dict) or not res.get("token"):
            raise ConfError(T("{0} ne répond pas comme NPM.", url))
        token = self._extend(res["token"], url)
        self._call("GET", "nginx/proxy-hosts", token=token, url=url)         # vérifie les droits avant d'enregistrer
        with self.lock:
            self.saved.update(url=url, email=str(email).strip(), token=token, renewed=time.time())
            self.store()
            self.hosts, self.certs, self.lists, self.error, self.read_at = None, [], None, "", 0.0
        self.refresh()

    def disconnect(self) -> None:
        with self.lock:
            for key in ("url", "email", "token", "renewed"):
                self.saved.pop(key, None)
            self.hosts, self.certs, self.lists, self.error = None, [], None, ""
            self.store()

    def set_url(self, url: str) -> None:
        """Même NPM, nouvelle adresse : le jeton reste valable."""
        url = clean_url(url)
        with self.lock:
            if url != self.saved.get("url"):
                self.saved["url"], self.read_at = url, 0.0
                self.store()

    @property
    def connected(self) -> bool:
        return bool(self.saved.get("token"))

    def status(self) -> dict:
        return {"connected": self.connected, "url": self.saved.get("url", ""), "email": self.saved.get("email", ""),
                "error": self.error, "count": len(self.hosts or []), "ready": self.hosts is not None, "read_at": self.read_at}

    # -- lecture --------------------------------------------------------------

    def refresh(self) -> None:
        """Relit hôtes et certificats. En cas d'échec, la dernière liste connue reste affichée."""
        with self.lock:
            if not self.connected:
                return
            self.read_at = time.time()
            try:
                if time.time() - self.saved.get("renewed", 0) > DAY:
                    self.saved.update(token=self._extend(self._token()), renewed=time.time())
                    self.store()
                hosts = [self._view(x) for x in self._call("GET", "nginx/proxy-hosts", token=self._token())]
                # Un compte limité aux hôtes ne voit ni les certificats ni les listes : on fera sans.
                certs = self._optional("nginx/certificates")
                lists = self._optional("nginx/access-lists?expand=items,clients")
                self.certs = [{"id": c["id"], "name": c.get("nice_name") or ", ".join(c["domain_names"]),
                               "domains": c["domain_names"], "expires": c.get("expires_on")} for c in certs or []]
                self.lists = None if lists is None else [{
                    "id": x["id"], "name": x["name"], "any": bool(x.get("satisfy_any")), "pass_auth": bool(x.get("pass_auth")),
                    "users": [i["username"] for i in x.get("items") or []],
                    "clients": [{"address": c["address"], "directive": c["directive"]} for c in x.get("clients") or []]} for x in lists]
                self.hosts, self.error = hosts, ""
                self.keep()
            except ConfError as e:
                self.error = str(e)
            except (KeyError, TypeError, AttributeError):
                self.error = T("NPM a répondu dans un format inattendu.")

    def _optional(self, path: str) -> list[dict] | None:
        try:
            return self._call("GET", path, token=self._token())
        except Expired:
            raise
        except ConfError:
            return None

    def snapshot(self) -> list[dict] | None:
        """Dernière liste connue (None si aucune), tout de suite ; une lecture part en arrière-plan si elle date."""
        if self.connected and time.time() - self.read_at > FRESH and not self.lock.locked():
            threading.Thread(target=self.refresh, daemon=True, name="npm").start()
        return self.hosts

    @staticmethod
    def _view(x: dict) -> dict:
        meta = x.get("meta") or {}
        return {"id": x["id"], "domains": [d.lower() for d in x["domain_names"]], "scheme": x["forward_scheme"],
                "host": x["forward_host"], "port": x["forward_port"], "certificate_id": x.get("certificate_id") or 0,
                "ssl_forced": bool(x.get("ssl_forced")), "websocket": bool(x.get("allow_websocket_upgrade")),
                "block_exploits": bool(x.get("block_exploits")), "enabled": bool(x.get("enabled", True)),
                "error": str(meta.get("nginx_err") or T("nginx refuse cet hôte")) if meta.get("nginx_online") is False else "",
                "access_list_id": x.get("access_list_id") or 0,
                "paths": [{"path": p["path"], "host": p["forward_host"], "port": p["forward_port"], "access_list_id": p.get("access_list_id") or 0}
                          for p in x.get("locations") or []]}

    # -- écriture -------------------------------------------------------------

    @staticmethod
    def payload(f: dict) -> dict:
        """Contrôle la saisie et la traduit dans les mots de NPM.

        Ce sont les seuls réglages que HomeNetwork modifie sur un hôte existant : la configuration
        avancée et le reste ne sont jamais touchés. La liste d'accès ne change que si elle est donnée.
        """
        f = fields(f)
        host = str(f.get("host") or "").strip()
        if not re.fullmatch(r"[A-Za-z0-9._-]+", host):
            raise ConfError(T("L'adresse vers laquelle NPM doit envoyer n'est pas valide."))
        try:
            port, cert = int(str(f.get("port") or "").strip()), int(str(f.get("certificate_id") or 0))
        except ValueError:
            raise ConfError(T("Indiquez le port du service (par exemple 8080)."))
        if not 1 <= port <= 65535:
            raise ConfError(T("Le port doit être compris entre 1 et 65535."))
        if f.get("scheme") not in ("http", "https"):
            raise ConfError(T("Le protocole doit être http ou https."))
        access = {} if f.get("access_list_id") is None else {"access_list_id": check_int(f["access_list_id"] or 0, 0, 2**31 - 1, T("La liste d'accès"))}
        return {**access, "forward_scheme": f["scheme"], "forward_host": host, "forward_port": port, "certificate_id": cert,
                "ssl_forced": bool(f.get("ssl_forced")) and cert > 0, "allow_websocket_upgrade": bool(f.get("websocket")),
                "block_exploits": bool(f.get("block_exploits"))}

    def _write(self, method: str, path: str, data: dict | None = None):
        return self._call(method, path, data, self._token(), timeout=40)     # NPM recharge nginx avant de répondre

    def _get(self, ident: int) -> dict:
        return self._call("GET", f"nginx/proxy-hosts/{int(ident)}", token=self._token())

    def _refused(self, ident: int) -> str:
        """Erreur de nginx sur cet hôte, ou "". NPM répond « créé » même quand nginx a refusé."""
        return self._view(self._get(ident))["error"]

    def create(self, name: str, f: dict) -> int:
        data = self.payload(f)
        try:
            return self._add({**data, "domain_names": [name], "http2_support": data["certificate_id"] > 0, "caching_enabled": False,
                              "hsts_enabled": False, "hsts_subdomains": False, "advanced_config": "", "locations": []})
        finally:
            self.refresh()

    def _add(self, data: dict) -> int:
        ident = self._write("POST", "nginx/proxy-hosts", {
            "access_list_id": 0, **data, "meta": {"letsencrypt_agree": False, "dns_challenge": False}})["id"]
        if problem := self._refused(ident):
            self._write("DELETE", f"nginx/proxy-hosts/{ident}")
            raise ConfError(T("nginx a refusé cet hôte, rien n'a été gardé dans NPM : {0}", problem.strip()))
        return ident

    def copy(self, source: Npm, ident: int, names: list[str]) -> None:
        """Recrée ici un hôte d'un autre NPM, pour ces noms seulement. L'original n'est pas touché.

        Ce qui ne se transpose pas fait échouer la copie plutôt que de publier un service moins protégé.
        """
        x = source._get(ident)
        places = x.get("locations") or []
        access = {i: self._same_list(source, i) for i in {x.get("access_list_id"), *(p.get("access_list_id") for p in places)} if i}
        cert = next((c["id"] for c in self.certs if all(covers(c, n) for n in names)), 0)
        if x.get("certificate_id") and not cert:
            raise ConfError(T("aucun certificat de « {0} » ne couvre ce nom", self.saved['label']))
        advanced = x.get("advanced_config") or ""
        data = {k: bool(x.get(k)) for k in ("caching_enabled", "block_exploits", "allow_websocket_upgrade", "http2_support",
                                            "hsts_enabled", "hsts_subdomains", "ssl_forced")}
        data.update(access_list_id=access.get(x.get("access_list_id"), 0), domain_names=names, forward_scheme=x["forward_scheme"], forward_host=x["forward_host"], forward_port=x["forward_port"],
                    certificate_id=cert, advanced_config=advanced, locations=[
                        {k: p[k] for k in ("path", "forward_scheme", "forward_host", "forward_port", "forward_path", "advanced_config")
                         if p.get(k) is not None} | ({"access_list_id": access[i]} if (i := p.get("access_list_id")) else {}) for p in places])
        if x.get("trust_forwarded_proto"):         # réglage des NPM récents seulement
            data["trust_forwarded_proto"] = True
        try:
            new = self._add(data)
        except Forbidden:
            if advanced or any(p.get("advanced_config") for p in places):
                raise ConfError(T("sa configuration avancée ne peut être recréée que par un compte administrateur de NPM")) from None
            raise
        if not x.get("enabled", True):
            self._write("POST", f"nginx/proxy-hosts/{new}/disable")

    def _same_list(self, source: Npm, ident: int) -> int:
        """Liste d'accès de ce NPM équivalente à celle d'un autre : même nom, ou recréée si elle n'a que des adresses.

        NPM ne redonne jamais un mot de passe : une liste avec des comptes ne peut pas être copiée.
        """
        old = next((x for x in source.lists or [] if x["id"] == ident), None)
        if not old:
            raise ConfError(T("protégé par une liste d'accès que le compte NPM de « {0} » n'a pas le droit de voir", source.saved['label']))
        same = next((x for x in self.lists or [] if x["name"].strip().lower() == old["name"].strip().lower()), None)
        if same:
            return same["id"]
        if old["users"] or self.lists is None:
            raise ConfError(T("protégé par la liste d'accès « {0} » : créez-en une du même nom dans « {1} », puis recommencez", old['name'], self.saved['label']))
        ident = self._write("POST", "nginx/access-lists", {"name": old["name"], "satisfy_any": old["any"], "pass_auth": old["pass_auth"],
                                                           "items": [], "clients": old["clients"]})["id"]
        self.lists = [*self.lists, {**old, "id": ident}]
        return ident

    # -- listes d'accès --------------------------------------------------------

    def save_list(self, ident: int | None, f: dict) -> None:
        """Crée ou modifie une liste. Un compte existant sans mot de passe garde le sien."""
        old = next((x for x in self.lists or [] if x["id"] == ident), None) if ident else None
        if ident and not old:
            raise ConfError(T("Cette liste d'accès n'existe plus. Rechargez la page."))
        name = re.sub(r"\s+", " ", str(f.get("name") or "")).strip()
        if not name:
            raise ConfError(T("Donnez un nom à cette liste d'accès."))
        if any(x["name"].lower() == name.lower() and x["id"] != ident for x in self.lists or []):
            raise ConfError(T("Une liste d'accès s'appelle déjà « {0} ».", name))
        rows = lambda key: [x for x in f[key] if isinstance(x, dict)] if isinstance(f.get(key), list) else []  # noqa: E731
        users, clients = [], []
        for u in rows("users"):
            who, password = str(u.get("username") or "").strip(), str(u.get("password") or "")
            if not who and not password:
                continue
            if not who or re.search(r"[:\x00-\x1f\x7f]", who):
                raise ConfError(T("Un identifiant est obligatoire et ne peut pas contenir « : »."))
            if any(x["username"] == who for x in users):
                raise ConfError(T("L'identifiant « {0} » est en double.", who))
            if not password and who not in (old["users"] if old else []):
                raise ConfError(T("Indiquez un mot de passe pour « {0} ».", who))
            users.append({"username": who, "password": password})
        for c in rows("clients"):
            address = str(c.get("address") or "").strip().lower()
            if not address:
                continue
            if address != "all":
                try:
                    net = ipaddress.ip_network(address, strict=False)
                except ValueError:
                    raise ConfError(T("« {0} » n'est ni une adresse, ni un réseau (exemple : 192.168.1.0/24), ni « all ».", address))
                address = str(net) if "/" in address else str(net.network_address)
            clients.append({"address": address, "directive": "deny" if c.get("directive") == "deny" else "allow"})
        if not users and not clients:
            raise ConfError(T("Ajoutez au moins un compte ou une adresse : vide, cette liste ne protégerait rien."))
        data = {"name": name, "satisfy_any": bool(f.get("any")), "pass_auth": bool(f.get("pass_auth")), "items": users, "clients": clients}
        try:
            self._write(*(("PUT", f"nginx/access-lists/{ident}") if ident else ("POST", "nginx/access-lists")), data)
        except Forbidden:
            raise ConfError(T("Le compte NPM utilisé n'a pas le droit de faire cela. Il lui faut « Access Lists : Manage ».")) from None
        finally:
            self.refresh()

    def drop_list(self, ident: int) -> None:
        """NPM ouvrirait à tous les hôtes qui s'en servent : on refuse donc tant qu'il en reste."""
        self.refresh()
        if self.error:
            raise ConfError(self.error)
        used = sorted({h["domains"][0] for h in self.hosts or [] if ident in (h["access_list_id"], *(p["access_list_id"] for p in h["paths"]))})
        if used:
            raise ConfError(T("Cette liste protège encore {0} : la supprimer les ouvrirait à tous. Changez d'abord leur accès.", ', '.join(used)))
        try:
            self._write("DELETE", f"nginx/access-lists/{ident}")
        except Forbidden:
            raise ConfError(T("Le compte NPM utilisé n'a pas le droit de faire cela. Il lui faut « Access Lists : Manage ».")) from None
        finally:
            self.refresh()

    # -- hôtes -----------------------------------------------------------------

    def update(self, ident: int, f: dict) -> None:
        data, old = self.payload(f), self._get(ident)
        changed = {k: v for k, v in data.items() if (type(v)(old.get(k) or 0) if not isinstance(v, str) else old.get(k)) != v}
        if changed:
            self._change(ident, changed, old)

    def _change(self, ident: int, changed: dict, old: dict) -> None:
        healthy = not self._view(old)["error"]
        self._write("PUT", f"nginx/proxy-hosts/{int(ident)}", changed)
        if healthy and (problem := self._refused(ident)):
            back = {k: old[k] if k not in ("ssl_forced", "allow_websocket_upgrade", "block_exploits") else bool(old[k]) for k in changed}
            self._write("PUT", f"nginx/proxy-hosts/{int(ident)}", back)
            self.refresh()
            raise ConfError(T("nginx a refusé ce changement, l'ancien réglage a été remis : {0}", problem.strip()))
        self.refresh()

    def remove(self, ident: int, name: str) -> None:
        """Retire un nom ; l'hôte disparaît avec son dernier nom."""
        old = self._get(ident)
        rest = [d for d in old["domain_names"] if d.lower() != name]
        if len(rest) == len(old["domain_names"]):
            raise ConfError(T("NPM n'a plus d'hôte pour {0}. Rechargez la page.", name))
        if rest:
            self._change(ident, {"domain_names": rest}, old)
        else:
            self._write("DELETE", f"nginx/proxy-hosts/{int(ident)}")
            self.refresh()

    def enable(self, ident: int, on: bool) -> None:
        self._write("POST", f"nginx/proxy-hosts/{int(ident)}/{'enable' if on else 'disable'}")
        self.refresh()
