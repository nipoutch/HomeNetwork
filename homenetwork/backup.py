"""Export complet de la configuration, et import sur cette machine ou une autre.

L'export est un fichier de configuration (JSON). Quelques lignes lisibles disent d'où il vient ; tout le reste est
chiffré par une phrase de passe : configuration de dnsmasq, baux, comptes, reverse proxies, accueil, connexions SSH,
historique. L'import se fait dans l'interface, page Service, ou par « homenetwork import fichier ».

Chiffrement : scrypt tire deux clés de la phrase de passe. La première sert à « openssl enc » (AES-256),
la seconde à une empreinte HMAC, vérifiée avant de déchiffrer quoi que ce soit.

L'import remplace les données de l'interface elle-même : quand il est demandé depuis la page Service, il se fait dans
un processus séparé, qui arrête HomeNetwork, met tout en place, puis le relance.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import io
import ipaddress
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import tarfile
import threading
import time

from . import VERSION
from .address import KNOWN, WAITING, bare, in_ranges, move_address, neighbours
from .address import cards as network_cards
from .conf import CRITICAL, RUNS, bare_key, split_comment, tokens, usual_place
from .store import CONFIG, DEFAULTS, NAME, ConfError, Store, atomic_write, sha, write_all
from .system import detached, dnsmasq, interface, run
from .update import read_json, write_private
from .lang import T, current, log as note, reason, set_default, several

MAGIC = b"HOMENETWORK1\n"
SKIP = {"update", "secret", "running.json", "ssh-reponse", "export.json", "import", "sessions.json", "alerts-state.json", WAITING, KNOWN}      # propres à cette machine, ou refaits au démarrage
KEEP = ("update", "secret", "import", "sessions.json")                    # ce que cette machine garde quand elle importe
MINE = ("state_dir", "service", "app_dir", "app_service", "unit_file", "systemctl", "journalctl", "systemd_run", "dnsmasq", "repo", "github_api")      # réglages qui décrivent cette machine, et d'où viennent ses mises à jour
SHORT = 10                     # longueur minimale de la phrase de passe
FORMAT = "HomeNetwork, configuration complète"
LIMIT = 64 * 1024 * 1024      # taille d'un export, au plus
BIG = 32 * 1024 * 1024        # un fichier plus gros (liste de blocage énorme) reste où il est, et on le dit


# --------------------------------------------------------------------------
# Chiffrement
# --------------------------------------------------------------------------

def _keys(phrase: str, salt: bytes) -> tuple[bytes, bytes]:
    key = hashlib.scrypt(phrase.encode(), salt=salt, n=2**15, r=8, p=1, maxmem=64 * 1024 * 1024, dklen=64)
    return key[:32].hex().encode(), key[32:]


def _openssl(data: bytes, key: bytes, *mode: str) -> bytes:
    """La clé passe par un tube : elle n'apparaît ni dans la liste des processus ni sur le disque."""
    if not shutil.which("openssl"):
        raise ConfError(T("Le programme openssl n'est pas installé sur ce serveur : apt install openssl"))
    out, into = os.pipe()
    try:
        os.write(into, key + b"\n")
        os.close(into)
        p = subprocess.run(["openssl", "enc", "-aes-256-cbc", "-pbkdf2", "-md", "sha256", *mode, "-pass", f"fd:{out}"], input=data, capture_output=True, pass_fds=(out,))
    finally:
        os.close(out)
    if p.returncode:
        raise ConfError(T("Le chiffrement a échoué : ") + (p.stderr.decode("utf-8", "replace").strip().splitlines() or [T("erreur inconnue")])[-1])
    return p.stdout


def seal(data: bytes, phrase: str) -> bytes:
    salt = os.urandom(16)
    key, check = _keys(phrase, salt)
    body = salt + _openssl(data, key, "-e", "-salt")
    return MAGIC + hmac.new(check, body, "sha256").digest() + body


