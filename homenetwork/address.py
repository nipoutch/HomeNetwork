"""L'adresse de ce serveur : remarquer qu'elle a changé, et adapter la configuration de dnsmasq.

L'adresse connue est gardée dans adresse.json. Quand la machine ne l'a plus et que la configuration
la cite encore, l'interface propose de la remplacer. Rien n'est modifié sans demander.
"""
from __future__ import annotations

import ipaddress
import json
import os
import re
import threading
import time

from .conf import IPV4, ConfError, split_comment, tokens
from .store import Store
from .system import run
from .update import read_json, write_private
from .lang import T

KNOWN = "adresse.json"         # adresses que cette machine avait la dernière fois que tout allait bien
WAITING = "reprise.json"       # restauration finie, dnsmasq attend que cette machine ait l'adresse de l'ancien serveur


def cards() -> list[dict]:
    """Cartes réseau de cette machine, avec leurs adresses IPv4 (« 192.168.1.2/24 »)."""
    try:
        return [{"name": x["ifname"], "addresses": [f"{a['local']}/{a['prefixlen']}" for a in x.get("addr_info", [])]}
                for x in json.loads(run(["ip", "-j", "-4", "addr"])[1] or "[]") if x["ifname"] != "lo"]
    except (ValueError, KeyError):
        return []


def links() -> list[dict]:
    """Toutes les interfaces de cette machine, boucle locale comprise, pour choisir où dnsmasq répond."""
    try:
        return [{"name": x["ifname"], "up": "UP" in x.get("flags", []),
                 "addresses": [f"{a['local']}/{a['prefixlen']}" for a in x.get("addr_info", []) if a.get("scope") != "link"]}
                for x in json.loads(run(["ip", "-j", "addr"])[1] or "[]") if x.get("ifname")]
    except (ValueError, KeyError):
        return []


def bare(addresses) -> list[str]:
    return [a.split("/")[0] for a in addresses]


def neighbours(old: str, own: list[str]) -> list[str]:
    """Parmi ces adresses, celles qui sont sur le même réseau que « old » (donnée avec son masque)."""
    net = ipaddress.ip_interface(old).network
    return sorted({a for a in bare(own) if ipaddress.ip_address(a) in net and a != bare([old])[0]})


def move_address(text: str, old: str, new: str) -> str:
    """Remplace l'adresse du serveur dans une configuration dnsmasq ou une liste de noms, recherche inverse comprise.

    Les baux fixes et les plages restent tels quels : ils parlent d'autres machines, ou de l'ancienne par sa carte réseau.
    Le bloc que Proxmox écrit dans /etc/hosts aussi : il le refait lui-même au démarrage du conteneur.
    """
    flip = lambda ip: ".".join(reversed(ip.split("."))) + ".in-addr.arpa"  # noqa: E731
    out, proxmox = [], False
    for r in text.split("\n"):
        proxmox = "--- BEGIN PVE ---" in r or (proxmox and "--- END PVE ---" not in r)
        if not proxmox and not re.match(r"\s*(#|dhcp-host\s*=|dhcp-range\s*=)", r):
            for a, b in ((old, new), (flip(old), flip(new))):
                r = re.sub(rf"(?<![\w.-]){re.escape(a)}(?![\w-]|\.\w)", b, r)
        out.append(r)
    return "\n".join(out)


def in_ranges(ip: str, texts: list[str]) -> bool:
    """Cette adresse est-elle dans une plage distribuée par le DHCP ?"""
    for row in "\n".join(texts).split("\n"):
        key, _, value = split_comment(row)[0].partition("=")
        ends = [t for t in tokens(value) if IPV4.fullmatch(t)] if key.strip() == "dhcp-range" else []
        if len(ends) > 1 and ipaddress.ip_address(ends[0]) <= ipaddress.ip_address(ip) <= ipaddress.ip_address(ends[1]):
            return True
    return False


class Address:
    CACHE = 5.0                # secondes : l'interface demande l'état toutes les 10 s, dans chaque onglet

    def __init__(self, store: Store):
        self.store, self.lock = store, threading.RLock()
        self.path = os.path.join(store.s["state_dir"], KNOWN)
        self.waiting = os.path.join(store.s["state_dir"], WAITING)
        self.known: list[str] = (read_json(self.path) or {}).get("known", [])
        self.seen: tuple[float, list[str]] = (0.0, [])

    def own(self) -> list[str]:
        when, found = self.seen
        if time.monotonic() - when > self.CACHE or not found:
            found = sorted(a for c in cards() for a in c["addresses"])
            self.seen = (time.monotonic(), found)
        return found

    def _remember(self, own: list[str]) -> None:
        self.known = own
        try:
            write_private(self.path, json.dumps({"known": own}))
        except OSError:                            # disque plein : on réessaiera au prochain démarrage, et toutes les pages restent lisibles
            pass

    def _texts(self, live: bool, old: str, new: str) -> dict[str, tuple[str, str]]:
        """Fichiers qui citent encore l'ancienne adresse : contenu actuel, contenu adapté."""
        conf = self.store.config(live=live)
        texts = {p: conf.text(p) or "" for p, role in conf.files.items() if role != "dhcphosts"}
        return {p: (t, after) for p, t in texts.items() if (after := move_address(t, old, new)) != t}

    def status(self) -> dict | None:
        """Ce que l'interface doit signaler : None si tout va bien."""
        with self.lock:
            own = self.own()
            if not own or own == self.known:                 # réseau coupé un instant, ou rien de neuf
                return None
            if saved := read_json(self.waiting):
                return {"waiting": T(" ou ").join(saved["addresses"])}
            for lost in (a for a in self.known if bare([a])[0] not in bare(own)):
                old, near = bare([lost])[0], neighbours(lost, own)
                near = [a for a in near if a not in bare(self.known)] or near
                new = near[0] if len(near) == 1 else ""
                if not self._texts(True, old, new or "0.0.0.0"):
                    continue
                draft = self._texts(False, old, new or "0.0.0.0")
                if not draft:                                # adaptation en attente d'« Appliquer »
                    return None
                conf = self.store.config()
                return {"old": old, "new": new, "own": bare(own),
                        "lines": sum(a != b for t, after in draft.values() for a, b in zip(t.split("\n"), after.split("\n"))),
                        "in_range": bool(new) and in_ranges(new, [conf.text(p) or "" for p, role in conf.files.items() if role == "conf"])}
            self._remember(own)                              # la configuration ne cite plus aucune adresse perdue
            return None

    def adapt(self, old: str, new: str) -> None:
        """Met le changement en attente. « old » et « new » : ce que la personne a vu avant de cliquer."""
        with self.lock, self.store.lock:
            self.seen = (0.0, [])
            found = self.status()
            if not found or not new or (found.get("old"), found.get("new")) != (old, new):
                raise ConfError(T("L'adresse a encore changé, ou la configuration est déjà adaptée. Rechargez la page."))
            self.store.stage({p: after for p, (_, after) in self._texts(False, old, new).items()}, T("Adresse du serveur : {0} devient {1}", old, new), trusted=True)

    def keep(self) -> None:
        """La configuration est voulue telle quelle : on cesse de le signaler."""
        with self.lock:
            if own := self.own():
                self._remember(own)
