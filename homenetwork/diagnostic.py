"""Comprendre ce qui ne va pas : verdict sur un nom, et dossier de diagnostic à transmettre.

Le dossier rassemble la configuration et l'état du service en fichiers texte. Il ne contient jamais
les comptes, mots de passe ou jetons, ni les requêtes DNS du journal, qui disent qui visite quoi.
"""
from __future__ import annotations

import json
import os
import platform
import re
import time
from concurrent.futures import ThreadPoolExecutor

from . import VERSION, credits, dnsquery
from .conf import Config, parse_option, records
from .notify import ADDRESS
from .store import Store, diff, without_queries
from .system import interface, run, virtualisation
from .lang import T, reason

MAX_TEXT = 300_000                                 # caractères gardés par fichier (la fin, plus récente)


# --------------------------------------------------------------------------
# Verdict sur un nom
# --------------------------------------------------------------------------

def dns_servers(conf: Config, own: list[str]) -> list[str]:
    """Autres serveurs DNS donnés aux appareils par le DHCP (AdGuard, box…)."""
    out = []
    for ln in conf.get("dhcp-option"):
        o = parse_option(ln)
        if o.get("option") in ("6", "option:dns-server"):
            out += [v.strip() for v in o["value"].split(",")]
    return [ip for ip in dict.fromkeys(out) if re.fullmatch(r"\d+(\.\d+){3}", ip) and ip not in own and ip != "0.0.0.0"]


def ask_all(name: str, typ: str, servers: list[str]) -> list[dict]:
    """Pose la même question à plusieurs serveurs à la fois."""
    def ask(server):
        try:
            res = dnsquery.query(name, typ, server, timeout=2)
            return {"server": server, "rcode": res["rcode"], "values": sorted(a["value"] for a in res["answers"] if a["type"] == typ)}
        except (OSError, ValueError, IndexError):
            return {"server": server, "rcode": "", "values": []}
    if not servers:
        return []
    with ThreadPoolExecutor(len(servers)) as pool:
        return list(pool.map(ask, servers))


def explain(name: str, answered: bool, live: Config, pending: Config, dhcp: set[str]) -> str:
    """Pourquoi un nom ne répond pas comme l'interface le montre. "" si tout concorde."""
    name = name.lower().rstrip(".")
    now = {r["name"]: r for r in records(live)}
    soon = {r["name"] for r in records(pending)}
    if name in soon and name not in now:
        return T("Ce nom est dans vos modifications en attente : dnsmasq ne le servira qu'après « Appliquer et redémarrer ».")
    if name in now and name not in soon:
        return T("Ce nom est encore servi, mais vos modifications en attente le suppriment ou le renomment.")
    if answered:
        return ""
    if name in now:
        r = now[name]
        return T("Ce nom est déclaré dans {0}, ligne {1}, mais dnsmasq ne le sert pas : redémarrez-le pour qu'il relise ses fichiers.", r['file'], r['line'])
    near = [n for n in {*now, *dhcp} if live.domain and (f"{n}.{live.domain}" == name or f"{name}.{live.domain}" == n)]
    if near:
        return T("Le nom déclaré est « {0} », pas « {1} ».", near[0], name)
    return ""


# --------------------------------------------------------------------------
# Dossier de diagnostic
# --------------------------------------------------------------------------

_SECRET = re.compile(r"(?i)((?:pass(?:word|wd|phrase)?|mot de passe|secret|token|jeton|api[_-]?key)\s*[=:]\s*)\S+")
_CREDENTIALS = re.compile(r"(://[^/\s:@]+:)[^/\s@]+@")
_OCTETS = re.compile(r"(?i)(?<![0-9a-f:])[0-9a-f]{1,2}(?::[0-9a-f]{1,2}){5,}(?![0-9a-f:])")


class Masker:
    """Remplace les MAC par des fausses, toujours les mêmes : les recoupements restent possibles.

    Le début, qui désigne le fabricant, est gardé.
    """

    def __init__(self, macs: bool):
        self.macs = macs
        self.seen: dict[str, str] = {}

    def _mac(self, m: re.Match) -> str:
        parts = [p.zfill(2).lower() for p in m.group().split(":")]
        mac = ":".join(parts[-6:])                 # identifiant client ou DUID : la MAC est à la fin
        fake = self.seen.setdefault(mac, f"{len(self.seen) + 1:06x}")
        return ":".join([*parts[:-3], fake[:2], fake[2:4], fake[4:]])

    def __call__(self, text: str) -> str:
        text = _CREDENTIALS.sub(r"\1(hidden)@", _SECRET.sub(r"\1(hidden)", text))
        return _OCTETS.sub(self._mac, text) if self.macs else text


