"""Configuration guidée : ce qu'il faut savoir de la machine pour proposer les bons réglages, et l'avancement de l'assistant.

Rien n'est mis en service d'ici. Chaque étape passe par conf.save_settings, comme la page Réglages : les changements attendent
« Appliquer ». Relancé sur un serveur déjà réglé, l'assistant ne touche qu'à ce qu'il montre.
"""
from __future__ import annotations

import fcntl
import ipaddress
import json
import os
import secrets
import socket
import struct
import threading
import time

from . import conf as C
from .address import links
from .conf import Config, ConfError
from .presence import MOST
from .system import run
from .update import read_json, write_private
from .lang import T, reason

STEPS = ("ecoute", "noms", "dhcp", "surveillance", "proxy", "accueil", "alertes", "compte", "fin")
MODES = ("simple", "avance")
# Domaines faits pour rester à la maison : leurs noms inconnus ne sont pas demandés à Internet.
HOME = (".lan", ".home.arpa", ".internal", ".home")
ROUTER, DNS = ("option:router", "3"), ("option:dns-server", "6")


class Setup:
    """Avancement, dans assistant.json : mode choisi, étapes faites ou passées, fini ou non."""

    def __init__(self, state_dir: str, conf: Config, used: bool):
        self.path, self.lock = os.path.join(state_dir, "assistant.json"), threading.Lock()
        saved = read_json(self.path)
        # Proposé d'office seulement sur un serveur neuf : une installation d'avant l'assistant n'a pas à le voir.
        blank = not used and not conf.domain and not any(conf.get(k) for k in ("dhcp-range", "dhcp-host", "host-record", "server"))
        self.saved = {"mode": "", "steps": {}, "done": not blank, **(saved if isinstance(saved, dict) else {})}

    def status(self) -> str:
        """« new » : à ouvrir tout seul ; « open » : commencé, à rappeler ; « » : rien à dire."""
        return "" if self.saved["done"] else "open" if self.saved["mode"] else "new"

    def update(self, data: dict) -> None:
        mode, step, how = data.get("mode"), data.get("step"), data.get("how")
        if mode is not None and mode not in MODES or step is not None and (step not in STEPS or how not in ("fait", "passe")):
            raise ConfError(T("Étape inconnue."))
        with self.lock:
            if mode:
                self.saved.update(mode=mode)
            if step:
                self.saved["steps"][step] = how
            if data.get("lang"):                   # langue choisie, sur le tout premier écran
                self.saved["lang"] = True
            if "done" in data:
                self.saved["done"] = bool(data["done"])
            write_private(self.path, json.dumps(self.saved))


def main_card() -> dict:
    """La carte par laquelle cette machine sort : son nom, son adresse avec le masque, et la passerelle. Vide si elle n'en a pas."""
    try:
        route = next((r for r in json.loads(run(["ip", "-j", "-4", "route", "show", "default"])[1] or "[]")), {})
    except ValueError:
        route = {}
    cards = [c for c in links() if c["name"] != "lo" and any(":" not in a for a in c["addresses"])]
    card = next((c for c in cards if c["name"] == route.get("dev")), cards[0] if len(cards) == 1 else None)
    if not card:
        return {}
    return {"name": card["name"], "address": next(a for a in card["addresses"] if ":" not in a), "gateway": route.get("gateway", "")}


def propose(address: str, gateway: str) -> dict:
    """Une plage dans ce réseau, qui évite le serveur et la passerelle. En /24 : .50 à .199, le bas restant libre pour les adresses fixes."""
    itf = ipaddress.ip_interface(address)
    net = itf.network
    if net.num_addresses < 16:
        return {"start": "", "end": "", "mask": str(net.netmask)}
    size = min(net.num_addresses, 256)
    first, last = int(net[0]) + size * 50 // 256, int(net[0]) + size * 199 // 256
    taken = sorted(int(ipaddress.ip_address(x)) for x in {str(itf.ip), gateway} if x and first <= int(ipaddress.ip_address(x)) <= last)
    edges = [first - 1, *taken, last + 1]
    a, b = max(((x + 1, y - 1) for x, y in zip(edges, edges[1:])), key=lambda p: p[1] - p[0])          # le plus long morceau
    return {"start": str(ipaddress.ip_address(a)), "end": str(ipaddress.ip_address(b)), "mask": str(net.netmask)}


