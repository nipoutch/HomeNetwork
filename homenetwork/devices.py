"""Carnet des appareils : chaque adresse MAC déjà vue sur le réseau.

Il sert à signaler un nouvel appareil et à se souvenir des machines en IP fixe que
dnsmasq ne connaît pas. Il est gardé dans /var/lib/homenetwork/devices.json :

  {mac: {first, last, ip, name, ips, known}}

« ips » liste les adresses que la machine occupe sans bail ni réservation.
Au tout premier passage, ce qui est déjà là est considéré comme connu.
"""
from __future__ import annotations

import ipaddress
import json
import threading

from .update import read_json, write_private
from .lang import T

DAY = 86400
RECENT = 30 * DAY              # une IP fixe non déclarée reste affichée un mois après sa dernière réponse
KEEP = 180 * DAY               # au-delà, l'appareil est oublié
MOST = 4000                    # appareils retenus : quelqu'un peut en inventer autant qu'il veut sur le réseau
SAVE_EVERY = 3600              # « vu pour la dernière fois » n'est écrit sur le disque qu'une fois par heure


def norm_mac(mac: str) -> str:
    """« 1-3C:2:FB:10:9A:07 » et « 3c:02:fb:10:9a:07 » désignent la même carte."""
    return ":".join(part.zfill(2) for part in mac.lower().split("-")[-1].split(":"))


def is_random(mac: str) -> bool:
    """MAC choisie par un logiciel (téléphone en adresse privée, machine virtuelle) et non par un fabricant."""
    try:
        return bool(int(mac[:2], 16) & 2)
    except ValueError:                             # joker « * » d'un bail fixe
        return False


class Book:
    def __init__(self, path: str):
        self.path = path
        self.lock = threading.Lock()
        saved = read_json(path)
        self.data: dict[str, dict] | None = saved if isinstance(saved, dict) else None      # None : rien d'appris
        self.saved = 0.0

    def _save(self, now: float) -> None:
        write_private(self.path, json.dumps(self.data, ensure_ascii=False))
        self.saved = now

    def observe(self, answers: dict[str, list[str]], leases: list[dict], fixed: list[dict], now: float) -> None:
        """Note ce qui vient d'être vu : réponses ARP {ip: [mac]}, baux en cours, baux fixes déclarés."""
        declared = {norm_mac(m) for r in fixed for m in r["macs"]}
        managed = {r["ip"] for r in fixed} | {le["ip"] for le in leases}
        seen = {norm_mac(le["mac"]): (le["ip"], le["name"]) for le in leases if le["mac"]}
        answered: dict[str, list[str]] = {}        # mac -> adresses occupées sans bail ni réservation
        for ip, macs in answers.items():
            for mac in macs:
                seen.setdefault(mac, (ip, ""))
                answered.setdefault(mac, [])
                if ip not in managed:
                    answered[mac].append(ip)
        with self.lock:
            first = self.data is None
            if first and not seen:
                return
            data, changed = dict(self.data or {}), first
            for mac, (ip, name) in seen.items():
                old = data.get(mac)
                if not old and len(data) >= MOST:
                    continue
                new = dict(old or {"first": now, "last": now, "ips": [], "name": "", "known": first})
                new["ip"], new["name"] = ip, name or new["name"]
                new["known"] = new["known"] or mac in declared
                if mac in answered:
                    new["last"], new["ips"] = now, answered[mac]
                changed = changed or not old or any(old[k] != new[k] for k in ("ip", "name", "ips", "known"))
                data[mac] = new
            self.data = {m: e for m, e in data.items() if m in seen or now - e["last"] < KEEP}
            if changed or now - self.saved > SAVE_EVERY:
                self._save(now)

    def all(self) -> dict[str, dict]:
        with self.lock:
            return dict(self.data or {})

    def newcomers(self) -> list[dict]:
        return sorted(({"mac": m, "ip": e["ip"], "name": e["name"], "first": e["first"]}
                       for m, e in self.all().items() if not e["known"]), key=lambda x: -x["first"])

    def acknowledge(self, macs: list[str], now: float) -> int:
        """Ces appareils sont connus : ils ne sont plus signalés."""
        wanted = {norm_mac(m) for m in macs}
        with self.lock:
            hits = [m for m, e in (self.data or {}).items() if m in wanted and not e["known"]]
            if hits:
                self.data = {m: {**e, "known": True} if m in hits else e for m, e in self.data.items()}
                self._save(now)
            return len(hits)

    def forget(self, ip: str, macs: list[str], kept: set[str], now: float) -> int:
        """Retire du carnet une adresse que plus personne n'occupe, avec l'appareil s'il n'en a pas d'autre, ou des appareils entiers.

        « kept » : ceux que dnsmasq connaît par ailleurs. Un appareil oublié qui revient est signalé comme nouveau.
        """
        wanted = {norm_mac(m) for m in macs} - kept
        with self.lock:
            data, hits = {}, 0
            for mac, e in (self.data or {}).items():
                if mac in wanted:
                    hits += 1
                    continue
                if ip and ip in e["ips"]:
                    hits, e = hits + 1, {**e, "ips": [x for x in e["ips"] if x != ip]}
                    if not e["ips"] and mac not in kept:
                        continue
                data[mac] = e
            if hits:
                self.data = data
                self._save(now)
            return hits