def check_names(conf: Config, resolver: tuple[str, int], dhcp: dict[str, str]) -> str:
    """Demande à dnsmasq chaque nom déclaré et compare avec ce que disent les fichiers."""
    from .services import Names
    rows = [r for r in records(conf) if r["type"] in ("A", "CNAME")]
    names = Names(conf, rows, dhcp)
    wanted: dict[str, set[str]] = {}
    for r in rows:
        ips = {ip for ip in r["value"].split(", ") if ":" not in ip} if r["type"] == "A" else {names.resolve(r["name"])}
        wanted.setdefault(r["name"], set()).update(ips - {""})
    good, bad = 0, []
    for name, ips in list(wanted.items())[:500]:
        try:
            res = dnsquery.query(name, "A", *resolver, timeout=1)
            got = {a["value"] for a in res["answers"] if a["type"] == "A"}
            state = res["rcode"]
        except (OSError, ValueError, IndexError) as e:
            got, state = set(), T("pas de réponse ({0})", reason(e))
            if len(bad) > 5 and not good:          # dnsmasq arrêté : inutile d'attendre chaque nom
                bad.append(T("… arrêté là : dnsmasq ne répond pas."))
                break
        if got == ips:
            good += 1
        else:
            bad.append(T("{0} : attendu {1}, obtenu {2}", name, ', '.join(sorted(ips)) or T("aucune adresse"), ', '.join(sorted(got)) or state))
    return "\n".join([T("{0} noms répondent comme prévu, {1} non.", good, len(bad)), "", *bad])


