"""Surveillance : chaque service répond-il vraiment ? Et alertes envoyées à un webhook (n8n…).

Une fois par minute, dans un fil à part :

  1. chaque service de l'accueil est ouvert à son adresse directe. Toute réponse HTTP suffit, même
     « connectez-vous » ; une erreur 5xx ou un silence comptent comme une panne ;
  2. dnsmasq et les reverse proxies sont interrogés de la même façon ;
  3. ce qui a changé depuis la dernière annonce part vers le webhook, en un seul message par passage.

Une panne n'est annoncée qu'au deuxième échec de suite. Au premier passage, ce qui est déjà en panne ne
déclenche rien : on ne signale que les changements.
"""
from __future__ import annotations

import http.client
import json
import os
import re
import socket
import ssl
import threading
import time
import urllib.parse
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone

from . import VERSION
from .conf import ConfError
from .update import read_json, write_private
from .lang import N, T, later, several

EVERY, AGAIN = 60, 15          # secondes entre deux passages ; avant de vérifier une panne
WAIT = 6                       # au-delà, un service est jugé muet
DAY = 86400
SOON = 14 * DAY                # NPM renouvelle à 30 jours de la fin : à 14, le renouvellement a échoué
RETRY = (60, 120, 300, 600, 1800, 3600)
KEEP = DAY                     # un message qui n'a pas pu partir est abandonné après un jour

KINDS = {"service": N("Service en panne ou rétabli"), "dnsmasq": N("dnsmasq arrêté ou rétabli"), "proxy": N("Reverse proxy en panne ou rétabli"),
         "appareil": N("Nouvel appareil sur le réseau"), "certificat": N("Certificat qui expire dans moins de 14 jours"),
         "connexion": N("Essais répétés de mot de passe sur HomeNetwork"),
         "version": N("Nouvelle version de dnsmasq ou de HomeNetwork")}
LATER = ("connexion", "version")                   # arrivées après la 2.2.0


def request(url: str, ip: str = "", data: bytes | None = None, timeout: float = WAIT, check: bool = False) -> tuple[int, bytes]:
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
            **({"Content-Type": "application/json"} if data is not None else {})})
        res = conn.getresponse()
        return res.status, res.read(2000) if data is not None else b""
    finally:
        conn.close()


def look(url: str, ip: str = "") -> tuple[bool, float, str]:
    """(répond, temps en ms, explication) pour un service."""
    port = urllib.parse.urlsplit(url).port or (443 if url.startswith("https") else 80)
    start = time.monotonic()
    try:
        status, _ = request(url, ip)
        ms = round((time.monotonic() - start) * 1000)
        return (False, ms, later("le service répond par une erreur {0}", status)) if status >= 500 else (True, ms, "")
    except TimeoutError:
        return False, 0, later("aucune réponse sur le port {0} en {1} s", port, WAIT)
    except ConnectionRefusedError:
        return False, 0, later("rien n'écoute sur le port {0}", port)
    except socket.gaierror:
        return False, 0, later("son nom ne mène à aucune adresse")
    except (http.client.HTTPException, OSError, ValueError) as e:
        text = getattr(e, "strerror", None) or type(e).__name__
        return False, 0, {"No route to host": later("machine introuvable sur le réseau")}.get(text, later("connexion impossible sur le port {0} ({1})", port, text))


def touch(ip: str, ports: tuple[int, ...] = (443, 80)) -> tuple[bool, float, str]:
    """Un reverse proxy va bien dès qu'un de ses ports accepte une connexion."""
    start = time.monotonic()
    for port in ports:
        try:
            socket.create_connection((ip, port), WAIT / 2).close()
            return True, round((time.monotonic() - start) * 1000), ""
        except OSError:
            continue
    return False, 0, later("rien ne répond sur les ports {0} de {1}", ", ".join(map(str, ports)), ip)


