"""Présence des machines : une question régulière à toutes les adresses des réseaux DHCP.

Un passage se fait en deux temps, depuis le serveur et dans un fil à part (l'état reste
exact même quand personne ne regarde la page) :

  1. ARP, sur les réseaux où le serveur est branché directement. C'est la question « qui a
     cette adresse ? », à laquelle toute machine IPv4 doit répondre pour communiquer, y
     compris celles qui ignorent le ping. La réponse donne aussi son adresse MAC ;
  2. ping des machines trouvées, pour le temps de réponse, et des adresses hors de portée d'ARP.

Trois états :

  up    a répondu au dernier passage, en ARP ou au ping ;
  lost  répondait avant, ne répond plus depuis moins de GRACE secondes ;
  down  ne répond plus depuis plus longtemps.

Une adresse absente de la liste n'a jamais répondu depuis le démarrage de HomeNetwork.

Les machines surveillées (une cloche, ou un port surveillé) sont en plus mesurées chaque minute par watch.py, quelle que soit la fréquence
des passages. note() reporte ces mesures ici : le plan et les alertes disent donc toujours la même chose.
"""
from __future__ import annotations

import ipaddress
import json
import os
import select
import socket
import struct
import threading
import time

from .conf import Config, ConfError, networks, reservations
from .devices import Book
from .system import run
from .update import read_json, write_private
from .lang import T, reason

GRACE = 600                    # orange pendant dix minutes, puis gris
INTERVALS = (0, 10, 30, 60, 120, 300, 600, 1800)      # secondes ; 0 = à la demande
MAX_HOSTS = 1024               # adresses vérifiées, quand les réseaux viennent des plages DHCP
MOST = 2048                    # au plus, quand on les choisit
PROXY = 16                     # une MAC qui répond pour autant d'adresses parle au nom des autres


def _checksum(data: bytes) -> int:
    total = sum(struct.unpack(f">{len(data) // 2}H", data))
    total = (total >> 16) + (total & 0xFFFF)
    return ~(total + (total >> 16)) & 0xFFFF


def ping_all(hosts: list[str], wait: float = 1.0, rounds: int = 2) -> dict[str, float]:
    """Ping de toutes les adresses à la fois. Renvoie {adresse: temps en ms} pour celles qui répondent.

    Un second essai est envoyé aux muettes : un seul paquet perdu ne fait pas passer une machine en orange.
    """
    try:
        sock = socket.socket(socket.AF_INET, socket.SOCK_RAW, socket.IPPROTO_ICMP)
    except PermissionError:
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM, socket.IPPROTO_ICMP)
    token, ident = os.urandom(8), struct.unpack(">H", os.urandom(2))[0]
    missing, sent, found = set(hosts), {}, {}

    def collect(until: float) -> None:
        while missing:
            left = until - time.monotonic()
            if left <= 0 or not select.select([sock], [], [], left)[0]:
                return
            try:
                data, (source, _) = sock.recvfrom(2048)
            except OSError:
                continue
            # Réponse d'écho (type 0) portant notre jeton, venue d'une adresse interrogée.
            start = (data[0] & 15) * 4 if data and data[0] >> 4 == 4 else 0
            if source in missing and data[start:start + 1] == b"\0" and data[start + 8:start + 16] == token:
                found[source] = round((time.monotonic() - sent[source]) * 1000, 1)
                missing.discard(source)

    with sock:
        sock.setblocking(False)
        for seq in range(rounds):
            head = struct.pack(">BBHHH", 8, 0, 0, ident, seq)
            packet = head[:2] + struct.pack(">H", _checksum(head + token)) + head[4:] + token
            for i, host in enumerate(sorted(missing)):
                sent[host] = time.monotonic()
                try:
                    sock.sendto(packet, (host, 0))
                except OSError:
                    pass                       # réseau injoignable, file pleine : comptée comme muette
                if i % 16 == 15:               # petit étalement, pour ne pas inonder le réseau
                    collect(time.monotonic() + 0.01)
            collect(time.monotonic() + wait)
    return found


def interfaces() -> list[dict]:
    """Réseaux Ethernet ou Wi-Fi où ce serveur est branché directement, avec son adresse dans chacun."""
    out = []
    try:
        for itf in json.loads(run(["ip", "-j", "addr"])[1] or "[]"):
            if itf.get("link_type") != "ether" or "UP" not in itf.get("flags", []) or "NOARP" in itf["flags"]:
                continue
            for a in itf.get("addr_info", []):
                if a.get("family") == "inet":
                    net = ipaddress.IPv4Network(f"{a['local']}/{a['prefixlen']}", strict=False)
                    out.append({"name": itf["ifname"], "mac": itf["address"], "ip": a["local"], "net": net})
    except (ValueError, KeyError):
        pass
    return out


