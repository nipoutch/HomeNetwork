"""Surveillance : chaque service répond-il vraiment ? Et alertes, envoyées par les canaux de notify.py.

Une fois par minute, dans un fil à part :

  1. « survey » mesure les ports et les machines surveillés, et range le résultat là où l'interface le lit (ports.py, presence.py) ;
  2. chaque service de l'accueil est ouvert à son adresse directe. Toute réponse HTTP suffit, même
     « connectez-vous » ; une erreur 5xx ou un silence comptent comme une panne ;
  3. dnsmasq et les reverse proxies sont interrogés de la même façon ;
  4. « standing » dit ce qui est en panne, pour le bandeau ; ce qui a changé depuis la dernière annonce part par chaque canal réglé
     (webhook, ntfy, e-mail), en un seul message par passage.

Une panne est confirmée au deuxième échec de suite, quinze secondes après le premier. Le bandeau la montre aussitôt ; l'alerte part au même
moment, ou après le délai choisi (« waits »), compté depuis le premier échec. Une coupure plus courte n'est pas annoncée, son retour non plus.
Au premier passage, ce qui est déjà en panne ne déclenche pas d'alerte : on n'annonce que les changements.

Une mesure faite ailleurs (passage de présence, test à la main) qui dit autre chose que la surveillance la réveille : voir glance().
"""
from __future__ import annotations

import errno
import http.client
import json
import os
import socket
import threading
import time
import urllib.parse
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone

from .conf import ConfError, check_int, check_ip
from .health import Unknown
from .notify import CHANNELS, Partly, request
from .update import read_json, write_private
from .lang import N, T, again, later, reason, several

EVERY, AGAIN = 60, 15          # secondes entre deux passages ; avant de vérifier une panne
WAIT = 6                       # au-delà, un service est jugé muet
DAY = 86400
SOON = 14 * DAY                # NPM renouvelle à 30 jours de la fin : à 14, le renouvellement a échoué
RETRY = (60, 120, 300, 600, 1800, 3600)
KEEP = DAY                     # un message qui n'a pas pu partir est abandonné après un jour
MOST = 200                     # messages en attente par canal

# Ce qui peut être annoncé, rassemblé comme sur la page Notifications : identifiant, nom, et ce qui le déclenche.
GROUPS = [
    (N("DNS et DHCP"), [
        ("dnsmasq", N("dnsmasq arrêté ou rétabli"), N("Le réseau n'a plus de noms ni d'adresses.")),
        ("amont", N("DNS d'Internet sans réponse, puis rétabli"), N("dnsmasq tourne, mais les serveurs DNS d'Internet qu'il interroge ne répondent plus.")),
        ("plage", N("Plage DHCP presque pleine"), N("À partir de 90 % d'adresses prises.")),
        ("dhcp", N("Un autre serveur DHCP répond"), N("Souvent celui de la box, après une mise à jour. Cherché chaque heure.")),
        ("conflit", N("Conflit d'adresse"), N("Deux cartes réseau répondent à la même adresse."))]),
    (N("Ce serveur"), [
        ("disque", N("Disque presque plein"), N("À partir de 90 %. Un disque plein empêche dnsmasq de noter ses baux.")),
        ("memoire", N("Mémoire presque pleine"), N("À partir de 93 %.")),
        ("redemarrage", N("Le serveur a redémarré"), N("Coupure de courant, mise à jour de Proxmox…")),
        ("version", N("Nouvelle version de dnsmasq ou de HomeNetwork"), ""),
        ("connexion", N("Essais répétés de mot de passe sur HomeNetwork"), "")]),
    (N("Réseau"), [
        ("machine", N("Machine hors ligne, puis de nouveau en ligne"), N("Celles que vous choisissez plus bas.")),
        ("port", N("Port fermé ou sans réponse, puis rétabli"), N("Ceux que vous choisissez plus bas.")),
        ("appareil", N("Nouvel appareil sur le réseau"), "")]),
    (N("Services publiés"), [
        ("service", N("Service en panne ou rétabli"), N("Ceux que vous choisissez plus bas, sur une machine dont un port est surveillé.")),
        ("proxy", N("Reverse proxy en panne ou rétabli"), ""),
        ("certificat", N("Certificat qui expire dans moins de 14 jours"), "")])]
