"""Surveillance : chaque service répond-il vraiment ? Et alertes, envoyées par les canaux de notify.py.

Une fois par minute, dans un fil à part :

  1. chaque service de l'accueil est ouvert à son adresse directe. Toute réponse HTTP suffit, même
     « connectez-vous » ; une erreur 5xx ou un silence comptent comme une panne ;
  2. dnsmasq et les reverse proxies sont interrogés de la même façon ;
  3. ce qui a changé depuis la dernière annonce part par chaque canal réglé (webhook, ntfy, e-mail), en un seul message par passage.

Une panne n'est annoncée qu'au deuxième échec de suite. Au premier passage, ce qui est déjà en panne ne
déclenche rien : on ne signale que les changements.
"""
from __future__ import annotations

import http.client
import json
import os
import socket
import threading
import time
import urllib.parse
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone

from .conf import ConfError
from .notify import CHANNELS, Partly, request
from .update import read_json, write_private
from .lang import N, T, later, several

EVERY, AGAIN = 60, 15          # secondes entre deux passages ; avant de vérifier une panne
WAIT = 6                       # au-delà, un service est jugé muet
DAY = 86400
SOON = 14 * DAY                # NPM renouvelle à 30 jours de la fin : à 14, le renouvellement a échoué
RETRY = (60, 120, 300, 600, 1800, 3600)
KEEP = DAY                     # un message qui n'a pas pu partir est abandonné après un jour
MOST = 200                     # messages en attente par canal

KINDS = {"service": N("Service en panne ou rétabli"), "dnsmasq": N("dnsmasq arrêté ou rétabli"), "proxy": N("Reverse proxy en panne ou rétabli"),
         "appareil": N("Nouvel appareil sur le réseau"), "certificat": N("Certificat qui expire dans moins de 14 jours"),
         "connexion": N("Essais répétés de mot de passe sur HomeNetwork"),
         "version": N("Nouvelle version de dnsmasq ou de HomeNetwork")}
