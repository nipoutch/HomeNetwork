"""Portes d'entrée : essais de mot de passe, sessions ouvertes, taille des requêtes.

Un compte administrateur ouvre des terminaux root sur toutes les machines enregistrées : tout ce qui protège ce compte
est ici, à un seul endroit.
"""
from __future__ import annotations

import copy
import hashlib
import ipaddress
import json
import re
import secrets
import threading
import time

from .backup import LIMIT
from .lang import log, reason
from .update import read_json, write_private

SLEEP = 12 * 3600              # session fermée après douze heures sans rien faire
LIFE = 30 * 86400              # et au bout de trente jours dans tous les cas
SURE = 600                     # le mot de passe vient d'être donné : on ne le redemande pas pendant dix minutes

FREE, MEMORY = 5, 900          # essais ratés permis par adresse ; durée pendant laquelle ils comptent
FREE_NAME = 20                 # essais ratés permis sur un compte, toutes adresses confondues
FREE_CODE = 6                  # codes à six chiffres : il n'y en a qu'un million, dont trois bons, donc on freine plus tôt et plus fort
CROWD = 5000                   # adresses suivies au plus


def place(ip: str) -> str:
    """Ce qui compte comme un seul visiteur : une adresse IPv4, ou un réseau IPv6 /64, qu'une seule machine peut parcourir."""
    try:
        a = ipaddress.ip_address(ip)
    except ValueError:
        return "?"
    a = getattr(a, "ipv4_mapped", None) or a
    return str(a) if a.version == 4 else str(ipaddress.ip_network(f"{a}/64", strict=False)).replace("%", "")


def printable(text, limit: int = 32) -> str:
    """Pour le journal : ce qu'un inconnu a tapé ne doit pas pouvoir y écrire de fausses lignes."""
    return re.sub(r"[^\w.@-]", "?", str(text or ""))[:limit]