def complete(devices: list[dict], entries: dict[str, dict], hosts: dict[str, dict], names: dict[str, str], now: float) -> None:
    """Croise la liste des baux avec ce qui répond vraiment, et y ajoute les machines hors DHCP.

    « hosts » vient de Presence, « names » donne un nom à afficher par adresse.
    """
    up = {ip: h["macs"] for ip, h in hosts.items() if h["up"] and h["macs"]}
    spread: dict[str, int] = {}                    # nombre d'adresses pour lesquelles une MAC répond
    for macs in up.values():
        for m in macs:
            spread[m] = spread.get(m, 0) + 1
    is_new = lambda macs: [m for m in macs if m in entries and not entries[m]["known"]]  # noqa: E731
    leased = {d["lease"]["ip"]: d for d in devices if d["lease"]}
    twice = lambda macs: (T("{0} cartes réseau répondent à cette adresse ({1}) : conflit d'adresse, ou une seule machine reliée deux fois au réseau.", len(macs), ', '.join(macs)))
    taken, shown = set(leased), set()
    for d in devices:
        mine, answer = {norm_mac(m) for m in d["macs"]}, up.get(d["ip"], [])
        d.update(new=is_new(sorted(mine)), random=any(map(is_random, mine)), seen=None, gone=False)
        taken.add(d["ip"])
        shown |= mine
        others = [m for m in answer if m not in mine]
        if not others or not mine or any("*" in m for m in mine) or leased.get(d["ip"], d) is not d:
            continue
        if len(answer) > 1:
            d["warn"].append(twice(answer))
        elif spread[others[0]] == 1:               # un répéteur Wi-Fi répond pour plusieurs appareils : rien d'anormal
            d["warn"].append(T("C'est {0} qui répond à cette adresse, pas cet appareil : adresse prise par une autre machine, ou passage par un répéteur Wi-Fi.", others[0]))

    def add(ip: str, macs: list[str], kind: str, gone: bool, warn: list[str]) -> None:
        shown.update(macs)
        known = [entries[m] for m in macs if m in entries]
        devices.append({"kind": kind, "ip": ip, "name": names.get(ip, "") if not gone else "", "macs": macs,
                        "reservation": None, "lease": None, "warn": warn, "new": is_new(macs),
                        "random": any(map(is_random, macs)), "gone": gone,
                        "seen": max((e["last"] for e in known), default=now)})
        if not devices[-1]["name"]:
            devices[-1]["name"] = next((e["name"] for e in known if e["name"]), "")

    static: dict[str, list[str]] = {}
    for mac, e in sorted(entries.items(), key=lambda x: -x[1]["last"]):
        for ip in e["ips"] if now - e["last"] < RECENT else ():
            static.setdefault(ip, []).append(mac)
    for ip in sorted(static, key=ipaddress.ip_address):
        if ip not in taken:
            macs = up.get(ip) or static[ip][:1]
            add(ip, macs, "hors DHCP", False, [twice(macs)] if len(macs) > 1 else [])
    # Un nouvel appareil déjà reparti reste visible jusqu'à ce qu'on dise le connaître.
    for mac, e in entries.items():
        if not e["known"] and mac not in shown:
            add(e["ip"], [mac], "hors DHCP" if mac in spread else "parti", True, [])


def busy(devices: list[dict], hosts: dict[str, dict], now: float) -> list[str]:
    """Adresses à ne pas proposer comme libres, même si dnsmasq ne les connaît pas."""
    return sorted({d["ip"] for d in devices if d["kind"] == "hors DHCP"} |
                  {ip for ip, h in hosts.items() if h["up"] or now - h["since"] < DAY})