def unseal(blob: bytes, phrase: str) -> bytes:
    if not blob.startswith(MAGIC) or len(blob) < len(MAGIC) + 64:
        raise ConfError(T("Ce fichier n'est pas un export de HomeNetwork."))
    mark, body = blob[len(MAGIC):len(MAGIC) + 32], blob[len(MAGIC) + 32:]
    key, check = _keys(phrase, body[:16])
    if not hmac.compare_digest(mark, hmac.new(check, body, "sha256").digest()):
        raise ConfError(T("Phrase de passe incorrecte, ou fichier abîmé."))
    return _openssl(body[16:], key, "-d")


# --------------------------------------------------------------------------
# Export
# --------------------------------------------------------------------------

def _machine() -> dict:
    """Ce qu'il faut savoir du réseau de cette machine pour en refaire une pareille."""
    gateway = ""
    try:
        for x in json.loads(run(["ip", "-j", "-4", "route", "show", "default"])[1] or "[]"):
            gateway = x.get("gateway", "")
    except ValueError:
        pass
    return {"host": socket.gethostname(), "cards": network_cards(), "gateway": gateway}


class NotRestored(ConfError):
    """L'import a échoué, et tout n'a pas pu être remis."""


def _files(store: Store, config: str) -> tuple[list[str], list[str]]:
    """Fichiers de la machine à emporter, en service (pas les modifications en attente, gardées à part), et ceux qui sont trop gros."""
    conf = store.config(live=True)
    out = [*conf.files, "/etc/default/dnsmasq", store.lease_file(), config]
    for ln in conf.lines:                          # script DHCP, liste de serveurs… cités par la configuration
        if ln.role == "conf" and ln.key not in ("log-facility", "pid-file"):
            out += [t for t in tokens(ln.value) if t.startswith("/") and t.count("/") > 1]
    found = [p for p in dict.fromkeys(out) if os.path.isfile(p)]
    return [p for p in found if os.path.getsize(p) <= BIG], [p for p in found if os.path.getsize(p) > BIG]


def export(store: Store, phrase: str, config: str = CONFIG) -> tuple[str, bytes, dict]:
    """(nom du fichier, contenu, résumé)."""
    if len(phrase or "") < SHORT:
        raise ConfError(T("La phrase de passe doit faire au moins {0} caractères : ce fichier contient vos mots de passe.", SHORT))
    state, now, machine = store.s["state_dir"], time.time(), _machine()
    files, left = _files(store, config)
    manifest = {"config": config, "version": VERSION, "time": now, "machine": machine, "files": files, "left": left, "conf": [p for p, role in store.config(live=True).files.items() if role == "conf"], "settings": {k: store.s[k] for k in ("dnsmasq_conf", "hosts", "state_dir")},
                "users": len(read_json(os.path.join(state, "users.json")) or {}), "ssh": len(read_json(os.path.join(state, "ssh.json")) or {})}
    inside = io.BytesIO()
    with store.lock, tarfile.open(fileobj=inside, mode="w:gz") as tar:
        def add(name: str, data: bytes, mode: int = 0o600, owner: tuple[str, str] = ("root", "root")) -> None:
            info = tarfile.TarInfo(name)
            info.size, info.mode, info.mtime, (info.uname, info.gname) = len(data), mode, int(now), owner
            tar.addfile(info, io.BytesIO(data))
        add("manifest.json", json.dumps(manifest, ensure_ascii=False).encode())
        for path in files:
            real = tar.gettarinfo(path, "x")
            with open(path, "rb") as f:
                add("machine" + os.path.abspath(path), f.read(), real.mode, (real.uname, real.gname))
        for folder, subs, names in os.walk(state):
            if folder == state:
                subs[:] = [x for x in subs if x not in SKIP]
            for name in names:
                path = os.path.join(folder, name)
                if folder == state and name in SKIP or name.endswith(".tmp") or name.startswith((".homenetwork-", "avant-")) or not os.path.isfile(path):
                    continue
                with open(path, "rb") as f:
                    add("state/" + os.path.relpath(path, state), f.read())
    host = re.sub(r"[^A-Za-z0-9.-]", "", machine["host"]) or "serveur"
    text = json.dumps({"format": FORMAT, "version": VERSION, "machine": host, "date": time.strftime("%Y-%m-%d %H:%M"),
                       "import": T("Page Service de HomeNetwork, « Importer une configuration ». La phrase de passe choisie à l'export sera demandée."),
                       "donnees": base64.b64encode(seal(inside.getvalue(), phrase)).decode()}, ensure_ascii=False, indent=2) + "\n"
    write_private(os.path.join(state, "export.json"), json.dumps({"time": now}))
    return time.strftime(f"homenetwork-{host}-%Y%m%d-%H%M.json"), text.encode(), manifest


