"""Codes à six chiffres (TOTP, RFC 6238), comme ceux d'Aegis, de Google Authenticator ou de Bitwarden.

Le téléphone et le serveur partagent un secret, et l'heure. Rien ne passe par Internet.
"""
from __future__ import annotations

import base64
import hmac
import secrets
import time
import urllib.parse

STEP, AROUND = 30, 1           # secondes ; codes voisins acceptés, pour une montre un peu décalée


def new_secret() -> str:
    return base64.b32encode(secrets.token_bytes(20)).decode()


def code(secret: str, counter: int) -> str:
    digest = hmac.digest(base64.b32decode(secret), counter.to_bytes(8, "big"), "sha1")
    at = digest[-1] & 15
    return f"{(int.from_bytes(digest[at:at + 4], 'big') & 0x7FFFFFFF) % 1_000_000:06d}"


def clean(typed) -> str:
    return "".join(str(typed or "").split())[:20]


def match(secret: str, typed, around: int = AROUND) -> int | None:
    """Numéro de la période du code donné, ou None. Les périodes les plus proches de maintenant d'abord."""
    typed, now, found = clean(typed), int(time.time()) // STEP, None
    if len(typed) != 6 or not typed.isascii() or not typed.isdigit():
        return None
    for shift in sorted(range(-around, around + 1), key=abs):
        if hmac.compare_digest(code(secret, now + shift), typed) and found is None:
            found = now + shift
    return found


def link(secret: str, name: str, host: str) -> str:
    """Ce que contient le QR code."""
    label = urllib.parse.quote(f"HomeNetwork:{name}@{host[:40]}")
    return f"otpauth://totp/{label}?" + urllib.parse.urlencode({"secret": secret, "issuer": "HomeNetwork"})