def lasting(seconds: float) -> str:
    minutes = max(1, round(seconds / 60))
    return T("{0} min", minutes) if minutes < 60 else T("{0} h {1}", minutes // 60, f'{minutes % 60:02d}') if minutes < 1440 else several(minutes // 1440, "{0} jour", "{0} jours")


class Watch:
    """« subjects » donne ce qu'il faut tester : [{id, kind, name, test, quiet, tail}], « facts » le reste :
    {"new": nouveaux appareils, "certs": certificats utilisés}. « resolve » trouve une adresse sans passer par le DNS."""

    def __init__(self, folder: str, subjects, facts, resolve, hostname: str = ""):
        self.path, self.memory = os.path.join(folder, "alerts.json"), os.path.join(folder, "alerts-state.json")
        self.subjects, self.facts, self.resolve, self.hostname = subjects, facts, resolve, hostname
        saved, past = read_json(self.path) or {}, read_json(self.memory) or {}
        self.url: str = saved.get("url", "")
        # Une sorte d'alerte arrivée après le dernier réglage est active : on ne l'a jamais refusée.
        seen = saved.get("all", [k for k in KINDS if k not in LATER])
        self.kinds: list[str] = [k for k in KINDS if k in saved.get("kinds", KINDS) or k not in seen]
        self.told: dict[str, dict] = past.get("told", {})          # ce qui a déjà été annoncé : id → {ok, since}
        self.queue: list[dict] = past.get("queue", [])             # messages pas encore partis
        self.state: dict[str, dict] = {}                           # id → {ok, since, ms, why, fails}
        self.error, self.sent = "", 0.0
        self.lock, self.wake = threading.Lock(), threading.Event()

    # -- réglages ------------------------------------------------------------------

    def settings(self) -> dict:
        return {"url": self.url, "kinds": self.kinds, "all": [(k, T(v)) for k, v in KINDS.items()], "error": self.error, "sent": self.sent, "waiting": len(self.queue)}

    @staticmethod
    def clean(url) -> str:
        url = str(url or "").strip()
        if not url:
            return ""
        try:
            u = urllib.parse.urlsplit(url)
            good = u.scheme in ("http", "https") and bool(u.hostname) and (u.port is None or u.port > 0) and not re.search(r"[\s\x00-\x1f]", url)
        except ValueError:
            good = False
        if not good or len(url) > 1000:
            raise ConfError(T("L'adresse du webhook n'est pas valide. Exemple : https://n8n.exemple.fr/webhook/homenetwork"))
        if "/webhook-test/" in url:
            raise ConfError(T("C'est l'adresse d'essai de n8n : elle ne marche que quelques instants. Prenez « Production URL » dans le nœud Webhook."))
        return url

    def save(self, url, kinds) -> None:
        url = self.clean(url)
        with self.lock:
            if url != self.url:
                self.queue, self.error, self.sent = [], "", 0.0
            self.url, self.kinds = url, [k for k in KINDS if k in (kinds or [])]
            write_private(self.path, json.dumps({"url": self.url, "kinds": self.kinds, "all": list(KINDS)}))
            self._remember()

    def _remember(self) -> None:
        write_private(self.memory, json.dumps({"told": self.told, "queue": self.queue}, ensure_ascii=False))

    # -- envoi -----------------------------------------------------------------------

    def post(self, url: str, message: dict) -> None:
        """Envoie un message. Lève ConfError avec une explication si le webhook ne l'a pas pris."""
        host = urllib.parse.urlsplit(url).hostname
        try:
            status, text = request(url, self.resolve(host), json.dumps(message, ensure_ascii=False).encode(), 15, check=True)
        except ssl.SSLCertVerificationError:
            raise ConfError(T("Le certificat de {0} n'est pas reconnu. Utilisez l'adresse directe du service, en http.", host)) from None
        except (OSError, http.client.HTTPException) as e:
            raise ConfError(T("{0} est injoignable ({1}).", host, getattr(e, 'strerror', None) or e or type(e).__name__)) from None
        if status == 404 and b"webhook" in text.lower():
            raise ConfError(T("n8n ne connaît pas ce webhook : activez le workflow, et choisissez la méthode POST dans le nœud Webhook."))
        if status == 403:
            raise ConfError(T("{0} refuse l'accès (403). S'il est derrière une liste d'accès, utilisez son adresse directe.", host))
        if not 200 <= status < 300:
            raise ConfError(T("{0} a répondu une erreur {1}.", host, status) if status >= 400 else T("{0} redirige ailleurs : indiquez l'adresse finale.", host))

    def message(self, events: list[dict]) -> dict:
        lines = [e["message"] for e in events]
        return {"source": "HomeNetwork", "host": self.hostname, "time": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                "level": "alerte" if any(not e["ok"] for e in events) else "info",
                "title": events[0]["title"] if len(events) == 1 else T("{0} événements sur le réseau", len(events)), "message": "\n".join(lines), "events": events}

    def test(self, url) -> None:
        url = self.clean(url)
        if not url:
            raise ConfError(T("Indiquez l'adresse du webhook."))
        self.post(url, self.message([{"type": "essai", "ok": True, "id": "essai", "name": T("Essai"), "title": T("Essai de HomeNetwork"),
                                      "message": T("Les alertes de HomeNetwork arrivent bien jusqu'ici.")}]))

    def flush(self) -> None:
        """Envoie les messages en attente, dans l'ordre ; s'arrête au premier échec."""
        while self.queue and self.url:
            item = self.queue[0]
            if time.time() < item["next"]:
                return
            try:
                self.post(self.url, item["message"])
                self.error, self.sent = "", time.time()
            except ConfError as e:
                self.error = str(e)
                item["tries"] += 1
                item["next"] = time.time() + RETRY[min(item["tries"], len(RETRY)) - 1]
                if time.time() - item["at"] < KEEP:
                    self._remember()
                    return
            with self.lock:
                self.queue = [x for x in self.queue if x is not item]
                self._remember()

    # -- surveillance -------------------------------------------------------------------

    def run_tests(self, subjects: list[dict]) -> None:
        with ThreadPoolExecutor(8) as pool:
            results = list(pool.map(lambda s: s["test"](), subjects))
        now = time.time()
        for s, (good, ms, why) in zip(subjects, results):
            old = self.state.get(s["id"], {"ok": None, "since": now, "fails": 0})
            fails = 0 if good else old["fails"] + 1
            ok = True if good else False if fails > 1 else old["ok"]
            self.state = {**self.state, s["id"]: {"ok": ok, "since": old["since"] if ok == old["ok"] else now, "ms": ms, "why": why, "fails": fails}}

    def events(self, subjects: list[dict], facts: dict, now: float) -> list[dict]:
        """Ce qui a changé depuis la dernière annonce."""
        out, told = [], dict(self.told)
        for s in subjects:
            x, before = self.state.get(s["id"]), told.get(s["id"])
            if not x or x["ok"] is None or before and before["ok"] == x["ok"]:
                continue
            told[s["id"]] = {"ok": x["ok"], "since": now}
            if before and not s["quiet"]:
                name, tail = s["name"], s.get("tail", "")
                out.append({"type": s["kind"], "ok": x["ok"], "id": s["id"], "name": name, "url": s.get("url", ""),
                            "title": T("{0} répond de nouveau", name) if x["ok"] else T("{0} ne répond plus", name),
                            "message": T("{0} répond de nouveau, après {1} de panne.", name, lasting(now - before['since'])) if x["ok"]
                            else T("{0} ne répond plus : {1}.", name, x['why']) + (" " + tail if tail else "")})
        ids = {s["id"] for s in subjects}
        for d in facts["new"]:
            key = "mac:" + d["mac"]
            ids.add(key)
            if key not in told:
                told[key] = {"ok": True, "since": now}
                who = d["name"] or T("un appareil sans nom")
                out.append({"type": "appareil", "ok": False, "id": d["mac"], "name": who, "ip": d["ip"], "title": T("Nouvel appareil sur le réseau"),
                            "message": T("Nouvel appareil sur le réseau : {0}, {1}, MAC {2}.", who, d['ip'], d['mac'])})
        for c in facts["certs"]:
            key = f"cert:{c['id']}:{c['expires']}"
            ids.add(key)
            if key not in told and c["at"] - now < SOON:
                told[key] = {"ok": False, "since": now}
                days = int((c["at"] - now) // DAY)
                out.append({"type": "certificat", "ok": False, "id": key, "name": c["name"], "title": T("Certificat {0} bientôt expiré", c['name']),
                            "message": (several(days, T("Le certificat {1} expire dans {0} jour."), T("Le certificat {1} expire dans {0} jours."), c["name"]) if days > 0 else T("Le certificat {0} a expiré.", c['name']) if days < 0
                                        else T("Le certificat {0} expire aujourd'hui.", c['name'])) + " " + T("NPM aurait dû le renouveler : regardez dans sa page Certificats.")})
        for x in facts.get("logins", []):
            key = "essais:" + x["id"]
            ids.add(key)
            if key not in told:
                told[key] = {"ok": False, "since": now}
                out.append({"type": "connexion", "ok": False, "id": key, "name": x["ip"], "ip": x["ip"], "title": T("Essais de mot de passe sur HomeNetwork"),
                            "message": T("{0} codes à six chiffres refusés depuis {1} (compte « {2} »). Si ce n'est pas vous, quelqu'un connaît le mot de passe : changez-le.", x['fails'], x['ip'], x['name'])
                            if x.get("code") else T("{0} mots de passe refusés depuis {1} (compte « {2} »). Cette adresse doit maintenant attendre entre deux essais.", x['fails'], x['ip'], x['name'])})
        for x in facts.get("versions", []):
            key = "version:" + x["id"]
            ids.add(key)
            if key not in told:
                told[key] = {"ok": True, "since": now}
                out.append({"type": "version", "ok": True, "id": key, "name": x["name"], "title": x["title"], "message": x["message"]})
        # Service retiré, appareil devenu connu : on l'oublie, pour en reparler s'il revient.
        self.told = {k: v for k, v in told.items() if k in ids}
        return [e for e in out if e["type"] in self.kinds]

    def step(self) -> None:
        subjects = self.subjects()
        self.state = {s["id"]: self.state[s["id"]] for s in subjects if s["id"] in self.state}
        self.run_tests(subjects)
        doubtful = [s for s in subjects if self.state[s["id"]]["fails"] == 1]
        if doubtful and not self.wake.wait(AGAIN):
            self.run_tests(doubtful)
        before, now = self.told, time.time()
        found = self.events(subjects, self.facts(), now)
        with self.lock:
            if found and self.url:
                self.queue.append({"message": self.message(found), "at": now, "next": 0, "tries": 0})
            if found or before != self.told:
                self._remember()
        self.flush()

    def start(self) -> None:
        def loop():
            while True:
                start = time.monotonic()
                try:
                    self.step()
                except Exception as e:             # la surveillance ne s'arrête pas pour un fichier illisible
                    self.error = T("Surveillance interrompue : {0}", e)
                self.wake.wait(max(5, EVERY - (time.monotonic() - start)))
                self.wake.clear()
        threading.Thread(target=loop, daemon=True, name="watch").start()