def _plain(item: dict, names: tuple[str, ...]) -> bool:
    """Cette option s'adresse-t-elle à tous les appareils ?"""
    return item.get("option") in names and not item.get("tag")


def _here(item: dict, net) -> bool:
    """Cette plage est-elle celle de ce réseau, pour tous les appareils ?"""
    return "raw" not in item and not item["set"] and not item["tag"] and net is not None and ipaddress.ip_address(item["start"]) in net


def facts(conf: Config) -> dict:
    """Ce que l'assistant affiche : la machine, et les réglages déjà là (ou en attente)."""
    card, now = main_card(), C.read_settings(conf)
    lists, net = now["lists"], ipaddress.ip_interface(card["address"]).network if card else None
    pool = next((r for r in lists["dhcp-range"] if _here(r, net)), None)
    value = lambda names: next((o["value"] for o in lists["dhcp-option"] if _plain(o, names)), "")  # noqa: E731
    dns = [x for x in value(DNS).split(",") if x]
    own = card["address"].split("/")[0] if card else ""
    return {
        "card": card, "network": str(net) if net else "", "whole": bool(net) and 4 <= net.num_addresses <= MOST, "own": own, "cards": [c for c in links() if c["name"] != "lo"],
        "domain": now["scalars"]["domain"].split(",")[0], "servers": [s["addr"] for s in lists["server"] if not s["domain"] and s["addr"]],
        "rebind": now["flags"]["stop-dns-rebind"], "cache": now["scalars"]["cache-size"],
        "dhcp": {**({k: pool[k] for k in ("start", "end", "lease")} if pool else {}), "on": bool(pool), "router": value(ROUTER), "second": next((x for x in dns if x not in (own, "0.0.0.0")), ""),
                 "sequential": now["flags"]["dhcp-sequential-ip"], "others": len(lists["dhcp-range"]) - bool(pool)},
        "proposed": propose(card["address"], card["gateway"]) if card else {"start": "", "end": "", "mask": "255.255.255.0"},
        "interfaces": [x["value"] for x in lists["interface"]], "addresses": [x["value"] for x in lists["listen-address"]],
    }


def names(conf: Config, data: dict) -> dict:
    """Domaine et serveurs DNS en amont. Les serveurs réservés à un domaine sont gardés."""
    domain = C.check_name(str(data.get("domain") or ""), T("Le domaine")).lower()
    if domain.endswith(".local") or domain == "local":
        raise ConfError(T("Évitez « .local » : les appareils Apple, Android et Linux le cherchent autrement que par le DNS. Prenez par exemple « maison.lan »."))
    wanted = data.get("servers")
    servers = list(dict.fromkeys(C.check_ip(str(x).strip(), what=T("Le serveur DNS")) for x in wanted if str(x).strip())) if isinstance(wanted, list) else []
    if not servers:
        raise ConfError(T("Indiquez au moins un serveur DNS en amont, par exemple 1.1.1.1."))
    now = C.read_settings(conf)
    old, mine = now["scalars"]["domain"].split(",")[0].lower(), facts(conf)["own"]
    if loop := next((x for x in servers if x == mine or (a := ipaddress.ip_address(x.split("%")[0])).is_loopback or a.is_unspecified), ""):
        raise ConfError(T("{0} est ce serveur lui-même : il se poserait la question sans fin.", loop))
    here = {s["addr"]: s for s in now["lists"]["server"] if not s["domain"]}
    kept = [s for s in now["lists"]["server"] if s["domain"] and not (s["domain"].lower() == old != domain and not s["addr"])]
    if domain.endswith(HOME) and not any(s["domain"].lower() == domain for s in kept):
        kept.append({"domain": domain, "addr": ""})
    out = {"scalars": {"domain": domain if old != domain else now["scalars"]["domain"]}, "lists": {"server": kept + [here.get(a, {"domain": "", "addr": a}) for a in servers]},
           "flags": {"no-resolv": True, "domain-needed": True, "bogus-priv": True, "expand-hosts": True}}
    if "rebind" in data:                           # réglages montrés seulement en mode avancé
        out["flags"]["stop-dns-rebind"] = bool(data["rebind"])
    if "cache" in data:
        out["scalars"]["cache-size"] = str(data["cache"] or "").strip()
    return out


