"""Langue et couleurs par défaut : pour la page de connexion, l'accueil, les nouveaux comptes, les alertes et le journal.

Chaque compte peut ensuite choisir les siennes (users.py). Le thème clair ou sombre, lui, reste propre à chaque navigateur.
"""
from __future__ import annotations

import json
import os

from .conf import ConfError
from .lang import FRESH, LANGS, T, set_default
from .update import read_json, version_tuple, write_private

COLORS = ("orange", "bleu", "turquoise", "vert", "violet", "ardoise")          # définies dans static/themes.css


def valid(data: dict) -> dict:
    """Ce qui est donné parmi « lang » et « color », vérifié."""
    out = {k: str(data[k]) for k in ("lang", "color") if data.get(k)}
    if out.get("lang", FRESH) not in LANGS or out.get("color", COLORS[0]) not in COLORS:
        raise ConfError(T("Ce choix n'existe pas."))
    return out


class Look:
    def __init__(self, state_dir: str):
        self.path = os.path.join(state_dir, "interface.json")
        saved = read_json(self.path)
        self.known = isinstance(saved, dict)
        if not self.known:
            # Les versions d'avant la 2.8.0 n'existaient qu'en français : un serveur qu'elles faisaient tourner le reste.
            ran = str((read_json(os.path.join(state_dir, "running.json")) or {}).get("version") or "")
            saved = {"lang": "fr"} if ran and version_tuple(ran) < (2, 8) or os.path.exists(os.path.join(state_dir, "presence.json")) else {}
        self.lang = saved["lang"] if saved.get("lang") in LANGS else FRESH
        self.color = saved["color"] if saved.get("color") in COLORS else COLORS[0]
        set_default(self.lang)

    def settle(self) -> None:
        """Au premier démarrage du serveur, écrit la langue trouvée : elle ne changera plus toute seule."""
        if not self.known:
            self.save({})

    def save(self, data: dict) -> None:
        new = valid(data)
        self.lang, self.color = new.get("lang", self.lang), new.get("color", self.color)
        write_private(self.path, json.dumps({"lang": self.lang, "color": self.color}))
        self.known = True
        set_default(self.lang)
