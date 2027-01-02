"""Comptes de l'interface : un fichier JSON lisible par root seulement.

Deux rôles : « admin » peut tout faire, « lecture » peut tout voir sans rien changer.
Le fichier est relu à chaque requête, donc un changement (interface ou ligne de
commande) prend effet tout de suite, y compris sur les sessions ouvertes.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import threading
import time

from werkzeug.security import check_password_hash, generate_password_hash

from . import otp
from .conf import ConfError
from .lang import T, log, reason
from .update import write_private

ROLES = ("admin", "lecture")
SHORT = 12                     # un administrateur ouvre des terminaux root : même exigence que preparer-ssh.sh


class Users:
    def __init__(self, path: str, legacy_hash: str = ""):
        self.path = path
        self.lock = threading.RLock()
        # Comparée quand le compte n'existe pas : la réponse prend alors le même temps.
        self._decoy = generate_password_hash(os.urandom(16).hex())
        # La première version n'avait qu'un mot de passe : il devient celui de « admin ».
        if legacy_hash and not os.path.exists(path):
            self._write({"admin": {"password": legacy_hash, "role": "admin", "created": time.time()}})

    def _read(self) -> dict[str, dict]:
        try:
            with open(self.path, encoding="utf-8") as f:
                return json.load(f)
        except FileNotFoundError:
            return {}

    def _write(self, users: dict[str, dict]) -> None:
        write_private(self.path, json.dumps(users, indent=2, ensure_ascii=False))

    @staticmethod
    def _name(name: str) -> str:
        name = str(name or "").strip().lower()
        if not re.fullmatch(r"[a-z0-9][a-z0-9._-]{0,31}", name):
            raise ConfError(T("L'identifiant ne doit contenir que des lettres sans accent, chiffres, points et tirets (32 au maximum)."))
        return name

    @staticmethod
    def _hash(password: str, name: str = "") -> str:
        text = str(password or "")
        if len(text) < SHORT:
            raise ConfError(T("Le mot de passe doit faire au moins {0} caractères.", SHORT))
        if len(text) > 1000:
            raise ConfError(T("Le mot de passe est trop long."))
        if len(set(text.lower())) < 5 or name and text.lower().replace(name, "").strip("0123456789.-_!") == "":
            raise ConfError(T("Ce mot de passe est trop facile à deviner."))
        return generate_password_hash(str(password))

    @staticmethod
    def _need_admin(users: dict[str, dict]) -> None:
        if not any(u["role"] == "admin" for u in users.values()):
            raise ConfError(T("Il faut garder au moins un administrateur."))

    def any(self) -> bool:
        return bool(self._read())

    def list(self) -> list[dict]:
        return [{"name": n, "label": u.get("label", ""), "role": u["role"], "otp": "otp" in u, "created": u.get("created"), "last": u.get("last")} for n, u in sorted(self._read().items())]

    def get(self, name: str) -> dict | None:
        """Rôle et empreinte de session ; l'empreinte change avec le mot de passe, et avec la double authentification."""
        user = self._read().get(name or "")
        if not user:
            return None
        # Activer ou retirer le code à six chiffres ferme donc les sessions ouvertes sans lui, même depuis la ligne de commande.
        stamp = hashlib.sha256((user["password"] + user.get("otp", {}).get("secret", "")).encode()).hexdigest()[:16]
        return {"name": name, "role": user["role"], "label": user.get("label", ""), "stamp": stamp, "otp": "otp" in user, "lang": user.get("lang", ""), "color": user.get("color", "")}

    def sheet(self, name: str) -> dict:
        """Fiche d'un compte. « previous » : la connexion d'avant celle-ci, à reconnaître."""
        u = self._read()[name]
        return {"name": name, "label": u.get("label", ""), "role": u["role"], "created": u.get("created"), "last": u.get("last"), "previous": u.get("previous"), "otp": u.get("otp", {}).get("since", 0)}

    def seen(self, name: str) -> None:
        """Note une connexion. Sur un disque plein, elle a lieu quand même."""
        with self.lock:
            users = self._read()
            if name in users:
                users[name].update(previous=users[name].get("last"), last=time.time())
                try:
                    self._write(users)
                except OSError as e:
                    log("Connexion de {0} non enregistrée : {1}", name, reason(e))

    def rename(self, name: str, label) -> None:
        """Nom affiché ; l'identifiant, lui, ne change pas. Vide : l'identifiant est affiché."""
        with self.lock:
            users = self._read()
            users[name]["label"] = re.sub(r"\s+", " ", str(label or "")).strip()[:40]
            self._write(users)

    def look(self, name: str, choice: dict) -> None:
        """Langue et couleurs de ce compte, déjà vérifiées."""
        with self.lock:
            users = self._read()
            users[name].update(choice)
            self._write(users)

    def check(self, name: str, password: str) -> dict | None:
        name = str(name or "").strip().lower()
        if len(str(password or "")) > 1000:        # le calcul prend un temps proportionnel
            return None
        user = self._read().get(name)
        ok = check_password_hash(user["password"] if user else self._decoy, str(password or ""))
        return self.get(name) if user and ok else None

    def create(self, name: str, password: str, role: str) -> None:
        with self.lock:
            users, name = self._read(), self._name(name)
            if name in users:
                raise ConfError(T("Le compte « {0} » existe déjà.", name))
            if role not in ROLES:
                raise ConfError(T("Rôle inconnu."))
            users[name] = {"password": self._hash(password, name), "role": role, "created": time.time()}
            self._write(users)

    def update(self, name: str, password: str | None = None, role: str | None = None) -> None:
        with self.lock:
            users = self._read()
            if name not in users:
                raise ConfError(T("Ce compte n'existe plus."))
            if role is not None:
                if role not in ROLES:
                    raise ConfError(T("Rôle inconnu."))
                users[name]["role"] = role
                self._need_admin(users)
            if password:
                users[name]["password"] = self._hash(password, name)
            self._write(users)

    def delete(self, name: str) -> None:
        with self.lock:
            users = self._read()
            if users.pop(name, None) is None:
                raise ConfError(T("Ce compte n'existe plus."))
            self._need_admin(users)
            self._write(users)

    # -- double authentification ---------------------------------------------------------

    def otp_set(self, name: str, secret: str, counter: int) -> None:
        with self.lock:
            users = self._read()
            users[name]["otp"] = {"secret": secret, "since": time.time(), "last": counter}
            self._write(users)

    def otp_check(self, name: str, typed) -> str:
        """Vide si le code est bon, sinon ce qui ne va pas. Un code ne sert qu'une fois : lu par-dessus l'épaule, il ne vaut plus rien."""
        with self.lock:
            users = self._read()
            mine = users.get(name, {}).get("otp")
            counter = otp.match(mine["secret"], typed) if mine else None
            if counter is None:
                return T("Code incorrect.")
            if counter <= mine["last"]:
                return T("Ce code a déjà servi. Attendez le suivant.")
            mine["last"] = counter
            self._write(users)
            return ""

    def otp_remove(self, name: str) -> bool:
        """Faux si elle n'était pas active."""
        with self.lock:
            users, name = self._read(), self._name(name)
            if name not in users:
                raise ConfError(T("Le compte « {0} » n'existe pas. Comptes : {1}.", name, ', '.join(sorted(users)) or '-'))
            if not users[name].pop("otp", None):
                return False
            self._write(users)
            return True

    def rescue(self, name: str, password: str) -> None:
        """Depuis la ligne de commande : crée le compte en administrateur, ou change son mot de passe."""
        if self._name(name) in self._read():
            self.update(self._name(name), password=password)
        else:
            self.create(name, password, "admin")
