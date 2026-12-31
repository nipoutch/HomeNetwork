"""Services derrière le reverse proxy : ce que dit le DNS, croisé avec ce que fait NPM.

Un service, c'est un nom public. Côté DNS, un CNAME vers le reverse proxy et une entrée
directe « nom.ip.domaine ». Côté NPM, un hôte qui envoie ce nom vers une adresse et un port.
"""
from __future__ import annotations

import re

from .conf import Config, split_note
from .lang import T

IPV4 = re.compile(r"\d+(\.\d+){3}")


class Names:
    """Petit résolveur local : enregistrements déclarés et noms donnés par le DHCP."""

    def __init__(self, conf: Config, rows: list[dict], dhcp: dict[str, str]):
        self.conf = conf
        self.a: dict[str, str] = dict(dhcp)
        self.cname: dict[str, str] = {}
        self.zones: list[tuple[str, str]] = []
        for r in rows:
            first = next((ip for ip in r["value"].split(", ") if IPV4.fullmatch(ip)), "")
            if r["type"] == "A" and first:
                self.a[r["name"]] = first
            elif r["type"] == "CNAME":
                self.cname[r["name"]] = r["value"].lower().rstrip(".")
            elif r["type"] == "ZONE":
                self.zones.append((r["name"], r["value"] if IPV4.fullmatch(r["value"]) else ""))

    def resolve(self, name: str) -> str:
        """Adresse IPv4 d'un nom, ou "" s'il n'est pas connu ici."""
        name = name.lower().rstrip(".")
        if IPV4.fullmatch(name):
            return name
        name = self.conf.fqdn(name)
        for _ in range(8):
            if name in self.a:
                return self.a[name]
            if name not in self.cname:
                break
            name = self.cname[name]
        hits = [z for z in self.zones if name == z[0] or name.endswith("." + z[0])]
        return max(hits, key=lambda z: len(z[0]))[1] if hits else ""


def build(conf: Config, rows: list[dict], dhcp: dict[str, str], proxies: list[dict], direct: str) -> list[dict]:
    """Liste des services.

    « proxies » : {id, label, target, was, hosts}, où « hosts » vaut None quand NPM n'est pas relié ou pas encore lu.
    """
    names = Names(conf, rows, dhcp)
    by_id = {r["id"]: r for r in rows}
    targets = {p["target"]: p for p in proxies}
    for p in proxies:
        for old in p["was"]:
            targets.setdefault(old, p)
    address = {p["id"]: names.resolve(p["target"]) if conf.domain else "" for p in proxies}
    suffix = "." + conf.domain
    out: dict[str, dict] = {}

    def service(name: str) -> dict:
        short = name[:-len(suffix)] if conf.domain and name.endswith(suffix) else name
        return out.setdefault(name, {
            "name": name, "short": short, "local": short != name, "ip": "", "ips": [], "note": "", "pending": False, "cname_id": None,
            "direct_id": None, "direct_shared": [], "direct_name": f"{short}.{direct}{suffix}" if short != name else "", "dns": False, "proxy": "", "label": "",
            "npm": None, "goes": "", "extra": [], "warn": []})

    for r in rows:
        if "direct_name" in r:                     # posé par conf.annotate : CNAME vers un reverse proxy
            s, twin, target = service(r["name"]), by_id.get(r["direct_id"]), r["value"].lower().rstrip(".")
            p = targets[target]
            s.update(cname_id=r["id"], dns=True, note=split_note(r["note"])[0], direct_name=r["direct_name"], proxy=p["id"], label=p["label"],
                     pending=r.get("pending", False) or bool(twin and twin.get("pending")))
            if target != p["target"]:
                s["warn"].append(T("Passe encore par l'ancien nom de « {0} », {1}.", p['label'], target))
            if twin:
                s.update(direct_id=twin["id"], ip=names.resolve(twin["name"]))
    found: dict[str, list[tuple[dict, dict]]] = {}
    for p in proxies:
        for host in p["hosts"] or []:
            for domain in host["domains"]:
                found.setdefault(domain, []).append((p, host))
    for domain, places in found.items():
        s, resolved = service(domain), names.resolve(domain)
        if not s["cname_id"]:                      # sans CNAME : le bon proxy est celui où mène le DNS, sinon le premier actif
            p, _ = min(places, key=lambda x: (not resolved or address[x[0]["id"]] != resolved, not x[1]["enabled"]))
            s.update(proxy=p["id"], label=p["label"], dns=bool(resolved) and resolved == address[p["id"]])
            if resolved and not s["dns"]:
                s["warn"].append(T("Le DNS local envoie ce nom vers {0}, sans passer par le reverse proxy.", resolved))
            elif not resolved and s["local"]:
                s["warn"].append(T("Présent dans {0}, absent du DNS local.", p['label']))
        for p, host in places:
            if p["id"] != s["proxy"]:
                s["extra"].append({"proxy": p["id"], "label": p["label"], "id": host["id"], "domains": host["domains"]})
                continue
            goes = names.resolve(host["host"])
            s["npm"], s["goes"] = host, goes
            if s["ip"] and goes and s["ip"] != goes:
                s["warn"].append(T("{0} envoie vers {1}, mais l'accès direct {2} mène à {3}.", p['label'], goes, s['direct_name'], s['ip']))
            s["ip"] = s["ip"] or goes
            s["ips"] = sorted({ip for x in host["paths"] if (ip := names.resolve(x["host"]))})
            if not host["enabled"]:
                s["warn"].append(T("Désactivé dans {0}.", p['label']))
            elif host["error"]:
                s["warn"].append(T("nginx refuse cet hôte : {0}", host['error'].strip()))
    ready = {p["id"] for p in proxies if p["hosts"] is not None}
    for s in out.values():
        s["direct_shared"] = [x["short"] for x in out.values() if x is not s and s["direct_id"] and x["direct_id"] == s["direct_id"]]
        if s["proxy"] in ready and not s["npm"]:
            s["warn"].append(T("Aucun hôte dans {0} pour ce nom : le reverse proxy ne sait pas où l'envoyer.", s['label']))
        s["ips"] = [ip for ip in dict.fromkeys([s["ip"], *s["ips"]]) if ip]
    return sorted(out.values(), key=lambda s: s["name"])