class Gate:
    """Freine les essais de mot de passe.

    Un essai est compté avant d'être vérifié : en envoyer vingt à la fois ne donne pas vingt chances. Les compteurs ne sont
    jamais vidés d'un coup : essayer mille noms ne remet pas à zéro celui qu'on vise.

    « name » est un nom de compte pour un mot de passe, et ("code", nom) pour un code à six chiffres : un bon mot de passe ne remet
    pas à zéro les essais de codes, et personne ne peut taper un nom qui se confonde avec eux.
    """

    def __init__(self):
        self.lock, self.slots = threading.Lock(), threading.BoundedSemaphore(4)      # quatre calculs à la fois : ils sont lourds exprès
        self.places: dict[str, dict] = {}
        self.names: dict = {}
        self.alarms: list[dict] = []               # séries d'essais ratés, pour les alertes

    @staticmethod
    def _old(x: dict, now: float) -> bool:
        """Des codes refusés comptent une journée : l'attente reste longue pour qui s'obstine."""
        return now - x["last"] >= (86400 if any(isinstance(n, tuple) for n in x["by"]) else MEMORY) and now >= x["until"]

    def _fresh(self, table: dict, now: float) -> dict:
        return {k: x for k, x in table.items() if not self._old(x, now)}

    def enter(self, ip: str, name, known: bool, trusted: bool) -> float:
        """Demande à essayer. Renvoie 0, ou le nombre de secondes à attendre.

        known   : ce compte existe. Les noms inventés sont suivis aussi, tant qu'il y a de la place : sinon, l'attente dirait lesquels existent.
        trusted : ce compte s'est déjà connecté depuis cette adresse. Les essais des autres ne le bloquent pas.
        """
        now, where = time.time(), place(ip)
        with self.lock:
            if len(self.places) >= CROWD:
                self.places, self.names = self._fresh(self.places, now), self._fresh(self.names, now)
            if len(self.places) >= CROWD and where not in self.places:
                return 30
            tables = [(self.places, where, FREE)] + ([(self.names, name, FREE_CODE if isinstance(name, tuple) else FREE_NAME)] if not trusted and (known or len(self.names) < CROWD) else [])
            for table, key, _ in tables:
                x = table.get(key)
                if x and self._old(x, now):
                    del table[key]
                elif x and now < x["until"]:
                    return x["until"] - now
            for table, key, free in tables:
                x = table.setdefault(key, {"fails": 0, "until": 0.0, "last": now, "by": {}})
                x["fails"], x["last"] = x["fails"] + 1, now
                x["by"][name] = x["by"].get(name, 0) + 1
                if (over := x["fails"] - free) >= 0:
                    x["until"] = now + (min(MEMORY, 30 * 2 ** min(over, 10)) if table is self.places or isinstance(name, tuple) else 30)
        return 0

    def failed(self, ip: str, name) -> None:
        """L'essai était mauvais. Une série de refus depuis une adresse mérite une alerte."""
        now, where = time.time(), place(ip)
        with self.lock:
            x = self.places.get(where, {"fails": 0, "by": {}})
            # Trois mauvais codes : quelqu'un connaît le mot de passe. Un mot de passe oublié, lui, laisse plus de marge.
            code = isinstance(name, tuple)
            fails = x["by"].get(name, 0) if code else x["fails"]
            if fails in ((3, 2 * FREE) if code else (FREE, 2 * FREE)):
                self.alarms = [*self.alarms[-19:], {"id": f"{where}:{int(now)}", "ip": where, "name": printable(name[1] if code else name), "fails": fails, "code": code, "at": now}]

    def passed(self, ip: str, name) -> None:
        """L'essai était bon : ceux de ce compte sont oubliés, pas ceux que la même adresse a faits sur un autre.

        Sinon, qui a un compte en lecture seule se connecterait entre deux essais pour chercher sans fin le mot de passe d'un administrateur.
        """
        with self.lock:
            self.names.pop(name, None)
            if x := self.places.get(place(ip)):
                x["fails"] -= x["by"].pop(name, 0)
                if x["fails"] <= 0:
                    del self.places[place(ip)]
                else:
                    x["until"] = 0.0               # l'attente posée par cet essai-ci, avant de savoir qu'il était bon


class Sessions:
    """Sessions ouvertes. Le cookie n'est qu'un numéro signé : se déconnecter le rend inutilisable, même copié ailleurs.

    Le fichier ne garde que l'empreinte des numéros : le lire ne permet pas d'entrer.
    """

    def __init__(self, path: str):
        self.path, self.lock = path, threading.Lock()
        saved = read_json(path)
        # Cookies des versions d'avant la 2.2.1, sans numéro : acceptés le temps qu'ils expirent, pour ne déconnecter personne.
        self.old_until: float = (saved or {}).get("old_until", time.time() + SLEEP)
        self.open: dict[str, dict] = (saved or {}).get("open", {})
        self.places: dict[str, dict[str, float]] = (saved or {}).get("places", {})      # compte -> adresses d'où il s'est déjà connecté
        if saved is None:
            self._save()

    @staticmethod
    def _key(sid: str) -> str:
        return hashlib.sha256(str(sid).encode()).hexdigest()

    def _save(self) -> None:
        now = time.time()
        self.open = {k: x for k, x in self.open.items() if now - x["seen"] < SLEEP and now - x["born"] < LIFE}
        self.places = {u: kept for u, p in self.places.items() if (kept := dict(sorted(((a, t) for a, t in p.items() if now - t < LIFE), key=lambda x: -x[1])[:20]))}
        try:
            write_private(self.path, json.dumps({"open": self.open, "places": self.places, "old_until": self.old_until}))
        except OSError as e:                       # disque plein : c'est justement là qu'il faut pouvoir se connecter. Au redémarrage, on retapera son mot de passe
            log("Sessions non enregistrées : {0}", reason(e))

    def start(self, user: str, ip: str) -> str:
        sid, now = secrets.token_urlsafe(24), time.time()
        with self.lock:
            self.open[self._key(sid)] = {"user": user, "born": now, "seen": now, "sure": now, "ip": place(ip)}
            self.places.setdefault(user, {})[place(ip)] = now
            self._save()
        return sid

    def valid(self, sid, user: str) -> bool:
        now = time.time()
        with self.lock:
            x = self.open.get(self._key(sid)) if sid else None
            if not x or x["user"] != user or now - x["seen"] >= SLEEP or now - x["born"] >= LIFE:
                return False
            if now - x["seen"] > 600:              # inutile d'écrire sur le disque à chaque requête
                x["seen"] = now
                self._save()
            return True

    def trusts(self, user: str, ip: str) -> bool:
        return place(ip) in self.places.get(user, {})

    def sure(self, sid) -> bool:
        """Le mot de passe de cette session vient-il d'être donné ?"""
        x = self.open.get(self._key(sid)) if sid else None
        return bool(x) and 0 <= time.time() - x["sure"] < SURE

    def confirm(self, sid) -> bool:
        with self.lock:
            x = self.open.get(self._key(sid)) if sid else None
            if x:
                x["sure"] = time.time()
                self._save()
            return bool(x)

    def end(self, sid) -> None:
        with self.lock:
            if sid and self.open.pop(self._key(sid), None):
                self._save()

    def others(self, sid, user: str) -> list[dict]:
        """Autres sessions ouvertes de ce compte."""
        now, mine = time.time(), self._key(sid)
        with self.lock:
            return [{"ip": x["ip"], "born": x["born"], "seen": x["seen"]} for k, x in self.open.items() if x["user"] == user and k != mine and now - x["seen"] < SLEEP]

    def end_others(self, sid, user: str) -> None:
        with self.lock:
            mine = self._key(sid)
            self.open = {k: x for k, x in self.open.items() if x["user"] != user or k == mine}
            self._save()