LATER = ("connexion", "version")                   # arrivées après la 2.2.0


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
        # « url » et « kinds » : le format d'avant la 2.10, que les versions plus anciennes savent lire.
        self.ways: dict[str, dict] = {"webhook": {"url": saved["url"]} if saved.get("url") else saved.get("webhook", {}), "ntfy": saved.get("ntfy", {}), "mail": saved.get("mail", {})}
        self.on = [k for k in CHANNELS if self.ways[k] and saved.get("on", {}).get(k, True)]
        # Une sorte d'alerte arrivée après le dernier réglage est active : on ne l'a jamais refusée.
        seen = saved.get("all", [k for k in KINDS if k not in LATER])
        self.kinds: list[str] = [k for k in KINDS if k in saved.get("kinds", KINDS) or k not in seen]
        self.told: dict[str, dict] = past.get("told", {})          # ce qui a déjà été annoncé : id → {ok, since}
        self.queue: list[dict] = past.get("queue", [])             # messages pas encore partis, un par canal
        self.known: dict[str, str] = past.get("known", {})         # dernière adresse des serveurs d'envoi : l'arrêt de dnsmasq s'annonce sans DNS
        self.state: dict[str, dict] = {}                           # id → {ok, since, ms, why, fails}
        self.errors: dict[str, str] = {}
        self.sent: dict[str, float] = {}
        self.broken = ""                                           # la surveillance elle-même
        self.lock, self.wake = threading.Lock(), threading.Event()

    # -- réglages ------------------------------------------------------------------

    @property
    def active(self) -> bool:
        return bool(self.on)

    def settings(self) -> dict:
        """Pour l'interface : jamais de secret, seulement s'il y en a un."""
        waiting = [x.get("to", "webhook") for x in self.queue]
        return {"kinds": self.kinds, "all": [(k, T(v)) for k, v in KINDS.items()], "broken": self.broken, "channels": {k: {
            **c.shown(self.ways[k]), "on": k in self.on, "set": bool(self.ways[k]), "server": c.host(self.ways[k]) if self.ways[k] else "",
            "error": self.errors.get(k, ""), "sent": self.sent.get(k, 0), "waiting": waiting.count(k)} for k, c in CHANNELS.items()}}

    def save(self, channels: dict, kinds) -> None:
        """Un canal absent ne change pas. Éteint (« on » à faux), il garde ses réglages, sans même les contrôler."""
        fresh, on = dict(self.ways), set(self.on)
        for k, x in (channels or {}).items():
            if k not in CHANNELS or not isinstance(x, dict):
                raise ConfError(T("Ce canal d'alerte n'existe pas."))
            if x.get("on"):
                fresh[k] = CHANNELS[k].clean(x, self.ways[k])
            (on.add if x.get("on") and fresh[k] else on.discard)(k)
        with self.lock:
            for k in CHANNELS:                     # ce qui attendait de partir ailleurs n'est pas envoyé à la nouvelle adresse
                if k not in on or k in self.on and CHANNELS[k].host(fresh[k]) != CHANNELS[k].host(self.ways[k]):
                    self.queue = [q for q in self.queue if q.get("to", "webhook") != k]
                if k not in on or fresh[k] != self.ways[k]:
                    self.errors.pop(k, None)
                    self.sent.pop(k, None)
            self.ways, self.on, self.kinds = fresh, [k for k in CHANNELS if k in on], [k for k in KINDS if k in (kinds or [])]
            write_private(self.path, json.dumps({"url": fresh["webhook"].get("url", "") if "webhook" in on else "", "kinds": self.kinds, "all": list(KINDS),
                                                 "webhook": fresh["webhook"], "ntfy": fresh["ntfy"], "mail": fresh["mail"], "on": {k: k in on for k in CHANNELS}}, ensure_ascii=False))
            self._remember()

    def _remember(self) -> None:
        write_private(self.memory, json.dumps({"told": self.told, "queue": self.queue, "known": self.known}, ensure_ascii=False))

    # -- envoi -----------------------------------------------------------------------

    def where(self, host: str) -> str:
        """Adresse où joindre ce serveur. Vide : la connexion la trouvera elle-même."""
        if ip := self.resolve(host):
            return ip
        try:
            found = [x[4][0] for x in socket.getaddrinfo(host, None, type=socket.SOCK_STREAM)]
        except (OSError, UnicodeError):
            return self.known.get(host, "")        # plus de DNS, souvent parce que dnsmasq est arrêté : la dernière adresse connue
        first = next((ip for ip in found if ":" not in ip), found[0])
        if first != host:
            self.known = {**{h: a for h, a in self.known.items() if h in {CHANNELS[k].host(self.ways[k]) for k in self.on}}, host: first}
        return ""

    def post(self, channel: str, settings: dict, message: dict) -> None:
        """Envoie un message. Lève ConfError avec une explication s'il n'est pas pris."""
        way = CHANNELS[channel]
        way.send(settings, message, self.where(way.host(settings)))

    def message(self, events: list[dict]) -> dict:
        lines = [e["message"] for e in events]
        return {"source": "HomeNetwork", "host": self.hostname, "time": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                "level": "alerte" if any(not e["ok"] for e in events) else "info",
                "title": events[0]["title"] if len(events) == 1 else T("{0} événements sur le réseau", len(events)), "message": "\n".join(lines), "events": events}

    def test(self, channel: str, settings: dict) -> None:
        """Envoie un essai avec ces réglages, sans les enregistrer."""
        if channel not in CHANNELS or not isinstance(settings, dict):
            raise ConfError(T("Ce canal d'alerte n'existe pas."))
        ready = CHANNELS[channel].clean(settings, self.ways[channel])
        if not ready:
            raise ConfError(T("Indiquez l'adresse du webhook."))
        self.post(channel, ready, self.message([{"type": "essai", "ok": True, "id": "essai", "name": T("Essai"), "title": T("Essai de HomeNetwork"),
                                                 "message": T("Les alertes de HomeNetwork arrivent bien jusqu'ici.")}]))

    def flush(self) -> None:
        """Envoie les messages en attente, dans l'ordre. Un canal en panne s'arrête à son premier échec, sans retenir les autres."""
        for k in list(self.on):
            self._flush(k)

    def _flush(self, k: str) -> None:
        while mine := [x for x in self.queue if x.get("to", "webhook") == k]:
            item, settings = mine[0], self.ways[k]
            if time.time() < item["next"] or k not in self.on:
                return
            try:
                self.post(k, settings, item["message"])
                self.errors.pop(k, None)
                self.sent[k] = time.time()
            except Partly as e:
                self.errors[k], self.sent[k] = str(e), time.time()
            except Exception as e:                 # même inattendu, l'échec d'un canal ne retient ni les autres ni la surveillance
                self.errors[k] = str(e) if isinstance(e, ConfError) else T("Échec inattendu : {0}", e)
                item["tries"] += 1
                item["next"] = time.time() + RETRY[min(item["tries"], len(RETRY)) - 1]
                if time.time() - item["at"] < KEEP:
                    with self.lock:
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
            if found:
                message = self.message(found)
                for k in self.on:
                    if sum(x.get("to", "webhook") == k for x in self.queue) < MOST:
                        self.queue.append({"to": k, "message": message, "at": now, "next": 0, "tries": 0})
            if found or before != self.told:
                self._remember()
        self.flush()

    def start(self) -> None:
        def loop():
            while True:
                start = time.monotonic()
                try:
                    self.step()
                    self.broken = ""
                except Exception as e:             # la surveillance ne s'arrête pas pour un fichier illisible
                    self.broken = T("Surveillance interrompue : {0}", e)
                self.wake.wait(max(5, EVERY - (time.monotonic() - start)))
                self.wake.clear()
        threading.Thread(target=loop, daemon=True, name="watch").start()