def arp_all(itf: dict, hosts: list[str], wait: float = 0.7, rounds: int = 3) -> dict[str, list[str]]:
    """Demande en ARP qui détient chaque adresse. Renvoie {adresse: [MAC, ...]}.

    Deux MAC pour une même adresse trahissent un conflit : on écoute donc jusqu'au bout,
    sans s'arrêter à la première réponse.
    """
    mac, kind = bytes.fromhex(itf["mac"].replace(":", "")), 0x0806
    head = b"\xff" * 6 + mac + struct.pack(">HHHBBH", kind, 1, 0x0800, 6, 4, 1) + mac + socket.inet_aton(itf["ip"])
    wanted, found = set(hosts), {}
    with socket.socket(socket.AF_PACKET, socket.SOCK_RAW, socket.htons(kind)) as sock:
        sock.bind((itf["name"], kind))
        sock.setblocking(False)

        def collect(until: float) -> None:
            while (left := until - time.monotonic()) > 0 and select.select([sock], [], [], left)[0]:
                try:
                    data = sock.recv(128)
                except OSError:
                    continue
                if len(data) < 42 or data[20:22] != b"\0\2":          # 2 : réponse
                    continue
                source, owner = socket.inet_ntoa(data[28:32]), data[22:28]
                if source in wanted and owner != mac:
                    macs = found.setdefault(source, [])
                    if (text := owner.hex(":")) not in macs and len(macs) < 4:
                        macs.append(text)

        for _ in range(rounds):
            for i, host in enumerate(h for h in hosts if h not in found):
                try:
                    sock.send(head + b"\0" * 6 + socket.inet_aton(host) + b"\0" * 18)
                except OSError:
                    pass
                if i % 16 == 15:
                    collect(time.monotonic() + 0.01)
            collect(time.monotonic() + wait)
    return found


def neighbours(targets: list[str]) -> tuple[dict[str, list[str]], set[str]]:
    """MAC de chaque machine trouvée en ARP, et adresses où l'on est sûr qu'il n'y a personne."""
    macs: dict[str, list[str]] = {}
    empty: set[str] = set()
    nets = interfaces()
    own = {n["ip"] for n in nets}                  # on ne se répond pas à soi-même en ARP
    for itf in nets:
        hosts = [ip for ip in targets if ip not in own and ip not in macs and ipaddress.ip_address(ip) in itf["net"]]
        try:
            found = arp_all(itf, hosts) if hosts else {}
        except OSError:                            # droits insuffisants, carte débranchée : le ping prend le relais
            continue
        # Certains routeurs répondent à la place des autres (« proxy ARP ») : leur réponse ne prouve rien.
        count: dict[str, int] = {}
        for answer in found.values():
            for m in answer:
                count[m] = count.get(m, 0) + 1
        real = {ip: kept for ip, answer in found.items() if (kept := [m for m in answer if count[m] < PROXY])}
        macs.update(real)
        if found:
            empty.update(ip for ip in hosts if ip not in found)
    return macs, empty - set(macs)


def parse_scope(text) -> tuple[int, int, str]:
    """« 192.168.1.0/25 » ou « 192.168.1.10-192.168.1.99 » : première adresse, dernière, et texte remis au propre."""
    text = str(text or "").strip()
    try:
        if "/" in text:
            net = ipaddress.IPv4Network(text, strict=False)
            first, last, clean = net[0], net[-1], str(net)
        else:
            a, _, b = text.partition("-")
            first, last = ipaddress.IPv4Address(a.strip()), ipaddress.IPv4Address(b.strip() or a.strip())
            clean = f"{first}-{last}"
    except ValueError:
        raise ConfError(T("« {0} » n'est pas un réseau valide. Exemples : 192.168.1.0/24, ou 192.168.1.10-192.168.1.99.", text)) from None
    if first > last:
        raise ConfError(T("{0} – {1} est à l'envers.", first, last))
    if any(not a.is_private or a.is_loopback or a.is_link_local or a.is_unspecified for a in (first, last)):
        raise ConfError(T("{0} – {1} n'est pas une adresse de réseau privé (192.168.x.x, 10.x.x.x ou 172.16 à 172.31).", first, last))
    # « .1 à .254 », c'est le réseau entier : on l'écrit et on l'affiche comme tel. En dessous d'un /24, la limite pourrait être une vraie machine.
    size = int(last) - int(first) + 3
    if "-" in clean and size >= 256 and size & (size - 1) == 0 and (int(first) - 1) % size == 0:
        clean = f"{ipaddress.IPv4Address(int(first) - 1)}/{33 - size.bit_length()}"
        first, last = first - 1, last + 1
    return int(first), int(last), clean