KINDS = {k: label for _, rows in GROUPS for k, label, _ in rows}
LATER = ("connexion", "version", "amont", "plage", "dhcp", "conflit", "disque", "memoire", "redemarrage", "machine", "port")      # arrivées après la 2.2.0
ONCE = 7 * DAY                 # un conflit d'adresse qui va et vient ne se redit pas avant une semaine
DELAYED = ("machine", "port", "service", "proxy", "amont")      # pannes qui suivent le délai. L'arrêt de dnsmasq s'annonce toujours tout de suite
LONGEST = 1440                 # minutes
SURE = 10                      # secondes au moins entre le premier échec et celui qui confirme la panne
CALM = 180                     # une machine qui revient a ce temps pour relancer ses services, avant qu'on parle de ses ports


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
        return False, 0, later("machine introuvable sur le réseau") if getattr(e, "errno", 0) == errno.EHOSTUNREACH else later("connexion impossible sur le port {0} ({1})", port, reason(e))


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
    return T("{0} min", minutes) if minutes < 60 else T("{0} h {1}", minutes // 60, f'{minutes % 60:02d}') if minutes < 1440 else several(minutes // 1440, T("{0} jour"), T("{0} jours"))


class Watch:
    """« subjects » donne ce qu'il faut tester : [{id, kind, name, test, quiet, tail}], « facts » le reste :
    {"new": nouveaux appareils, "certs": certificats utilisés}. « resolve » trouve une adresse sans passer par le DNS.

    Un sujet peut aussi donner : « under », l'identifiant de sa machine ; « heirs », ceux des ports pour lesquels une machine parle ; « say », ses
    propres phrases ; « first », s'il s'annonce même au premier passage ; « read », si son test relit la mesure faite par « survey » ;
    « plain », ce que le bandeau doit savoir de lui ; « same », des sujets qui disent déjà la même panne à l'écran : sa machine, le port qui le sert."""

    def __init__(self, folder: str, subjects, facts, resolve, hostname: str = "", survey=lambda wanted: None):
        self.path, self.memory = os.path.join(folder, "alerts.json"), os.path.join(folder, "alerts-state.json")
        self.subjects, self.facts, self.resolve, self.hostname, self.survey = subjects, facts, resolve, hostname, survey
        saved, past = read_json(self.path) or {}, read_json(self.memory) or {}
        # « url » et « kinds » : le format d'avant la 2.10, que les versions plus anciennes savent lire.
        self.ways: dict[str, dict] = {"webhook": {"url": saved["url"]} if saved.get("url") else saved.get("webhook", {}), "ntfy": saved.get("ntfy", {}), "mail": saved.get("mail", {})}
        self.on = [k for k in CHANNELS if self.ways[k] and saved.get("on", {}).get(k, True)]
        # Une sorte d'alerte arrivée après le dernier réglage est active : on ne l'a jamais refusée.
        seen = saved.get("all", [k for k in KINDS if k not in LATER])
        gone = [k for k in KINDS if k in seen and k not in saved.get("kinds", KINDS)]
        # Ce que chaque canal ne reçoit pas. Un canal ou une sorte d'alerte ajoutés plus tard reçoivent donc tout.
        self.off: dict[str, list[str]] = {c: saved["off"].get(c, []) if "off" in saved else gone for c in CHANNELS}
        self.bells: dict[str, dict] = saved.get("bells", {})       # adresse → {"machine": bool, "ports": [numéros]}
        # Minutes à attendre avant d'annoncer une panne : "" pour toutes, ou l'identifiant d'un sujet (« machine:IP », « port:IP:PORT », « tile:… »).
        self.waits: dict[str, int] = saved.get("waits", {})
        self.down: dict[str, float] = past.get("down", {})         # premier échec de ce qui est en panne : un redémarrage de HomeNetwork ne relance pas le délai
        self.boot: str = past.get("boot", "")                      # démarrage déjà vu (health.boot)
        self.told: dict[str, dict] = past.get("told", {})          # ce qui a déjà été annoncé : id → {ok, since}
        self.queue: list[dict] = past.get("queue", [])             # messages pas encore partis, un par canal
        self.known: dict[str, str] = past.get("known", {})         # dernière adresse des serveurs d'envoi : l'arrêt de dnsmasq s'annonce sans DNS
        self.state: dict[str, dict] = {}                           # id → {ok, since, ms, why, fails, back}
        self.standing: dict[str, dict] | None = None               # pannes en cours : id → {kind, since, why…}. None : pas encore de premier passage
        self.read: list[dict] = []                                 # sujets dont le test ne fait que relire une mesure
        self.errors: dict[str, str] = {}
        self.sent: dict[str, float] = {}
        self.broken = self.odd = ""                                # la surveillance elle-même ; ce qui a cloché pendant le passage en cours
        self.lock, self.wake = threading.Lock(), threading.Event()

    # -- réglages ------------------------------------------------------------------

    @property
    def active(self) -> bool:
        return bool(self.on)

    @property
    def kinds(self) -> list[str]:
        """Ce qu'au moins un canal réglé reçoit ; sans canal réglé, ce que recevrait le premier."""
        ways = [c for c in CHANNELS if self.ways[c]] or list(CHANNELS)
        return [k for k in KINDS if any(k not in self.off[c] for c in ways)]

    def wants(self, kind: str) -> bool:
        """Quelqu'un attend-il cette alerte ? Les mesures coûteuses ne se font que dans ce cas."""
        return any(kind not in self.off[c] for c in self.on)

    def settings(self) -> dict:
        """Pour l'interface : jamais de secret, seulement s'il y en a un."""
        waiting = [x.get("to", "webhook") for x in self.queue]
        return {"kinds": self.kinds, "broken": self.broken, "off": self.off, "waits": self.waits,
                "groups": [{"title": T(title), "kinds": [{"id": k, "label": T(label), "hint": T(hint) if hint else ""} for k, label, hint in rows]} for title, rows in GROUPS],
                "measures": {k: {"ok": x["ok"] is not False, "text": again(x["why"])} for k in ("amont", "plage", "dhcp", "disque", "memoire") if (x := self.state.get(k)) and x["why"]},
                "channels": {k: {
                    **c.shown(self.ways[k]), "on": k in self.on, "set": bool(self.ways[k]), "server": c.host(self.ways[k]) if self.ways[k] else "",
                    "error": self.errors.get(k, ""), "sent": self.sent.get(k, 0), "waiting": waiting.count(k)} for k, c in CHANNELS.items()}}

    def _write(self) -> None:
        write_private(self.path, json.dumps({
            "url": self.ways["webhook"].get("url", "") if "webhook" in self.on else "", "kinds": self.kinds, "all": list(KINDS), "webhook": self.ways["webhook"],
            "ntfy": self.ways["ntfy"], "mail": self.ways["mail"], "on": {k: k in self.on for k in CHANNELS}, "off": self.off, "bells": self.bells, "waits": self.waits}, ensure_ascii=False))

    def save(self, channels: dict | None, kinds=None) -> None:
        """Un canal absent ne change pas. Coupé (« on » à faux), il garde ses réglages, sans même les contrôler. « kinds » : ce que tous reçoivent."""
        fresh, on = dict(self.ways), set(self.on)
        for k, x in (channels if isinstance(channels, dict) else {}).items():
            if k not in CHANNELS or not isinstance(x, dict):
                raise ConfError(T("Ce canal d'alerte n'existe pas."))
            if x.get("on") and set(x) > {"on"}:
                fresh[k] = CHANNELS[k].clean(x, self.ways[k])
            (on.add if x.get("on") and fresh[k] else on.discard)(k)
        with self.lock:
            for k in CHANNELS:                     # ce qui attendait de partir ailleurs n'est pas envoyé à la nouvelle adresse
                if k not in on or k in self.on and CHANNELS[k].host(fresh[k]) != CHANNELS[k].host(self.ways[k]):
                    self.queue = [q for q in self.queue if q.get("to", "webhook") != k]
                if k not in on or fresh[k] != self.ways[k]:
                    self.errors.pop(k, None)
                    self.sent.pop(k, None)
            self.ways, self.on = fresh, [k for k in CHANNELS if k in on]
            if isinstance(kinds, (list, dict)):
                self.off = {c: [k for k in KINDS if k not in kinds] for c in CHANNELS}
            self._write()
            self._remember()

    def route(self, kind, channel, on: bool) -> None:
        """Ce canal reçoit, ou non, cette sorte d'alerte."""
        if str(kind) not in KINDS or str(channel) not in CHANNELS:
            raise ConfError(T("Ce canal d'alerte n'existe pas."))
        with self.lock:
            self.off = {**self.off, channel: [k for k in KINDS if (k == kind and not on) or (k != kind and k in self.off[channel])]}
            self._write()

    def ring(self, ip, port, on: bool) -> None:
        """Prévenir, ou non, quand cette machine (port vide) ou ce port ne répond plus."""
        ip = check_ip(str(ip or ""), 4)
        port = check_int(port, 1, 65535, T("Le numéro de port")) if port else 0
        with self.lock:
            x = self.bells.get(ip, {"machine": False, "ports": []})
            x = {"machine": bool(on), "ports": x["ports"]} if not port else {"machine": x["machine"], "ports": sorted({*x["ports"], port} if on else {*x["ports"]} - {port})}
            bells = {**{k: v for k, v in self.bells.items() if k != ip}, **({ip: x} if x["machine"] or x["ports"] else {})}
            if len(bells) > 500:
                raise ConfError(T("{0} machines surveillées au maximum.", 500))
            self.bells = bells
            self._write()

    def delay(self, key: str, minutes) -> None:
        """Attendre ce nombre de minutes avant d'annoncer une panne. « key » vide : pour tous ceux qui n'ont pas leur propre délai. « minutes » à None : comme les autres."""
        wanted = None if minutes is None else check_int(minutes, 0, LONGEST, T("Le délai"))
        with self.lock:
            waits = {**{k: v for k, v in self.waits.items() if k != key}, **({} if wanted is None else {key: wanted})}
            if len(waits) > 2000:
                raise ConfError(T("{0} délais particuliers au maximum.", 2000))
            self.waits = waits
            self._write()

    def wait_of(self, s: dict) -> int:
        """Secondes à attendre pour ce sujet : son délai, sinon celui de sa machine, sinon le délai commun.

        Une machine parle aussi pour ses ports : elle est annoncée au plus court des délais de ce qui a une cloche chez elle.
        """
        if s["kind"] not in DELAYED:
            return 0
        own = lambda *keys: next((self.waits[k] for k in (*keys, "") if k in self.waits), 0)  # noqa: E731
        ports = [own(p, s["id"]) for p in s.get("heirs", ())]
        return 60 * min([*ports, *([own(s["id"], s.get("under"))] if s["kind"] == "machine" or not ports else [])])

    def trim(self, ip: str, ports: list[int]) -> None:
        """Un port qu'on ne surveille plus n'a plus ni cloche ni délai."""
        for p in [p for p in self.bells.get(ip, {"ports": []})["ports"] if p not in ports]:
            self.ring(ip, p, False)
        for k in [k for k in self.waits if k.startswith(f"port:{ip}:") and int(k.rpartition(":")[2]) not in ports]:
            self.delay(k, None)

    def forget(self, ip: str) -> None:
        """Cette machine n'existe plus : plus de cloche ni de délai pour elle."""
        self.ring(ip, 0, False)
        if "machine:" + ip in self.waits:
            self.delay("machine:" + ip, None)

    def _remember(self) -> None:
        try:
            write_private(self.memory, json.dumps({"told": self.told, "queue": self.queue, "known": self.known, "boot": self.boot, "down": self.down}, ensure_ascii=False))
        except OSError as e:                       # disque plein : les alertes partent quand même, à commencer par celle qui le dit
            self.odd = T("L'état des alertes n'a pas pu être enregistré : {0}", reason(e))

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
        if str(channel) not in CHANNELS or not isinstance(settings, dict):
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
        def measure(s):
            try:
                return s["test"]()
            except Unknown:
                return None
            except Exception as e:                 # un test qui plante n'arrête pas les autres
                self.odd = T("{0} n'a pas pu être vérifié : {1}", s["name"], e)
                return None
        with ThreadPoolExecutor(8) as pool:
            results = list(pool.map(measure, subjects))
        now, state, down = time.time(), dict(self.state), dict(self.down)
        for s, result in zip(subjects, results):
            key = s["id"]
            old = state.get(key, {"ok": None, "since": now, "fails": 0})
            if result is None:                     # pas mesurable : on ne dit plus rien, ni bien ni mal
                state.pop(key, None)
                down.pop(key, None)
                continue
            good, ms, why = result
            fails = 0 if good else old["fails"] + 1
            if good:
                down.pop(key, None)
            else:
                down.setdefault(key, now)
            ok = True if good else False if fails > 1 and now - down[key] >= min(SURE, AGAIN) else old["ok"]
            # « back » : revenu d'une panne, et non vu pour la première fois.
            state[key] = {"ok": ok, "since": old["since"] if ok == old["ok"] else now, "ms": ms, "why": why, "fails": fails,
                          "back": old["ok"] is False if ok and not old["ok"] else bool(ok and old.get("back"))}
        self.state, self.down = state, down        # remplacés d'un bloc : l'interface les lit pendant ce temps

    def _measure(self, wanted: set[str] | None) -> None:
        try:
            self.survey(wanted)
        except Exception as e:                     # le reste (dnsmasq, services, disque) se vérifie sans elle
            self.odd = T("Les machines et les ports n'ont pas pu être vérifiés : {0}", e)

    def _hushed(self, s: dict, now: float) -> bool:
        """Un port dont la machine est hors ligne, ou vient de revenir : c'est elle qu'on annonce, pas chacun de ses ports."""
        x = self.state.get(s.get("under", ""))
        return bool(x) and (x["ok"] is False or x["fails"] > 0 or x["back"] and now - x["since"] < CALM)

    def _since(self, s: dict, now: float) -> float:
        """Début de la panne. Pour un port, pas avant le retour de sa machine : avant, c'est elle qui manquait."""
        machine = self.state.get(s.get("under", ""))
        return max(self.down.get(s["id"], now), machine["since"] if machine and machine["back"] else 0)

    def _stand(self, subjects: list[dict]) -> None:
        """Ce qui est en panne en ce moment : confirmé, et pas seulement la suite d'une autre panne.

        Les ports et les machines surveillés y sont toujours ; le reste, seulement si quelqu'un veut en être prévenu. Ce qui est annoncé est donc aussi à l'écran.
        """
        now = time.time()
        found = {s["id"]: {"kind": s["kind"], "since": self._since(s, now), "why": x["why"], "name": s["name"], **s.get("plain", {})} for s in subjects
                         if (x := self.state.get(s["id"])) and x["ok"] is False and not self._hushed(s, now)
                         and (s.get("read") or not s["quiet"] and self.wants(s["kind"]))}
        doubled = {s["id"] for s in subjects if any(k in found for k in s.get("same", ()))}
        self.standing = {k: x for k, x in found.items() if k not in doubled}

    def glance(self) -> None:
        """Une mesure vient d'être faite ailleurs. Si elle dit autre chose que la surveillance, celle-ci vérifie tout de suite, sans attendre la minute suivante."""
        for s in self.read:
            x = self.state.get(s["id"])
            try:
                if x and x["ok"] is not None and s["test"]()[0] != x["ok"]:
                    self.wake.set()
                    return
            except Unknown:
                continue

    def events(self, subjects: list[dict], facts: dict, now: float) -> list[dict]:
        """Ce qui a changé depuis la dernière annonce. Un sujet « first » s'annonce même si c'était déjà le cas au premier passage."""
        out, told = [], dict(self.told)
        for s in subjects:
            x, before = self.state.get(s["id"]), told.get(s["id"])
            if not x or x["ok"] is None or before and before["ok"] == x["ok"] or self._hushed(s, now):
                continue
            start = now if x["ok"] else self._since(s, now)
            # Les passages n'ont pas lieu à la seconde près : un délai de 5 min ne doit pas en attendre 6.
            if not x["ok"] and (before or s.get("first")) and now - start < self.wait_of(s) - EVERY / 2:
                continue
            told[s["id"]] = {"ok": x["ok"], "since": start}
            if (before or s.get("first") and not x["ok"]) and not s["quiet"]:
                name, tail = s["name"], s.get("tail", "")
                title, text = (T("{0} répond de nouveau", name), T("{0} répond de nouveau, après {1} de panne.", name, lasting(now - before['since']))) if x["ok"] \
                    else (T("{0} ne répond plus", name), (T("{0} ne répond plus depuis {1} : {2}.", name, lasting(now - start), x['why']) if now - start >= 2 * EVERY else T("{0} ne répond plus : {1}.", name, x['why'])) + (" " + tail if tail else ""))
                if "say" in s:
                    title, text = s["say"](x["ok"], x["why"], lasting(now - before["since"]) if x["ok"] and before else lasting(now - start) if now - start >= 2 * EVERY else "")
                out.append({"type": s["kind"], "ok": x["ok"], "id": s["id"], "name": name, "url": s.get("url", ""), **({"ip": s["ip"]} if s.get("ip") else {}), "title": title, "message": text})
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
        for x in facts.get("clashes", []):
            key = "conflit:" + x["ip"] + ":" + ",".join(sorted(x["macs"]))
            if key not in told:
                out.append({"type": "conflit", "ok": False, "id": key, "name": x["ip"], "ip": x["ip"], "title": T("Conflit d'adresse : {0}", x["ip"]),
                            "message": T("{0} cartes réseau répondent à l'adresse {1} : {2}. Deux machines se gênent, ou une seule est reliée deux fois au réseau.", len(x["macs"]), x["ip"], ", ".join(x["macs"]))})
                told[key] = {"ok": False, "since": now}
        ids |= {k for k, v in told.items() if k.startswith("conflit:") and now - v["since"] < ONCE}
        boot = facts.get("boot", "")
        if boot and boot != self.boot:
            if self.boot:
                out.append({"type": "redemarrage", "ok": True, "id": "redemarrage", "name": self.hostname, "title": T("Le serveur {0} a redémarré", self.hostname),
                            "message": T("Le serveur {0} a redémarré. HomeNetwork tourne de nouveau.", self.hostname)})
            self.boot = boot
        # Service retiré, appareil devenu connu : on l'oublie, pour en reparler s'il revient.
        self.told = {k: v for k, v in told.items() if k in ids}
        return out

    def step(self) -> None:
        subjects, self.odd = self.subjects(), ""
        before = (self.told, self.boot, dict(self.down))
        self.state = {s["id"]: self.state[s["id"]] for s in subjects if s["id"] in self.state}
        self.down = {s["id"]: self.down[s["id"]] for s in subjects if s["id"] in self.down}
        self.read = [s for s in subjects if s.get("read")]
        self._measure(None)
        self.run_tests(subjects)
        self._stand(subjects)
        doubtful = [s for s in subjects if (x := self.state.get(s["id"])) and x["fails"] and x["ok"] is not False]
        if doubtful:
            time.sleep(AGAIN)
            self._measure({s["id"] for s in doubtful})
            self.run_tests(doubtful)
            self._stand(subjects)                  # avant l'envoi, qui peut prendre du temps : l'écran ne doit pas être en retard sur l'alerte
        now, self.broken = time.time(), self.odd
        found = self.events(subjects, self.facts(), now)
        with self.lock:
            if found:
                for k in self.on:
                    mine = [e for e in found if e["type"] not in self.off[k]]
                    if mine and sum(x.get("to", "webhook") == k for x in self.queue) < MOST:
                        self.queue.append({"to": k, "message": self.message(mine), "at": now, "next": 0, "tries": 0})
            if found or before != (self.told, self.boot, self.down):
                self._remember()
        self.flush()
        self.broken = self.odd

    def start(self) -> None:
        def loop():
            while True:
                start = time.monotonic()
                try:
                    self.step()
                except Exception as e:             # la surveillance ne s'arrête pas pour un fichier illisible
                    self.broken = T("Surveillance interrompue : {0}", e)
                self.wake.wait(max(5, EVERY - (time.monotonic() - start)))
                self.wake.clear()
        threading.Thread(target=loop, daemon=True, name="watch").start()
