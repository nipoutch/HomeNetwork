"""Petit client DNS (bibliothèque standard) pour interroger dnsmasq lui-même.

Sert au bouton « Tester un nom » et aux compteurs du cache. On n'utilise pas la
résolution du système, qui pourrait passer par un autre serveur.
"""
from __future__ import annotations

import ipaddress
import os
import socket
import struct

from .lang import T

TYPES = {"A": 1, "NS": 2, "CNAME": 5, "SOA": 6, "PTR": 12, "MX": 15, "TXT": 16, "AAAA": 28, "SRV": 33, "CAA": 257}
NAMES = {v: k for k, v in TYPES.items()}
RCODES = {0: "NOERROR", 1: "FORMERR", 2: "SERVFAIL", 3: "NXDOMAIN", 4: "NOTIMP", 5: "REFUSED"}


def _read_name(msg: bytes, pos: int) -> tuple[str, int]:
    labels, end, hops = [], None, 0
    while True:
        n = msg[pos]
        if n & 0xC0 == 0xC0:                       # pointeur de compression
            end = end or pos + 2
            pos = struct.unpack(">H", msg[pos:pos + 2])[0] & 0x3FFF
            hops += 1
            if hops > 30:
                raise ValueError(T("boucle de compression"))
            continue
        pos += 1
        if n == 0:
            return ".".join(labels) or ".", end or pos
        labels.append(msg[pos:pos + n].decode("ascii", "replace"))
        pos += n


def _read_data(msg: bytes, typ: int, pos: int, size: int) -> str:
    raw = msg[pos:pos + size]
    if typ in (1, 28):
        return str(ipaddress.ip_address(raw))
    if typ in (2, 5, 12):
        return _read_name(msg, pos)[0]
    if typ == 15:
        return f"{_read_name(msg, pos + 2)[0]} ({struct.unpack('>H', raw[:2])[0]})"
    if typ == 33:
        prio, weight, port = struct.unpack(">HHH", raw[:6])
        return T("{0}:{1} (priorité {2}, poids {3})", _read_name(msg, pos + 6)[0], port, prio, weight)
    if typ == 16:
        out, i = [], 0
        while i < len(raw):
            out.append(raw[i + 1:i + 1 + raw[i]].decode("utf-8", "replace"))
            i += 1 + raw[i]
        return " ".join(out)
    if typ == 6:
        return " ".join(_read_name(msg, pos)[0:1])
    return raw.hex()


def _by_tcp(msg: bytes, server: str, port: int, timeout: float) -> bytes:
    with socket.create_connection((server, port), timeout) as s, s.makefile("rb") as f:
        s.sendall(struct.pack(">H", len(msg)) + msg)
        return f.read(struct.unpack(">H", f.read(2).ljust(2, b"\0"))[0])


def query(name: str, typ: str, server: str = "127.0.0.1", port: int = 53, klass: int = 1, timeout: float = 3) -> dict:
    labels = [x.encode("idna") if not x.isascii() else x.encode() for x in name.strip(".").split(".") if x]
    if any(len(x) > 63 for x in labels) or not labels:
        raise ValueError(T("Nom DNS invalide."))
    ident = os.urandom(2)
    msg = ident + struct.pack(">HHHHH", 0x0100, 1, 0, 0, 0)
    msg += b"".join(bytes([len(x)]) + x for x in labels) + b"\0" + struct.pack(">HH", TYPES[typ], klass)
    family = socket.AF_INET6 if ":" in server else socket.AF_INET
    with socket.socket(family, socket.SOCK_DGRAM) as s:
        s.settimeout(timeout)
        s.connect((server, port))
        s.send(msg)
        while True:
            res = s.recv(4096)
            if res[:2] == ident:
                break
    if len(res) > 2 and res[2] & 2:                # trop longue pour un paquet : la même question, en TCP
        res = _by_tcp(msg, server, port, timeout)
    try:
        flags, qd, an = struct.unpack(">HHH", res[2:8])
        pos = 12
        for _ in range(qd):
            pos = _read_name(res, pos)[1] + 4
        answers = []
        for _ in range(an):
            owner, pos = _read_name(res, pos)
            t, _, ttl, size = struct.unpack(">HHIH", res[pos:pos + 10])
            pos += 10
            answers.append({"name": owner, "type": NAMES.get(t, str(t)), "ttl": ttl, "value": _read_data(res, t, pos, size)})
            pos += size
    except (struct.error, IndexError, ValueError):
        raise OSError(T("réponse illisible")) from None
    return {"rcode": RCODES.get(flags & 15, str(flags & 15)), "local": bool(flags & 0x0400), "answers": answers}