def sealed(blob: bytes) -> bytes:
    """La partie chiffrée d'un export."""
    try:
        found = json.loads(blob.decode("utf-8-sig"))
        if found["format"] == FORMAT:
            return base64.b64decode(found["donnees"], validate=True)
    except (ValueError, KeyError, TypeError, AttributeError):
        pass
    raise ConfError(T("Ce fichier n'est pas un export de HomeNetwork, ou il est incomplet."))


# --------------------------------------------------------------------------
# Import
# --------------------------------------------------------------------------

def merge_hosts(old: str, new: str) -> str:
    """/etc/hosts : celui de la nouvelle machine, plus les noms de l'ancien. Son propre nom n'est pas repris."""
    have = {tuple(r.split("#")[0].split()) for r in new.splitlines()}
    out, locked = [], False
    for row in old.splitlines():
        words = tuple(row.split("#")[0].split())
        locked = "--- BEGIN PVE ---" in row or locked and "--- END PVE ---" not in row
        if locked or "--- END PVE ---" in row or not words or words in have:
            continue
        try:
            ip = ipaddress.ip_address(words[0])
        except ValueError:
            continue
        if not (ip.is_loopback or ip.is_multicast or words[0] in ("fe00::0", "ff00::0")):
            out.append(row)
    return new if not out else new.rstrip("\n") + "\n" + "\n".join(out) + "\n"


def rename_card(text: str, old: str, new: str) -> str:
    """Remplace le nom d'une carte réseau dans une configuration dnsmasq."""
    keys = r"interface|except-interface|no-dhcp-interface|no-dhcpv4-interface|no-dhcpv6-interface|interface-name|dhcp-range|dhcp-option|bridge-interface|shared-network"
    edge = rf"(?<![\w.-]){re.escape(old)}(?![\w.-])"
    return "\n".join(re.sub(edge, new, r) if re.match(rf"\s*({keys})\s*=", r) else r for r in text.split("\n"))


def _wants(texts: list[str]) -> tuple[set[str], set[str]]:
    """(cartes réseau, adresses IPv4) que cette configuration suppose sur la machine."""
    cards, listen = set(), set()
    for row in "\n".join(texts).split("\n"):
        key, _, value = split_comment(row)[0].partition("=")
        if key.strip() == "interface":
            cards |= {t.split(":")[0] for t in tokens(value) if t and "*" not in t and t != "lo"}
        elif key.strip() == "listen-address":
            listen |= {t for t in tokens(value) if re.fullmatch(r"\d+(\.\d+){3}", t) and not t.startswith("127.")}
    return cards, listen


def resume(store: Store, wait: float = 3.0) -> None:
    """Après un import : démarre dnsmasq dès que cette machine a reçu l'adresse de l'ancien serveur."""
    path = os.path.join(store.s["state_dir"], WAITING)
    while saved := read_json(path):
        if {a.split("/")[0] for c in _machine()["cards"] for a in c["addresses"]} & set(saved["addresses"]):
            os.unlink(path)
            store.service.enable()
            with store.lock:
                good, log = store.restart()
            if good:
                note("Adresse de l'ancien serveur reçue : dnsmasq tourne.")
            else:
                note("Adresse de l'ancien serveur reçue, mais dnsmasq n'a pas démarré :\n{0}", log)
            return
        time.sleep(wait)


