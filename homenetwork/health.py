"""Santé du serveur et du réseau : ce que les notifications surveillent en plus des services.

Chaque fonction renvoie (va bien, 0, explication), comme watch.look(). L'explication est donnée même quand tout va bien : la page
Notifications l'affiche, pour qu'on voie ce qui est mesuré. Un seuil a deux valeurs : celle qui déclenche, et celle, plus basse, qui rassure,
pour ne pas annoncer dix fois un disque qui hésite. La mesure lève Unknown quand elle n'a pas de sens ici : rien n'est alors annoncé.
"""
from __future__ import annotations

import ipaddress
import os
import re
import shutil
import time

from . import conf as C
from . import dnsquery
from .conf import Config, ConfError
from .lang import later

DISK, MEMORY, POOL = (90, 87), (93, 88), (90, 85)      # pour cent utilisés : alerte, retour à la normale
RIVALS = 3600                  # secondes entre deux recherches d'un autre serveur DHCP
NAMES = ("example.com", "iana.org")                    # demandés aux serveurs DNS en amont ; la réponse elle-même n'est pas regardée


class Unknown(Exception):
    """Cette mesure n'existe pas ici, ou n'a pas pu se faire."""


def over(value: float, limits: tuple[int, int], was_bad: bool) -> bool:
    return value >= limits[was_bad]


def size(n: float) -> str:
    return later("{0} Go", round(n / 1e9, 1)) if n >= 1e9 else later("{0} Mo", round(n / 1e6))


def disk(paths: list[str], was_bad: bool = False) -> tuple[bool, int, str]:
    """Le plus plein des disques dont dépendent dnsmasq et HomeNetwork."""
    found = {}
    for p in paths:
        try:
            use = shutil.disk_usage(p)
            found[os.stat(p).st_dev] = (100 * use.used / (use.used + use.free or 1), use.free)
        except OSError:
            continue
    if not found:
        raise Unknown
    used, free = max(found.values())
    return not over(used, DISK, was_bad), 0, later("{0} % utilisés, {1} libres", round(used), size(free))


def memory(was_bad: bool = False, path: str = "/proc/meminfo") -> tuple[bool, int, str]:
    try:
        with open(path, encoding="ascii") as f:
            rows = {k: int(v.split()[0]) * 1024 for k, _, v in (r.partition(":") for r in f) if v.strip()}
        total, free = rows["MemTotal"], rows["MemAvailable"]
        used = 100 * (total - free) / total
    except (OSError, KeyError, ValueError, ZeroDivisionError):
        raise Unknown from None
    return not over(used, MEMORY, was_bad), 0, later("{0} % utilisés, {1} libres", round(used), size(free))


def pool(conf: Config, leases: list[dict], now: float, was_bad: bool = False) -> tuple[bool, int, str]:
    """La plage DHCP la plus remplie. Une adresse réservée n'est pas disponible pour un nouvel appareil."""
    number = lambda ip: int(ipaddress.IPv4Address(ip))  # noqa: E731
    taken = {number(le["ip"]) for le in leases if not le["v6"] and (not le["expires"] or le["expires"] > now)}
    taken |= {number(r["ip"]) for r in C.reservations(conf) if r["ip"] and ":" not in r["ip"]}
    rows = []
    for net in C.networks(conf):
        for first, last in net["pools"]:
            a, b = number(first), number(last)
            if b >= a:
                count = sum(a <= x <= b for x in taken)
                rows.append((100 * count / (b - a + 1), count, b - a + 1, first, last))
    if not rows:
        raise Unknown
    used, count, whole, first, last = max(rows)
    return not over(used, POOL, was_bad), 0, later("{0} adresses prises sur {1}, de {2} à {3}", count, whole, first, last)


def upstream(conf: Config, own: set[str]) -> list[tuple[str, int]]:
    """Serveurs DNS auxquels dnsmasq transmet ce qu'il ne connaît pas. Lui-même n'en est pas un ; un autre programme de cette machine, sur un autre port, oui."""
    port = conf.first("port") or ""
    mine = int(port) if port.isdigit() else 53
    found = []
    for ln in conf.get("server"):
        addr = C.parse_server(ln)
        m = re.fullmatch(r"([0-9a-fA-F.:]+)(?:#(\d+))?(?:@.*)?", addr["addr"]) if not addr["domain"] else None
        if m:
            found.append((m[1], int(m[2] or 53)))
    if not conf.has("no-resolv"):
        try:
            with open(conf.first("resolv-file") or "/etc/resolv.conf", encoding="utf-8", errors="replace") as f:
                found += [(r.split()[1].split("%")[0], 53) for r in f if r.startswith("nameserver") and len(r.split()) > 1]
        except OSError:
            pass
    return [x for x in dict.fromkeys(found) if x[1] != mine or x[0] not in own and not x[0].startswith("127.") and x[0] != "::1"]


def internet_dns(servers: list[tuple[str, int]], ask=dnsquery.query) -> tuple[bool, int, str]:
    """Il suffit qu'un seul réponde. « SERVFAIL » n'est pas une réponse : il n'a lui-même joint personne."""
    if not servers:
        raise Unknown
    for name in NAMES:
        for server, port in servers[:4]:
            start = time.perf_counter()
            try:
                if ask(name, "A", server, port, timeout=2)["rcode"] not in ("SERVFAIL", "REFUSED"):
                    return True, round((time.perf_counter() - start) * 1000), later("{0} répond", server)
            except (OSError, ValueError, IndexError):
                continue
    return False, 0, later("aucune réponse de {0}", ", ".join(s for s, _ in servers[:4]))


class Rivals:
    """Un autre serveur DHCP sur le réseau, cherché une fois par heure : c'est une vraie demande, envoyée à tous."""

    def __init__(self, search):
        self.search, self.at, self.found = search, 0.0, None

    def look(self) -> tuple[bool, int, str]:
        if not self.at or time.monotonic() - self.at > RIVALS:
            self.at = time.monotonic()
            try:
                self.found = [x["server"] for x in self.search()]
            except ConfError:
                self.found = None
        if self.found is None:
            raise Unknown
        return (False, 0, later("{0} répond aussi", ", ".join(self.found))) if self.found else (True, 0, later("aucun autre serveur"))


def boot() -> str:
    """Ce qui change à chaque démarrage : celui de la machine, ou du conteneur, qui garde alors le noyau de son hôte."""
    try:
        with open("/proc/sys/kernel/random/boot_id", encoding="ascii") as a, open("/proc/1/stat", encoding="utf-8", errors="replace") as b:
            return a.read().strip() + ":" + b.read().rpartition(")")[2].split()[19]
    except (OSError, IndexError):
        return ""
