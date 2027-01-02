"""Ports TCP surveillés : une liste par adresse, et des listes toutes prêtes pour les remplir.

Le test ouvre une connexion et la referme aussitôt, sans rien envoyer. La surveillance (watch.py) le refait chaque minute, chaque passage de
présence aussi. « results » garde la dernière mesure, d'où qu'elle vienne : c'est elle que lisent le plan, la fiche, le bandeau et les alertes.
"""
from __future__ import annotations

import json
import os
import re
import socket
import threading
import time
from concurrent.futures import ThreadPoolExecutor

from .conf import ConfError, check_int, check_ip
from .update import read_json, write_private
from .lang import N, T

KNOWN = {
    21: "FTP", 22: "SSH", 23: "Telnet", 25: "SMTP", 53: "DNS", 80: "HTTP", 81: "Nginx Proxy Manager", 110: "POP3", 111: "RPC", 135: "RPC Windows",
    139: "NetBIOS", 143: "IMAP", 389: "LDAP", 443: "HTTPS", 445: "SMB", 465: "SMTPS", 515: "LPD", 548: "AFP", 554: "RTSP", 587: "SMTP", 631: "IPP",
    636: "LDAPS", 873: "rsync", 990: "FTPS", 993: "IMAPS", 995: "POP3S", 1433: "SQL Server", 1883: "MQTT", 1984: "go2rtc", 2049: "NFS", 2283: "Immich",
    2375: "Docker", 3000: "HTTP", 3260: "iSCSI", 3306: "MySQL", 3389: N("Bureau à distance"), 5000: "HTTP", 5001: "HTTPS", 5432: "PostgreSQL",
    5678: "n8n", 5900: "VNC", 6379: "Redis", 8006: "Proxmox", 8007: "Proxmox Backup", 8053: "HomeNetwork", 8080: "HTTP", 8096: "Jellyfin",
    8123: "Home Assistant", 8443: "HTTPS", 8554: "RTSP", 8555: "WebRTC", 8883: N("MQTT chiffré"), 8971: "Frigate", 9000: "Portainer",
    9090: "Prometheus", 9100: N("Impression"), 9443: "Portainer HTTPS", 32400: "Plex"}
PRESETS = [(N("Site web"), [80, 443]), (N("Serveur Linux"), [22]), ("Proxmox", [22, 8006]), ("NAS", [22, 80, 443, 445, 2049]), ("Windows", [135, 445, 3389]),
           (N("Caméra"), [80, 554]), (N("Imprimante"), [80, 443, 631, 9100])]
PER_HOST, IN_ALL, WAIT = 50, 1000, 1.5             # ports par adresse, ports en tout, secondes d'attente


def clean(items) -> list[int]:
    ports = sorted({check_int(p, 1, 65535, T("Le numéro de port")) for p in (items if isinstance(items, list) else [])})
    if len(ports) > PER_HOST:
        raise ConfError(T("{0} ports au maximum.", PER_HOST))
    return ports


def probe(ip: str, port: int) -> tuple[str, float | None]:
    """« open », « closed » (la machine refuse) ou « silent » (pas de réponse, réessayé une fois)."""
    for _ in range(2):
        start = time.perf_counter()
        try:
            socket.create_connection((ip, port), WAIT).close()
            return "open", round((time.perf_counter() - start) * 1000, 1)
        except ConnectionRefusedError:
            return "closed", None
        except OSError:
            pass
    return "silent", None


class Ports:
    def __init__(self, folder: str):
        self.path = os.path.join(folder, "ports.json")
        saved = read_json(self.path) or {}
        self.hosts: dict[str, list[int]] = saved.get("hosts", {})
        self.presets: list[dict] = saved["presets"] if "presets" in saved else [{"id": f"liste-{i}", "name": n, "ports": p} for i, (n, p) in enumerate(PRESETS, 1)]
        self.results: dict[tuple[str, int], dict] = {}
        self.lock = threading.Lock()

    def _save(self) -> None:
        write_private(self.path, json.dumps({"hosts": self.hosts, "presets": self.presets}, ensure_ascii=False))

    def set_host(self, ip, items) -> str:
        ip, ports = check_ip(str(ip or ""), 4), clean(items)
        with self.lock:
            hosts = {**{k: v for k, v in self.hosts.items() if k != ip}, **({ip: ports} if ports else {})}
            if sum(map(len, hosts.values())) > IN_ALL:
                raise ConfError(T("{0} ports surveillés au maximum, toutes machines confondues.", IN_ALL))
            self.hosts = hosts
            self.results = {k: r for k, r in self.results.items() if k[1] in hosts.get(k[0], ())}
            self._save()
        return ip

    def save_preset(self, ident: str, name, items) -> str:
        """Change une liste, ou en ajoute une. Les machines qui l'ont déjà reçue gardent leurs ports."""
        name, ports = re.sub(r"\s+", " ", str(name or "")).strip()[:40], clean(items)
        if not name:
            raise ConfError(T("Donnez un nom à cette liste."))
        if not ports:
            raise ConfError(T("Ajoutez au moins un port à cette liste."))
        with self.lock:
            if any(p["name"].lower() == name.lower() and p["id"] != ident for p in self.presets):
                raise ConfError(T("La liste « {0} » existe déjà.", name))
            if ident:
                if all(p["id"] != ident for p in self.presets):
                    raise ConfError(T("Cette liste n'existe plus."))
                self.presets = [{**p, "name": name, "ports": ports} if p["id"] == ident else p for p in self.presets]
            else:
                ident = f"liste-{max((int(p['id'][6:]) for p in self.presets), default=0) + 1}"
                self.presets = [*self.presets, {"id": ident, "name": name, "ports": ports}]
            self._save()
            return ident

    def delete_preset(self, ident: str) -> None:
        with self.lock:
            self.presets = [p for p in self.presets if p["id"] != ident]
            self._save()

    def check(self, ip: str = "", port: int = 0, only: set[tuple[str, int]] | None = None) -> None:
        """Teste tout, une adresse, un seul de ses ports, ou ceux de « only »."""
        todo = [(a, p) for a, ports in self.hosts.items() if ip in ("", a) for p in ports if port in (0, p) and (only is None or (a, p) in only)]
        if not todo:
            return

        def test(key: tuple[str, int]) -> tuple[float, str, float | None]:
            began = time.time()
            return began, *probe(*key)
        with ThreadPoolExecutor(min(64, len(todo))) as pool:
            found = list(pool.map(test, todo))
        now = time.time()
        with self.lock:
            for key, (began, state, ms) in zip(todo, found):
                old = self.results.get(key)
                # Retiré pendant le test, ou testé depuis par quelqu'un d'autre : un silence met trois secondes à se constater.
                if key[1] not in self.hosts.get(key[0], ()) or old and old["at"] > began:
                    continue
                self.results[key] = {"state": state, "ms": ms, "at": now, "since": old["since"] if old and old["state"] == state else now,
                                     "down": 0 if state == "open" else old and old["down"] or now}

    def of(self, ip: str) -> list[dict]:
        """Dernières mesures des ports surveillés d'une machine."""
        return [x for p in self.hosts.get(ip, ()) if (x := self.results.get((ip, p)))]

    def status(self) -> dict[str, list[dict]]:
        with self.lock:
            return {ip: [{"port": p, "name": T(KNOWN.get(p, "")), **self.results.get((ip, p), {"state": "", "ms": None, "at": 0, "since": 0, "down": 0})} for p in ports]
                    for ip, ports in self.hosts.items()}