# --------------------------------------------------------------------------
# Taille des requêtes
# --------------------------------------------------------------------------

STRANGER, USUAL = 64 * 1024, 8 * 1024 * 1024      # octets : sans session ; connecté, partout sauf pour importer
CROWDED = 300                                     # connexions ouvertes à partir desquelles les silencieuses sont fermées


# Réglages du serveur web. Un terminal ouvert occupe un fil en permanence, il en faut donc pour les pages en plus.
# Les en-têtes X-Forwarded-* arrivent tels quels : web.py ne croit que ceux des reverse proxies déclarés.
WAITRESS = dict(threads=24, ident=None, max_request_body_size=LIMIT + STRANGER, connection_limit=500, channel_timeout=30, asyncore_use_poll=True,
                clear_untrusted_proxy_headers=False)


def limited_channel(allowed):
    """Le serveur web range chaque requête sur le disque avant de la donner à HomeNetwork : la taille se vérifie donc dès l'en-tête.

    allowed(chemin, cookie) : nombre d'octets permis.
    """
    from waitress.channel import HTTPChannel
    from waitress.parser import HTTPRequestParser

    class Parser(HTTPRequestParser):
        def parse_header(self, header_plus):
            super().parse_header(header_plus)
            try:
                most = allowed(self.path, self.headers.get("COOKIE", ""))
            except Exception:                      # ici, une erreur couperait la connexion sans rien dire
                most = STRANGER
            if most < self.adj.max_request_body_size:
                self.adj = copy.copy(self.adj)
                self.adj.max_request_body_size = most

    class Channel(HTTPChannel):
        parser_class = Parser

        def __init__(self, server, *args, **kw):
            super().__init__(server, *args, **kw)
            # Sans cela, une centaine de connexions muettes suffiraient à rendre l'interface injoignable.
            if len(server.active_channels) > CROWDED:
                now = time.time()
                silent = [c for c in list(server.active_channels.values()) if c is not self and not c.requests
                          and (now - c.last_activity > 5 or c.request is not None and now - c.creation_time > 60)]
                for c in sorted(silent, key=lambda c: c.last_activity)[:50]:
                    c.handle_close()
    return Channel