class Import:
    """Un export ouvert : ce qu'il contient, ce qu'il faut demander, puis sa mise en place."""

    def __init__(self, blob: bytes, phrase: str, settings: dict, config: str = CONFIG):
        self.data, self.mine, self.config = unseal(sealed(blob), phrase), {**DEFAULTS, **settings}, config
        self._read()

    @classmethod
    def opened(cls, data: bytes, settings: dict, config: str) -> Import:
        """À partir de données déjà déchiffrées."""
        self = cls.__new__(cls)
        self.data, self.mine, self.config = data, {**DEFAULTS, **settings}, config
        self._read()
        return self

    def _read(self) -> None:
        self.entries: dict[str, tuple[tarfile.TarInfo, bytes]] = {}
        size = 0
        with tarfile.open(fileobj=io.BytesIO(self.data), mode="r:gz") as tar:
            for m in tar:
                root, _, rest = m.name.partition("/")
                if not m.isfile() or any(p in ("", ".", "..") for p in m.name.split("/")) or not (m.name == "manifest.json" or root in ("machine", "state") and rest):
                    raise ConfError(T("Export refusé : élément inattendu ({0}).", m.name))
                # Un export fabriqué exprès pourrait viser les comptes du système ou les clés SSH de root.
                if root == "machine" and CRITICAL.match("/" + rest):
                    raise ConfError(T("Export refusé : il remplacerait /{0}, qui n'a rien à voir avec dnsmasq.", rest))
                if (size := size + m.size) > 4 * LIMIT:
                    raise ConfError(T("Export refusé : contenu anormalement gros."))
                if root == "state" and rest.partition("/")[0] in SKIP:       # export d'une version plus ancienne, ou fabriqué exprès
                    continue
                self.entries[m.name] = (m, tar.extractfile(m).read())
        self.old = json.loads(self.entries.pop("manifest.json")[1])
        # Les réglages de l'ancien serveur, à la place de ceux d'ici.
        there = "machine" + self.old["config"]
        said = json.loads(self.entries.pop(there)[1]) if there in self.entries else {}
        self.settings = {k: v for k, v in said.items() if k in DEFAULTS and k not in MINE}
        self.full = {**DEFAULTS, **self.settings, **{k: self.mine[k] for k in MINE}}
        if bad := next((v for k in ("dnsmasq_conf", "conf_dir", "hosts", "managed_file", "lease_file") if CRITICAL.match(v := str(self.full[k]))), ""):
            raise ConfError(T("Export refusé : ses réglages visent {0}, qui n'a rien à voir avec dnsmasq.", bad))
        # Ce que la configuration attend de la machine : une carte réseau et une adresse.
        self.texts = {n[len("machine"):]: d.decode("utf-8", "surrogateescape") for n, (_, d) in self.entries.items() if n.startswith("machine/")}
        self.paths = {p for p in self.texts if p in self.old["conf"]}
        cards, listen = _wants([self.texts[p] for p in self.paths])
        here = _machine()["cards"]
        self.own = sorted({a for c in here for a in bare(c["addresses"])})
        usable = [c["name"] for c in here if c["addresses"]]
        self.cards = {c: usable[0] if len(usable) == 1 else "" for c in sorted(cards - {c["name"] for c in here})}
        self.expected = sorted(listen or {a for c in self.old["machine"]["cards"] for a in bare(c["addresses"])})
        self.home = not self.expected or bool(set(self.expected) & set(self.own))       # cette machine a déjà l'adresse de l'ancien serveur
        masks = {bare([a])[0]: a for c in self.old["machine"]["cards"] for a in c["addresses"]}
        self.known = [masks.get(a, a + "/32") for a in self.expected]
        near = neighbours(self.known[0], self.own) if len(self.known) == 1 else []
        self.new = near[0] if len(near) == 1 and not self.home else ""
        self.far = not self.home and bool(self.own) and not any(neighbours(k, self.own) for k in self.known)

    def alive(self) -> list[str]:
        from .presence import ping_all
        return [] if self.home else sorted(ping_all(self.expected))

    def summary(self) -> dict:
        """Ce qu'il faut montrer et demander avant de tout remplacer."""
        # Ce qui sort de l'ordinaire se montre avant : un export peut faire lancer un programme en root par dnsmasq.
        # Les modifications en attente comptent aussi : un clic sur « Appliquer » les mettrait en place.
        waiting = json.loads(self.entries["state/pending.json"][1]) if "state/pending.json" in self.entries else {}
        texts = [*self.texts.values(), *(str(x.get("text", "")) for x in (waiting.get("files") or {}).values())]
        programs = sorted({split_comment(r)[0] for text in texts for r in text.split("\n") if bare_key(split_comment(r)[0]) in RUNS})
        own = {self.full["dnsmasq_conf"], self.full["hosts"], "/etc/default/dnsmasq"}
        others = sorted(p for p in self.texts if p not in own and not usual_place(p))
        return {"programs": programs, "others": others, "host": self.old["machine"]["host"], "time": self.old["time"], "version": self.old["version"], "files": len(self.texts), "users": self.old["users"], "ssh": self.old["ssh"],
                "cards": [{"old": a, "new": b} for a, b in self.cards.items()], "home": self.home, "expected": self.expected, "own": self.own, "new": self.new, "far": self.far, "alive": self.alive(),
                "port": self.full["port"] if self.full["port"] != self.mine["port"] else 0}

    # -- mise en place ---------------------------------------------------------

    def run(self, keep: bool = False, cards: bool = True) -> dict:
        """Remplace la configuration de cette machine. HomeNetwork doit être arrêté, ou relancé juste après.

        keep  : cette machine garde son adresse, la configuration y est adaptée. Sinon elle attend celle de l'ancien serveur.
        cards : adapte aussi le nom de la carte réseau.
        """
        if keep and not self.new and not self.home:
            raise ConfError(T("Ces adresses ne permettent pas d'adapter la configuration toute seule."))
        self.moved = (self.expected[0], self.new) if keep and not self.home else None
        self.renamed = {a: b for a, b in self.cards.items() if b} if cards else {}
        self.done, self.todo, self.warn = [], [], []
        state, stamp, alive = self.full["state_dir"], time.strftime("%Y%m%d-%H%M%S"), self.alive()
        store = Store(self.mine)
        running = store.active()
        # Fichiers de dnsmasq d'ici que l'export n'a pas : laissés en place, ils se mélangeraient à sa configuration.
        here = store.config(live=True)
        self.extra = sorted({ln.path for ln in here.lines if ln.role == "conf"} - set(self.texts))
        before = {p: self._keep(p) for p in [*self.texts, *self.extra, self.config]}
        aside, moved = next(p for n in range(100) if not os.path.exists(p := f"{state}.avant-{stamp}" + (f"-{n}" if n else ""))), False
        dnsmasq(self.full).stop()
        try:
            os.rename(state, aside)
            moved = True
            os.makedirs(state, mode=0o700)
            with tarfile.open(os.path.join(aside, "avant-import.tar.gz"), "w:gz") as tar:
                for p in before:
                    if os.path.isfile(p):
                        tar.add(p, p.lstrip("/"))
            self._write(state, aside)
            problem = Store(self.full).check()
        except Exception as e:
            if moved:                              # en premier : cela rend la place dont le reste a besoin
                shutil.rmtree(state, ignore_errors=True)
                os.rename(aside, state)
            lost, copy = [p for p, kept in before.items() if not self._put_back(p, kept)], os.path.join(state, "avant-import.tar.gz")
            if not lost and os.path.exists(copy):
                os.unlink(copy)
            if running:
                store.restart()
            if lost:
                raise NotRestored(T("L'import a échoué ({0}), et ces fichiers n'ont pas pu être remis : {1}. Leur copie est dans {2}.", reason(e), ", ".join(lost), copy)) from e
            raise
        self.done.append(T("Configuration de {0} importée, avec ses comptes, ses noms et ses baux. L'ancienne est gardée dans {1}.", self.old['machine']['host'], aside))
        if self.extra:
            self.done.append(T("Fichiers de dnsmasq absents de l'export, retirés : ") + ", ".join(self.extra) + ".")
        if left := self.old.get("left"):
            self.warn.append(T("Trop gros, ces fichiers ne sont pas dans l'export : {0}. Recopiez-les depuis l'ancien serveur.", ", ".join(left)))
        try:
            self._finish(Store(self.full), problem, alive, state)
        except OSError as e:
            self.good = False
            self.warn.append(T("La configuration est en place, mais la fin de l'import a échoué : {0}.", reason(e)))
        return {"ok": not problem and self.good, "done": self.done, "todo": self.todo, "warn": self.warn, "log": self.log}

    @staticmethod
    def _keep(path: str) -> tuple[bytes, os.stat_result] | None:
        if not os.path.isfile(path):
            return None
        with open(path, "rb") as f:
            return f.read(), os.stat(path)

    @classmethod
    def _put_back(cls, path: str, kept: tuple[bytes, os.stat_result] | None) -> bool:
        """Remet un fichier comme il était, sans le réécrire s'il n'a pas changé. Faux si c'est impossible."""
        try:
            now = cls._keep(path)
            if kept is None:
                if now:
                    os.unlink(path)
                return True
            if not now or now[0] != kept[0]:
                atomic_write(path, kept[0].decode("utf-8", "surrogateescape"))
            os.chmod(path, kept[1].st_mode & 0o7777)
            os.chown(path, kept[1].st_uid, kept[1].st_gid)
            return True
        except OSError:
            return False

    def _adapt(self, path: str, text: str) -> str:
        for a, b in self.renamed.items():
            text = rename_card(text, a, b) if path in self.paths else text
        return text

    def _write(self, state: str, aside: str) -> None:
        texts = {}
        for p, text in self.texts.items():
            os.makedirs(os.path.dirname(p), exist_ok=True)
            if p == self.full["hosts"] and os.path.exists(p):
                with open(p, encoding="utf-8", errors="surrogateescape") as f:
                    text = merge_hosts(text, f.read())
            texts[p] = self._adapt(p, text)
        write_all(texts)
        for p in texts:
            info = self.entries["machine" + p][0]
            os.chmod(p, info.mode & 0o777)            # jamais de bit setuid
            try:
                shutil.chown(p, info.uname or "root", info.gname or "root")
            except LookupError:                        # ce compte n'existe pas ici : le fichier reste à root
                pass
        for p in self.extra:
            os.unlink(p)
        for name, (_, data) in self.entries.items():
            if name.startswith("state/"):
                target = os.path.join(state, name[len("state/"):])
                os.makedirs(os.path.dirname(target), mode=0o700, exist_ok=True)
                with os.fdopen(os.open(target, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "wb") as f:
                    f.write(data)
        # Un export d'avant la 2.8.0 ne dit rien de la langue : on garde celle choisie ici.
        kept = KEEP if os.path.exists(os.path.join(state, "interface.json")) else (*KEEP, "interface.json")
        for name in kept:
            path = os.path.join(aside, name)
            if os.path.isdir(path):
                shutil.copytree(path, os.path.join(state, name), dirs_exist_ok=True)
            elif os.path.isfile(path):
                shutil.copy2(path, os.path.join(state, name))
        # Réglages de l'interface : ceux de l'export, sauf ce qui décrit cette machine.
        if self.settings.get("listen", "0.0.0.0") not in ("0.0.0.0", "::", "", *self.own) and not self.settings["listen"].startswith("127."):
            self.warn.append(T("HomeNetwork n'écoutait que sur {0}, que cette machine n'a pas. Il écoute maintenant sur toutes ses adresses.", self.settings['listen']))
            self.settings["listen"] = self.full["listen"] = "0.0.0.0"
        os.makedirs(os.path.dirname(self.config), mode=0o700, exist_ok=True)
        said = {**self.settings, **{k: v for k, v in (read_json(self.config) or {}).items() if k in MINE}}
        atomic_write(self.config, json.dumps(said, indent=2, ensure_ascii=False) + "\n")
        self.lines = 0
        if self.moved:
            for p, role in Store(self.full).config(live=True).files.items():
                if role != "dhcphosts" and os.path.isfile(p):
                    with open(p, encoding="utf-8", errors="surrogateescape") as f:
                        text = f.read()
                    if (after := move_address(text, *self.moved)) != text:
                        self.lines += sum(a != b for a, b in zip(text.split("\n"), after.split("\n")))
                        atomic_write(p, after)
        # Les modifications en attente s'appuient sur le contenu des fichiers : elles suivent ce qui vient de changer.
        waiting = os.path.join(state, "pending.json")
        if saved := read_json(waiting):
            live = Store(self.full).config(live=True)
            for p, v in saved["files"].items():
                text = self._adapt(p, v["text"])
                if self.moved and live.files.get(p) != "dhcphosts":
                    text = move_address(text, *self.moved)
                v.update(text=text, base=sha(live.text(p)))
            write_private(waiting, json.dumps(saved))

    def _finish(self, store: Store, problem: str, alive: list[str], state: str) -> None:
        """dnsmasq ne démarre que s'il est à sa place : deux serveurs DHCP sur un même réseau se gênent."""
        service, was = dnsmasq(self.full), T(" ou ").join(self.expected)
        self.good, self.log = True, ""
        if self.renamed:
            self.done.append(T("Carte réseau adaptée : ") + ", ".join(T("{0} devient {1}", a, b) for a, b in self.renamed.items()) + ".")
        if left := [c for c in self.cards if c not in self.renamed]:
            self.warn.append(T("La carte réseau {0} n'existe pas ici. Corrigez-la page Réglages.", T(" et ").join(left)))
        if self.far:
            self.warn.append(T("Cette machine est sur un autre réseau : les plages DHCP et les adresses fixes sont à corriger, page Réglages."))
        if problem:
            service.disable()
            self.warn.append(T("dnsmasq n'a pas été démarré. {0} Corrigez la configuration, puis démarrez-le.", problem))
            return
        if time.time() - self.old["time"] > 30 * 86400:
            self.todo.append(T("Cet export a plus de 30 jours : reliez de nouveau Nginx Proxy Manager, page Proxy."))
        if self.moved:
            old, new = self.moved
            self.done.append(several(self.lines, T("Configuration adaptée à l'adresse {1} ({0} ligne)."), T("Configuration adaptée à l'adresse {1} ({0} lignes)."), new))
            if alive:
                service.disable()
                self.todo.append(T("Éteignez l'ancien serveur, qui répond encore, puis cliquez sur « Démarrer », en haut de la page. Deux serveurs DHCP à la fois se gêneraient."))
            self.todo += [T("Les appareils demandent encore leur DNS à {0} : coupez et rallumez leur réseau.", old),
                          T("Changez l'adresse sur les appareils et serveurs réglés à la main sur {0}, et dans Nginx Proxy Manager s'il mène à HomeNetwork.", old)]
            if read_json(os.path.join(state, "keys.json")):
                self.todo.append(T("Les machines qui n'acceptent vos clés SSH que depuis {0} refuseront ce serveur : page Connexions, « Voir le script ».", old))
            if in_ranges(new, [store.config(live=True).text(p) or "" for p in self.paths]):
                self.warn.append(T("{0} est dans la plage distribuée par le DHCP : un autre appareil pourrait la recevoir. Réduisez la plage, page Réglages.", new))
            if alive:
                return
        elif not self.home:
            service.disable()
            write_private(os.path.join(state, WAITING), json.dumps({"addresses": self.expected}))      # lu par resume()
            # Le serveur est chez lui à cette adresse-là, pas à celle d'aujourd'hui, qui est provisoire.
            write_private(os.path.join(state, KNOWN), json.dumps({"known": self.known}))
            if alive:
                self.todo.append(T("Éteignez l'ancien serveur, qui répond encore."))
            self.todo.append(T("Donnez l'adresse {0} à cette machine. dnsmasq démarrera tout seul.", was))
            return
        service.enable()
        self.good, self.log = store.restart()
        if self.good:
            self.done.append(T("dnsmasq tourne avec cette configuration."))
        else:
            self.warn.append(T("dnsmasq n'a pas démarré avec cette configuration."))


class Imports:
    """Import demandé depuis l'interface. L'export déchiffré reste en mémoire le temps de répondre aux questions."""
    LIFE = 900                 # secondes

    def __init__(self, store: Store, config: str = CONFIG):
        self.store, self.config, self.lock = store, config, threading.Lock()
        self.folder = os.path.join(store.s["state_dir"], "import")
        self.open_one: tuple[str, float, Import] | None = None

    def open(self, blob: bytes, phrase: str) -> dict:
        found = Import(blob, phrase, self.store.s, self.config)
        summary = found.summary()
        with self.lock:
            ident = os.urandom(16).hex()
            self.open_one = (ident, time.monotonic(), found)
        return {"id": ident, **summary}

    def run(self, ident: str, keep: bool, cards: bool) -> None:
        with self.lock:
            if not self.open_one or self.open_one[0] != ident or time.monotonic() - self.open_one[1] > self.LIFE:
                raise ConfError(T("Cet import a expiré : choisissez de nouveau le fichier."))
            found, self.open_one = self.open_one[2], None
        shutil.rmtree(self.folder, ignore_errors=True)
        os.makedirs(self.folder, mode=0o700)
        with os.fdopen(os.open(os.path.join(self.folder, "donnees"), os.O_WRONLY | os.O_CREAT, 0o600), "wb") as f:
            f.write(found.data)
        write_private(os.path.join(self.folder, "job.json"), json.dumps({"id": ident, "keep": keep, "cards": cards, "settings": self.store.s, "config": self.config, "lang": current()}))
        code, out = detached(self.store.s, f"{NAME}-import", os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                             sys.executable, "-B", "-m", f"{NAME}.backup", os.path.join(self.folder, "job.json"))
        if code:
            raise ConfError(T("L'import n'a pas démarré : {0}", out))

    def result(self, ident: str) -> dict | None:
        """Lisible sans compte, car l'import remplace les comptes. Le numéro, impossible à deviner, en tient lieu."""
        found = read_json(os.path.join(self.folder, "resultat.json")) or {}
        return found if ident and hmac.compare_digest(str(found.get("id", "")).encode(), ident.encode()) else None


def job(path: str) -> bool:
    """Le processus séparé : arrête HomeNetwork, importe, le relance, et laisse le compte rendu."""
    folder, todo = os.path.dirname(path), read_json(path)
    settings = todo["settings"]
    set_default(todo.get("lang", ""))
    with open(os.path.join(folder, "donnees"), "rb") as f:
        data = f.read()
    for name in ("donnees", "job.json"):               # en clair : ne reste pas sur le disque
        os.unlink(os.path.join(folder, name))
    time.sleep(0.8)                                    # laisse partir la réponse HTTP vers le navigateur
    service = interface(settings)
    service.stop()
    try:
        try:
            result = Import.opened(data, settings, todo["config"]).run(todo["keep"], todo["cards"])
        except Exception as e:  # noqa: BLE001
            result = {"ok": False, "failed": True, "done": [], "todo": [], "log": "",
                      "warn": [str(e) if isinstance(e, NotRestored) else T("L'import a échoué ({0}). La configuration d'avant a été remise.", reason(e))]}
        os.makedirs(folder, mode=0o700, exist_ok=True)
        write_private(os.path.join(folder, "resultat.json"), json.dumps({"id": todo["id"], "time": time.time(), **result}, ensure_ascii=False))
    finally:                                           # quoi qu'il arrive, même un compte rendu impossible à écrire, l'interface repart
        service.forgive()
        service.start()
    return result["ok"]


if __name__ == "__main__":
    sys.exit(0 if job(sys.argv[1]) else 1)