class Presence:
    def __init__(self, store):
        self.store = store
        self.book = Book(os.path.join(store.s["state_dir"], "devices.json"))
        self.file = os.path.join(store.s["state_dir"], "presence.json")
        saved = read_json(self.file) or {}
        self.interval = saved["interval"] if saved.get("interval") in INTERVALS else 60
        self.scope: list[str] = saved.get("scope", [])         # réseaux choisis ; vide : ceux où dnsmasq distribue des adresses
        self.covered: list[tuple[int, int]] | None = None      # adresses vérifiées, en intervalles
        self.hosts: dict[str, dict] = {}
        self.apart: dict[str, dict] = {}       # machines surveillées qui ne sont pas parmi les adresses vérifiées
        self.vouched: set[str] = set()         # machines surveillées qui ignorent le ping, mais dont un port répond : elles sont donc en ligne
        self.change = threading.Lock()         # un passage et une mesure de la surveillance peuvent finir en même temps
        self.last = 0.0
        self.began, self.took = 0.0, 4.0       # début du passage en cours ; durée du précédent, pour en montrer l'avancement
        self.error = ""
        self.lock = threading.Lock()
        self.wake = threading.Event()
        self.after = lambda: None              # suite de chaque passage : les ports surveillés

    def views(self, conf: Config) -> list[dict]:
        """Réseaux affichés et vérifiés : première et dernière adresse, et celles qu'aucune machine ne peut porter."""
        dhcp = [n["net"] for n in networks(conf)]
        if not self.scope:
            # Sans DHCP ici, les réseaux où ce serveur est branché.
            dhcp = dhcp or sorted({x["net"] for x in interfaces() if 4 <= x["net"].num_addresses <= MAX_HOSTS})
            return [{"label": str(n), "first": int(n[0]), "last": int(n[-1]), "edges": [int(n[0]), int(n[-1])]} for n in dhcp]
        out, known = [], {*dhcp, *(x["net"] for x in interfaces())}
        for text in self.scope:
            first, last, label = parse_scope(text)
            # Un /25 choisi dans un réseau /24 : son adresse .127 est une machine comme une autre.
            edges = {int(a) for n in known if n.prefixlen < 31 for a in (n[0], n[-1])}
            if "/" in label and last - first > 1 and not any(int(n[0]) <= first and last <= int(n[-1]) for n in known):
                edges |= {first, last}
            out.append({"label": label, "first": first, "last": last, "edges": sorted(e for e in edges if first <= e <= last)})
        return out

    def targets(self, conf: Config) -> list[str]:
        out: dict[int, None] = {}
        most = MOST if self.scope else MAX_HOSTS
        for v in self.views(conf):
            if not self.scope and v["last"] - v["first"] >= 65536:
                continue
            for a in range(v["first"], v["last"] + 1):
                if len(out) >= most:
                    break
                if a not in v["edges"]:
                    out[a] = None
        self.covered = []
        for a in sorted(out):
            if self.covered and self.covered[-1][1] == a - 1:
                self.covered[-1] = (self.covered[-1][0], a)
            else:
                self.covered.append((a, a))
        return [str(ipaddress.IPv4Address(a)) for a in out]

    def ranges(self) -> list[tuple[int, int]]:
        if self.covered is None:
            self.targets(self.store.config(live=True))
        return self.covered or []

    def watches(self, ip: str) -> bool:
        """Cette adresse fait-elle partie de celles qu'on vérifie ?"""
        return ":" not in ip and any(a <= int(ipaddress.IPv4Address(ip)) <= b for a, b in self.ranges())

    @staticmethod
    def _next(old: dict | None, up: bool, ms: float | None, macs: list[str], now: float) -> dict:
        """État suivant d'une machine. « since » est la date du dernier changement, « at » celle de la mesure."""
        if up:
            return {"up": True, "since": old["since"] if old and old["up"] else now, "ms": ms, "macs": macs, "at": now}
        return {"up": False, "since": old["since"] if old and not old["up"] else now, "ms": None, "macs": old["macs"] if old else [], "at": now}

    def record(self, targets: list[str], found: dict[str, float], now: float, macs: dict[str, list[str]] | None = None) -> None:
        """Reporte le résultat d'un passage complet."""
        hosts, macs = {}, macs or {}
        with self.change:
            for ip in targets:
                old, up = self.hosts.get(ip), ip in found or ip in macs or ip in self.vouched
                if up or old:
                    hosts[ip] = self._next(old, up, found.get(ip), macs.get(ip, []), now)
            self.hosts, self.last = hosts, now

    def note(self, ips: list[str], found: dict[str, float], macs: dict[str, list[str]], now: float, expected: set[str]) -> None:
        """Reporte la mesure de quelques machines surveillées. « expected » : celles dont le silence veut dire qu'elles sont hors ligne, même jamais vues."""
        with self.change:
            hosts, apart = dict(self.hosts), {ip: x for ip, x in self.apart.items() if not self.watches(ip)}
            for ip in ips:
                old, up = self.find(ip), ip in found or ip in macs or ip in self.vouched
                if up or old or ip in expected:
                    # Vue au ping seulement : ses cartes réseau restent celles du dernier passage en ARP.
                    (hosts if self.watches(ip) else apart)[ip] = self._next(old, up, found.get(ip), macs.get(ip) or (old or {}).get("macs", []), now)
            self.hosts, self.apart = hosts, apart

    def keep(self, ips: list[str]) -> None:
        """Les machines surveillées, maintenant : hors des adresses vérifiées, on ne retient plus rien des autres."""
        with self.change:
            self.apart = {ip: x for ip, x in self.apart.items() if ip in ips}

    def find(self, ip: str) -> dict | None:
        """Dernière mesure d'une machine. Rien : jamais vue depuis le démarrage."""
        return self.hosts.get(ip) or self.apart.get(ip)

    def scan(self) -> None:
        asked = time.time()
        with self.lock:
            if self.last >= asked:             # un autre passage vient de finir pendant l'attente
                return
            self.began = time.time()
            try:
                conf = self.store.config(live=True)
                targets = self.targets(conf)
                macs, empty = neighbours(targets)
                rest = [ip for ip in targets if ip not in empty]
                self.record(targets, ping_all(rest) if rest else {}, time.time(), macs)
                self.error = ""
                self.book.observe(macs, self.store.leases(), reservations(conf), time.time())
                self.took = max(0.5, time.time() - self.began)
            except OSError as e:
                self.error = T("Vérification impossible depuis ce serveur : {0}.", reason(e))

    def forget(self, ip: str) -> None:
        """On ne s'attend plus à voir cette adresse : elle redevient une case vide."""
        with self.change:
            self.hosts, self.apart = ({k: x for k, x in table.items() if k != ip} for table in (self.hosts, self.apart))

    def status(self) -> dict:
        now = time.time()
        return {"interval": self.interval, "last": self.last, "now": now, "error": self.error, "busy": self.lock.locked(), "elapsed": max(0.0, now - self.began), "took": self.took, "ranges": self.ranges(), "hosts": {
            ip: {"state": "up" if h["up"] else "lost" if now - h["since"] < GRACE else "down",
                 "since": h["since"], "ms": h["ms"]} for ip, h in {**self.apart, **self.hosts}.items()}}

    def set_interval(self, value) -> None:
        if value not in INTERVALS:
            raise ConfError(T("Cet intervalle n'est pas proposé."))
        self.interval = value
        self._save()

    def set_scope(self, items) -> None:
        """Adresses à afficher et à vérifier, sans rapport avec ce que le DHCP distribue."""
        found = [parse_scope(x) for x in (items if isinstance(items, list) else [])[:50]]
        size = sum(last - first + 1 for first, last, _ in found)
        if size > MOST:
            raise ConfError(T("{0} adresses au total : {1} au maximum, pour que la vérification reste rapide.", size, MOST))
        for i, (a, b, label) in enumerate(found):
            for c, d, other in found[:i]:
                if a <= d and c <= b:
                    raise ConfError(T("{0} et {1} se recouvrent.", label, other))
        self.scope = [label for *_, label in found]
        kept = set(self.targets(self.store.config(live=True)))
        with self.change:
            self.hosts = {ip: x for ip, x in self.hosts.items() if ip in kept}
        self._save()

    def _save(self) -> None:
        write_private(self.file, json.dumps({"interval": self.interval, "scope": self.scope}))
        self.wake.set()

    def start(self) -> None:
        def loop():
            while True:
                if self.interval:
                    try:
                        self.scan()
                        self.after()
                    except Exception as e:     # un fichier illisible ne doit pas arrêter la surveillance
                        self.error = T("Vérification interrompue : {0}", e)
                self.wake.wait(self.interval or None)
                self.wake.clear()
        threading.Thread(target=loop, daemon=True, name="presence").start()
