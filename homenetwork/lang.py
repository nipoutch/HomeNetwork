"""Langues de l'interface.

Le texte français est écrit dans le code et sert de clé : T("Compte {0} supprimé", nom). Sa traduction est dans static/lang/<langue>.json,
un fichier par langue, lu par le serveur et par la page. Pour corriger un texte, français compris, on change sa valeur dans le fichier de la
langue, sans toucher au code. outils/langues.py vérifie que rien ne manque.
"""
from __future__ import annotations

import contextvars
import errno
import json
import os
import re
import socket

LANGS = {"en": "English", "fr": "Français", "es": "Español", "it": "Italiano", "de": "Deutsch", "pt": "Português"}
FRESH = "en"                   # sur une installation neuve, jusqu'à ce qu'on en choisisse une autre
FOLDER = os.path.join(os.path.dirname(os.path.abspath(__file__)), "static", "lang")

_asked: contextvars.ContextVar[str] = contextvars.ContextVar("lang", default="")
_texts: dict[str, dict[str, str]] = {}
_default = FRESH


def texts(lang: str) -> dict[str, str]:
    """Les traductions d'une langue. Un fichier abîmé ne doit pas arrêter le serveur : on garde alors le français du code."""
    if lang not in _texts:
        try:
            with open(os.path.join(FOLDER, f"{lang}.json"), encoding="utf-8") as f:
                found = json.load(f)
            _texts[lang] = {k: v for k, v in found.items() if isinstance(v, str) and v}
        except (OSError, ValueError, AttributeError) as e:
            print(f"{lang}.json: {e}", flush=True)
            _texts[lang] = {}
    return _texts[lang]


def N(text: str) -> str:
    """Marque un texte à traduire, là où la langue n'est pas encore connue. T() le traduit au moment de le montrer."""
    return text


def set_default(lang: str) -> None:
    """Langue des alertes, du journal, et de ceux qui n'en ont pas choisi."""
    global _default
    _default = lang if lang in LANGS else FRESH


def use(lang: str) -> None:
    """Langue de la requête en cours."""
    _asked.set(lang if lang in LANGS else "")


def current() -> str:
    return _asked.get() or _default


def fill(text: str, args: tuple) -> str:
    return re.sub(r"\{(\d+)\}", lambda m: str(args[int(m[1])]) if int(m[1]) < len(args) else m[0], text) if args else text


def T(text: str, *args) -> str:
    """Le texte dans la langue de qui le lira, {0} et la suite remplacés par `args`."""
    return fill(texts(current()).get(text, text), args)


class Said(str):
    """Un texte composé en arrière-plan, dans la langue du serveur. Il garde de quoi être redit dans une autre."""
    key: str
    args: tuple


def later(text: str, *args) -> Said:
    said = Said(T(text, *args))
    said.key, said.args = text, args
    return said


def again(said: str) -> str:
    """Le même texte, dans la langue de qui le lit maintenant."""
    return T(said.key, *map(again, said.args)) if isinstance(said, Said) else said


REASONS = {
    errno.ENOSPC: N("le disque est plein"), errno.EDQUOT: N("le disque est plein"), errno.EROFS: N("le disque est en lecture seule"),
    errno.EACCES: N("accès refusé"), errno.EPERM: N("accès refusé"), errno.ENOENT: N("il n'existe pas"),
    errno.ECONNREFUSED: N("connexion refusée"), errno.ECONNRESET: N("connexion coupée"), errno.EPIPE: N("connexion coupée"), errno.ETIMEDOUT: N("pas de réponse"),
    errno.EHOSTUNREACH: N("machine introuvable sur le réseau"), errno.ENETUNREACH: N("réseau injoignable"), errno.EADDRNOTAVAIL: N("réseau injoignable")}


def reason(e: BaseException) -> str:
    """Pourquoi le système a refusé, dans la langue de qui le lira. Les cas rares restent dans les mots du système, en anglais."""
    known = N("nom introuvable") if isinstance(e, socket.gaierror) else N("pas de réponse") if isinstance(e, TimeoutError) else REASONS.get(getattr(e, "errno", None) or 0)
    text = later(known) if known else getattr(e, "strerror", None) or str(e) or type(e).__name__
    path = getattr(e, "filename", None)
    return later("{0} : {1}", path, text) if isinstance(path, str) and ".homenetwork-" not in path else text      # un fichier provisoire ne dit rien à personne


def several(n: int, one: str, many: str, *args) -> str:
    """Une phrase au singulier ou au pluriel, déjà traduites. {0} est le nombre ; en français, zéro est au singulier."""
    return fill(many if (n > 1 if current() == "fr" else n != 1) else one, (n, *args))


def log(text: str, *args) -> None:
    """Une ligne du journal du service, toujours dans la langue du serveur, quel que soit celui qui la provoque."""
    print(fill(texts(_default).get(text, text), args), flush=True)