def dhcp(conf: Config, data: dict) -> dict:
    """La plage du réseau de cette machine, la passerelle et le DNS donnés aux appareils. Le reste n'est pas touché."""
    now, card = C.read_settings(conf)["lists"], main_card()
    if not card:
        raise ConfError(T("Cette machine n'a pas d'adresse IPv4 : réglez d'abord son réseau, ou passez cette étape."))
    itf = ipaddress.ip_interface(card["address"])
    net, own = itf.network, str(itf.ip)
    old = next((r for r in now["dhcp-range"] if _here(r, net)), None)
    others = [r for r in now["dhcp-range"] if r is not old]
    if not data.get("on"):
        return {"lists": {"dhcp-range": others}}
    start, end = (C.check_ip(data.get(k), 4, w) for k, w in (("start", T("La première adresse")), ("end", T("La dernière adresse"))))
    router = C.check_ip(data.get("router"), 4, T("La passerelle"))
    second = C.check_ip(data["second"], 4, T("Le second serveur DNS")) if str(data.get("second") or "").strip() else ""
    a, b = ipaddress.ip_address(start), ipaddress.ip_address(end)
    for ip, what in ((a, T("La première adresse")), (b, T("La dernière adresse")), (ipaddress.ip_address(router), T("La passerelle"))):
        if ip not in net or ip in (net.network_address, net.broadcast_address):
            raise ConfError(T("{0} doit être dans le réseau de ce serveur, {1}.", what, net))
    if a > b:
        raise ConfError(T("La première adresse est après la dernière."))
    for ip, what in ((own, T("ce serveur")), (router, T("la passerelle"))):
        if a <= ipaddress.ip_address(ip) <= b:
            raise ConfError(T("La plage contient {0}, l'adresse de {1} : un appareil pourrait la recevoir. Choisissez une plage à côté.", ip, what))
    pool = {**(old or {"set": "", "tag": "", "broadcast": ""}), "start": start, "end": end, "mask": str(net.netmask), "lease": str(data.get("lease") or "12h").strip()}

    def option(known: tuple[str, ...], value: str) -> dict:
        return {**next((o for o in now["dhcp-option"] if _plain(o, known)), {"option": known[0], "tag": ""}), "value": value}
    rest = [o for o in now["dhcp-option"] if not _plain(o, ROUTER) and not _plain(o, DNS)]
    out = {"lists": {"dhcp-range": [pool, *others], "dhcp-option": [*rest, option(ROUTER, router), option(DNS, ",".join(x for x in (own, second) if x))]}, "flags": {"dhcp-authoritative": True}}
    if "sequential" in data:
        out["flags"]["dhcp-sequential-ip"] = bool(data["sequential"])
    return out


def listen(conf: Config, data: dict) -> dict:
    """Interfaces où dnsmasq répond. Aucune : toutes."""
    known, wanted = {c["name"] for c in links()}, data.get("interfaces")
    wanted = [str(x) for x in wanted] if isinstance(wanted, list) else []
    now = C.read_settings(conf)["lists"]["interface"]
    if bad := [x for x in wanted if x not in known and x not in {i["value"] for i in now}]:
        raise ConfError(T("Interface inconnue sur cette machine : {0}", bad[0]))
    have = {i["value"]: i for i in now}
    return {"lists": {"interface": [have.get(x, {"value": x}) for x in dict.fromkeys(wanted)]}}