def collect(store: Store, presence, proxies, watch, ports, settings: dict, resolver: tuple[str, int], rows: list[dict], services: list[dict],
            dhcp: dict[str, str], options: dict) -> dict[str, str]:
    """Fichiers du dossier {nom: texte}, nommés en anglais pour que tout le monde s'y retrouve. Options : devices, journal, mask."""
    live, files = store.config(live=True), {}
    command = lambda *cmd: run(list(cmd), timeout=8)[1]  # noqa: E731
    table = lambda items: "\n".join(" | ".join(str(x) for x in item) for item in items)  # noqa: E731

    release = ""
    try:
        with open("/etc/os-release", encoding="utf-8") as f:
            release = next((ln.split("=", 1)[1].strip().strip('"') for ln in f if ln.startswith("PRETTY_NAME=")), "")
    except OSError:
        pass
    service = store.status()
    files["state.txt"] = "\n".join([
        T("Date : {0}", time.strftime('%Y-%m-%d %H:%M:%S %z')), T("HomeNetwork : {0}", VERSION), T("dnsmasq : {0}", store.version()),
        T("Système : {0}, noyau {1}, Python {2}, virtualisation {3}", release, platform.release(), platform.python_version(), virtualisation() or '?'),
        T("Dépendances : {0}", ', '.join(f"{x['name']} {x['version'] or '?'}" for x in credits.installed(store.version())[1:])),
        T("Service : {0}, démarré {1}", service['state'], time.strftime('%Y-%m-%d %H:%M:%S', time.localtime(service['since'])) if service['since'] else '?'),
        T("Fichiers changés depuis le démarrage : {0}", ', '.join(service['stale']) or '-'),
        T("Modifications en attente : {0}", '; '.join(store.labels) or '-'),
        T("Fichier des ajouts : {0}", store.managed(live)), T("Domaine : {0}", live.domain or '-'), "",
        T("Réglages de HomeNetwork :"), json.dumps({k: v for k, v in settings.items() if k != "password"}, indent=2, ensure_ascii=False), "",
        T("Adresses :"), command("ip", "-br", "addr"), "", T("Routes :"), command("ip", "route"), "",
        T("Ports 53, 67 et 8053 :"), "\n".join(r for r in command("ss", "-lunt").split("\n") if re.search(r":(53|67|547|8053)\s", r)), "",
        T("Démarrage de dnsmasq :"), store.service.definition(timeout=8)])

    paths = [*live.files, "/etc/default/dnsmasq", "/etc/resolv.conf"]
    for path in dict.fromkeys(paths):
        text = live.text(path)
        if text is not None:
            files["config" + os.path.abspath(path)] = text
    for path, v in sorted(store.pending.items()):
        files["pending" + os.path.abspath(path) + ".diff"] = diff(live.text(path), v["text"], path)

    files["dns-check.txt"] = check_names(live, resolver, dhcp)
    files["records.txt"] = table(
        [("name", "type", "value", "file:line", "pending", "warnings")] +
        [(r["name"], r["type"], r["value"], f"{r['file']}:{r['line']}", "yes" if r["pending"] else "", " ".join(r["warn"])) for r in rows])
    files["services.txt"] = table([("name", "reverse proxy", "address", "NPM host", "warnings")] + [
        (s["name"], s["label"], s["ip"], f"{s['npm']['scheme']}://{s['npm']['host']}:{s['npm']['port']}" if s["npm"] else "", " ".join(s["warn"]))
        for s in services])
    files["reverse-proxies.json"] = json.dumps([{
        "name": p.saved["label"], "target": p.saved["target"], "old_names": p.saved["was"], "address": p.saved.get("url", ""),
        "linked": p.connected, "error": p.error, "hosts": p.hosts, "certificates": p.certs,
        # Les identifiants des comptes ne sont pas nécessaires, seulement leur nombre.
        "access_lists": None if p.lists is None else [{**x, "users": len(x["users"])} for x in p.lists]} for p in proxies.items], indent=2, ensure_ascii=False)
    # Ce que la surveillance a mesuré, ce qu'elle tient pour une panne, et qui en est prévenu. Ni adresse de serveur, ni sujet ntfy, ni compte.
    files["notifications.json"] = json.dumps({
        "now": time.time(), "problem": watch.broken, "outages": watch.standing, "measures": watch.state, "first_failures": watch.down, "told": {k: x for k, x in watch.told.items() if options.get("devices") or not k.startswith(("mac:", "essais:"))},
        "ports": {f"{ip}:{port}": x for (ip, port), x in ports.results.items()}, "machines": {**presence.apart, **presence.hosts} if options.get("devices") else len(presence.hosts),
        "channels": {k: {"on": k in watch.on, "muted_kinds": watch.off[k], "last_sent": watch.sent.get(k), "error": ADDRESS.sub("(hidden)", watch.errors.get(k, ""))} for k in watch.ways if watch.ways[k]},
        "waiting": len(watch.queue), "bells": watch.bells, "delays": watch.waits, "plan_interval": presence.interval}, indent=1, ensure_ascii=False)
    files["history.txt"] = "\n".join(
        f"{time.strftime('%Y-%m-%d %H:%M', time.localtime(v['time']))} {'; '.join(v['labels'])}" for v in store.history()[:30]) or T("Vide.")

    if options.get("devices"):
        files["leases.txt"] = table([("expires", "mac", "address", "name")] + [(le["expires"], le["mac"], le["ip"], le["name"]) for le in store.leases()])
        files["devices.json"] = json.dumps({"known": presence.book.all(), "presence": presence.hosts, "error": presence.error,
                                              "interval": presence.interval}, indent=1, ensure_ascii=False)
    if options.get("journal"):
        files["log-dnsmasq.txt"] = store.journal(1500, queries=False) or T("Rien.")
        files["log-homenetwork.txt"] = without_queries(interface(store.s).journal(200, timeout=8))

    mask = Masker(bool(options.get("mask", True)))
    out = {name: mask(text if len(text) <= MAX_TEXT else T("(début coupé)\n") + text[-MAX_TEXT:]) for name, text in sorted(files.items())}
    out = {name: text.encode("utf-8", "replace").decode() for name, text in out.items()}
    intro = [T("Dossier de diagnostic de HomeNetwork."), "",
             T("Absents dans tous les cas : comptes, mots de passe, jetons, requêtes DNS des appareils."),
             T("Adresses MAC : ") + (T("remplacées par des fausses, le début (fabricant) est gardé.") if mask.macs else T("réelles.")), "",
             *(T("{0} ({1} caractères)", name, len(text)) for name, text in out.items())]
    return {"README.txt": "\n".join(intro), **out}