def at(ip: str, rows: list[dict], services: list[dict], reverses: set[str]) -> list[dict]:
    """Tous les noms DNS d'une adresse. « direct_of » : services dont l'entrée est l'accès direct."""
    twins: dict[str, list[str]] = {}
    for s in services:
        if s["direct_id"]:
            twins.setdefault(s["direct_id"], []).append(s["short"])
    mine = [r for r in rows if r["type"] in ("A", "DHCP") and ip in r["value"].split(", ")]
    known = {r["name"] for r in mine}
    alias = [r for r in rows if r["type"] == "CNAME" and (to := r["value"].lower().rstrip(".")) in known and to not in reverses
             and "direct_name" not in r]
    return [{**r, "direct_of": twins.get(r["id"], [])} for r in mine + alias]


def leftovers(ip: str, device: dict | None, records: list[dict], services: list[dict], rows: list[dict]) -> dict | None:
    """Ce qu'il reste à supprimer d'une adresse où rien ne répond : une machine au carnet, des noms DNS, des services publiés.

    « records » vient de at(). None si l'adresse a un bail ou une réservation, ou si rien n'y mène.
    """
    mine = {r["id"]: r for r in records if not r["readonly"]}
    if device and device["kind"] != "hors DHCP" or not device and not mine:
        return None
    # Un service est mort avec la machine si NPM l'y envoie, ou n'a pas d'hôte pour lui. S'il l'envoie ailleurs, seul son accès direct mène ici.
    dead = [s for s in services if s["ip"] == ip and (s["goes"] == ip if s["npm"] else s["cname_id"])]
    aliases, aim = [r for r in rows if r["type"] == "CNAME"], lambda r: r["value"].lower().rstrip(".")
    # Un nom reste s'il a aussi une autre adresse, ou si des services passent par lui (ancien nom d'un reverse proxy).
    held = {aim(r) for r in aliases if "direct_name" in r}
    gone = {i: r["name"] for i, r in mine.items() if r["type"] == "A" and r["name"] not in held and all(v == ip or ":" in v for v in r["value"].split(", "))}
    left = {r["name"] for r in rows if r["type"] in ("A", "DHCP", "IFACE") and r["id"] not in gone}
    while more := {r["id"]: r["name"] for r in aliases if r["id"] not in gone and "direct_name" not in r and aim(r) in set(gone.values()) - left}:
        gone |= more                               # un alias part avec le nom qu'il suit
    direct = {s["direct_id"] for s in dead}
    names = [{"id": i, "name": name} for i, name in gone.items() if i not in direct]
    if not device and not names and not dead:
        return None
    return {"device": bool(device), "names": names, "kept": [r["name"] for i, r in mine.items() if i not in gone],
            "services": [{"name": s["name"], "short": s["short"], "proxy": s["proxy"], "npm": s["npm"]["id"] if s["npm"] else 0, "direct": s["direct_id"] in gone,
                          "ids": [i for i in (s["cname_id"], s["direct_id"] if s["direct_id"] in gone else "") if i]} for s in dead]}