def topic_of(step: str) -> str:
    return {"noms": T("Noms et Internet : "), "ecoute": T("Écoute : "), "dhcp": T("Adresses (DHCP) : ")}[step]


def said(step: str, data: dict, out: dict) -> str:
    """Ce que l'étape met en attente, dit simplement."""
    topic = topic_of(step)
    if step == "noms":
        return topic + T("domaine {0}, DNS {1}", out['scalars']['domain'].split(',')[0], T(" et ").join(s['addr'] for s in out['lists']['server'] if not s['domain'] and s['addr']))
    if step == "ecoute":
        return topic + (", ".join(i["value"] for i in out["lists"]["interface"]) or T("toutes les interfaces"))
    if not data.get("on"):
        return topic + T("adresses non distribuées sur ce réseau")
    pool = out["lists"]["dhcp-range"][0]
    return topic + T("de {0} à {1}, passerelle {2}", pool['start'], pool['end'], data['router'])


# -- un autre serveur DHCP répond-il ? ---------------------------------------------------

def discover(xid: int, mac: bytes) -> bytes:
    """Demande d'adresse, comme en envoie un appareil qui se branche. On n'accepte jamais la réponse : aucune adresse n'est prise."""
    head = struct.pack("!BBBBIHH4s4s4s4s16s64s128s", 1, 1, 6, 0, xid, 0, 0x8000, b"", b"", b"", b"", mac, b"", b"")
    return (head + b"\x63\x82\x53\x63" + b"\x35\x01\x01" + b"\x37\x03\x01\x03\x06" + b"\xff").ljust(300, b"\0")


def offer(packet: bytes, xid: int) -> dict | None:
    """Serveur et adresse proposée, si ce paquet est une réponse à notre demande."""
    if len(packet) < 241 or packet[0] != 2 or packet[4:8] != struct.pack("!I", xid) or packet[236:240] != b"\x63\x82\x53\x63":
        return None
    options, i = {}, 240
    while i + 1 < len(packet) and packet[i] != 255:
        if packet[i] == 0:
            i += 1
            continue
        options[packet[i]] = packet[i + 2:i + 2 + packet[i + 1]]
        i += 2 + packet[i + 1]
    if options.get(53) != b"\x02" or len(options.get(54, b"")) != 4:
        return None
    return {"server": socket.inet_ntoa(options[54]), "offered": socket.inet_ntoa(packet[16:20])}


def rivals(wait: float = 3.0) -> list[dict]:
    """Les autres serveurs DHCP du réseau : le plus souvent, celui de la box."""
    card = main_card()
    if not card:
        raise ConfError(T("Cette machine n'a pas d'adresse IPv4."))
    own, xid, found = {a.split("/")[0] for c in links() for a in c["addresses"]}, secrets.randbits(32), {}
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            mac = fcntl.ioctl(s, 0x8927, struct.pack("256s", card["name"].encode()[:15]))[18:24]     # SIOCGIFHWADDR
            s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            s.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
            s.setsockopt(socket.SOL_SOCKET, socket.SO_BINDTODEVICE, card["name"].encode())
            s.bind(("", 68))
            end, again = time.monotonic() + wait, 0.0
            while (now := time.monotonic()) < end:
                if now >= again:                   # une demande peut se perdre
                    s.sendto(discover(xid, mac), ("255.255.255.255", 67))
                    again = now + 1.5
                s.settimeout(max(.05, min(end, again) - now))
                try:
                    got = offer(s.recv(2048), xid)
                except TimeoutError:
                    continue
                if got and got["server"] not in own:
                    found[got["server"]] = got
    except OSError as e:
        raise ConfError(T("La vérification n'a pas pu se faire ({0}).", reason(e)))
    return list(found.values())
