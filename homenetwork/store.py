"""Modifications en attente, validation, application, historique, service et baux.

Le circuit d'une modification :

  1. elle est gardée « en attente » dans /var/lib/homenetwork (rien ne change
     dans /etc) et vérifiée tout de suite par « dnsmasq --test » sur une copie ;
  2. « Appliquer » écrit les fichiers puis redémarre le service ;
  3. si dnsmasq ne redémarre pas, les anciens fichiers sont remis et le service
     est relancé avec l'ancienne configuration.

Comme /etc ne change qu'à l'étape 2, un reboot ou une suppression de bail ne met
jamais en service une configuration à moitié faite.
"""
from __future__ import annotations

import collections
import difflib
import hashlib
import json
import os
import re
import tempfile
import threading
import time

from .conf import CRITICAL, IPV4, LONGEST, Config, ConfError, bare_key, refuse_dangerous
from .lang import T, reason
from .system import dnsmasq, run

NAME = __package__             # « homenetwork » : nom du paquet, des dossiers, du service et de la commande
CONFIG = f"/etc/{NAME}/config.json"
COMMAND = f"/usr/local/sbin/{NAME}"
DEFAULTS = {
    "listen": "0.0.0.0",
    "port": 8053,
    "service": "dnsmasq",
    "dnsmasq_conf": "/etc/dnsmasq.conf",
    "conf_dir": "auto",                # "auto" : lu dans /etc/default/dnsmasq (Debian, Ubuntu)
    "hosts": "/etc/hosts",
    "managed_file": "auto",            # où vont les directives qui n'ont pas encore de voisine
    "lease_file": "auto",
    "state_dir": f"/var/lib/{NAME}",
    "reverse_name": "reverse",         # nom DNS du premier reverse proxy, tant qu'aucun n'est enregistré
    "direct_label": "ip",              # nom.ip.domaine = adresse réelle du service
    "dnsmasq": "dnsmasq",
    "systemctl": "systemctl",
    "journalctl": "journalctl",
    # Mise à jour de l'interface elle-même (update.py)
    "repo": "nipoutch/HomeNetwork",
    "github_api": "https://api.github.com",
    "app_dir": f"/opt/{NAME}",
    "app_service": NAME,
    "unit_file": f"/etc/systemd/system/{NAME}.service",
    "systemd_run": "systemd-run",
}


class ApplyError(ConfError):
    def __init__(self, message: str, log: str = ""):
        super().__init__(message)
        self.log = log


def write_all(texts: dict[str, str]) -> None:
    """Remplace plusieurs fichiers ensemble, en gardant leurs droits et leur propriétaire.

    Chaque copie est entière avant la première mise en place : un disque plein n'en change donc aucun.
    """
    ready = []
    try:
        for name, text in texts.items():
            path, data = os.path.realpath(name), text.encode("utf-8", "surrogateescape")
            st = os.stat(path) if os.path.exists(path) else None
            # Le point initial évite que dnsmasq ne lise le fichier temporaire dans un conf-dir.
            fd, tmp = tempfile.mkstemp(prefix=".homenetwork-", dir=os.path.dirname(path))
            ready.append((tmp, path, data))
            with os.fdopen(fd, "wb") as f:
                f.write(data)
                f.flush()
                os.fsync(f.fileno())
            os.chmod(tmp, st.st_mode & 0o7777 if st else 0o644)
            if st:
                os.chown(tmp, st.st_uid, st.st_gid)
        for tmp, path, data in ready:
            try:
                os.replace(tmp, path)
            except OSError:            # fichier monté individuellement : on écrit dedans
                with open(path, "wb") as f:
                    f.write(data)
    finally:
        for tmp, *_ in ready:
            if os.path.exists(tmp):
                os.unlink(tmp)


def atomic_write(path: str, text: str) -> None:
    """Remplace un fichier d'un bloc."""
    write_all({path: text})


def put_back(texts: dict[str, str | None]) -> None:
    """Remet des fichiers comme ils étaient. Rien : ce fichier n'existait pas. Ceux qui n'ont pas changé ne sont pas réécrits."""
    def now(path: str) -> bytes | None:
        try:
            with open(path, "rb") as f:
                return f.read()
        except OSError:
            return None
    changed = {p: t for p, t in texts.items() if now(p) != (None if t is None else t.encode("utf-8", "surrogateescape"))}
    for path in [p for p, t in changed.items() if t is None]:
        os.unlink(path)
    write_all({p: t for p, t in changed.items() if t is not None})


def sha(text: str | None) -> str | None:
    return None if text is None else hashlib.sha256(text.encode("utf-8", "surrogateescape")).hexdigest()


def diff(before: str | None, after: str | None, path: str) -> str:
    a, b = (before or "").split("\n"), (after or "").split("\n")
    return "\n".join(difflib.unified_diff(a, b, path, path, lineterm="", n=2))


# Ce que « log-queries » écrit pour chaque nom demandé par un appareil.
QUERY = re.compile(r"\b(query(-\w+)?\[|forwarded |reply |cached |cached-stale |validation |gave up |(config|DHCP|/\S+) \S+ is |dnssec-)|\bauth\[")


def without_queries(journal: str) -> str:
    """Journal sans les requêtes DNS des appareils."""
    rows = journal.split("\n")
    kept = [r for r in rows if not QUERY.search(r)]
    if len(kept) < len(rows):
        kept.append(T("({0} lignes de requêtes DNS retirées)", len(rows) - len(kept)))
    return "\n".join(kept)


class UsefulLog:
    """Dernières lignes d'un fichier journal, sans les requêtes DNS.

    Avec « log-queries », les lignes utiles sont noyées : on les cherche loin en arrière la première
    fois, puis on ne lit que ce qui a été ajouté.
    """

    BACK, KEEP = 32 * 1024 * 1024, 5000

    def __init__(self):
        self.lock = threading.Lock()
        self.file, self.pos, self.rows = None, 0, collections.deque(maxlen=self.KEEP)

    def read(self, path: str, lines: int) -> str:
        with self.lock, open(path, "rb") as f:
            st = os.fstat(f.fileno())
            if self.file != (path, st.st_ino) or st.st_size < self.pos:      # autre fichier, ou vidé par la rotation
                self.file, self.pos = (path, st.st_ino), max(0, st.st_size - self.BACK)
                self.rows.clear()
                f.seek(self.pos)
                if self.pos:                       # on tombe au milieu d'une ligne : elle ne serait pas reconnue
                    self.pos += len(f.readline())
            f.seek(self.pos)
            while chunk := f.readlines(1024 * 1024):
                for row in chunk:
                    if not row.endswith(b"\n"):    # ligne en cours d'écriture : au prochain passage
                        break
                    self.pos += len(row)
                    if not QUERY.search(text := row.decode("utf-8", "replace").rstrip()):
                        self.rows.append(text)
            return "\n".join(list(self.rows)[-lines:])


class Store:
    def __init__(self, settings: dict):
        self.s = {**DEFAULTS, **settings}
        self.service = dnsmasq(self.s)
        self.lock = threading.RLock()
        os.makedirs(os.path.join(self.s["state_dir"], "versions"), mode=0o700, exist_ok=True)
        self.pending_file = os.path.join(self.s["state_dir"], "pending.json")
        self.pending: dict[str, dict] = {}      # chemin -> {"base": empreinte, "text": contenu}
        self.labels: list[str] = []
        self.useful = UsefulLog()
        try:
            with open(self.pending_file, encoding="utf-8") as f:
                saved = json.load(f)
            self.pending, self.labels = saved["files"], saved["labels"]
        except (OSError, ValueError, KeyError):
            pass

    # -- emplacement des fichiers -------------------------------------------

    @property
    def conf_dir(self) -> str | None:
        if self.s["conf_dir"] != "auto":
            return self.s["conf_dir"] or None
        try:
            with open("/etc/default/dnsmasq", encoding="utf-8", errors="replace") as f:
                found = re.findall(r"^\s*CONFIG_DIR=[\"']?([^\"'\s#]+)", f.read(), re.M)
            return found[-1] if found else None
        except OSError:
            return None

    def config(self, live: bool = False) -> Config:
        overlay = {} if live else {p: v["text"] for p, v in self.pending.items()}
        return Config(self.s["dnsmasq_conf"], self.conf_dir, self.s["hosts"], overlay)

    def managed(self, conf: Config) -> str:
        """Fichier qui reçoit une directive dont c'est la première occurrence."""
        if self.s["managed_file"] != "auto":
            return self.s["managed_file"]
        for path, filters in conf.dirs:
            only = [f[1:] for f in filters if f.startswith("*")]
            if ".conf" not in filters and (not only or ".conf" in only) and os.path.isdir(path):
                return os.path.join(path, "90-interface.conf")
        return conf.main

    def lease_file(self) -> str:
        if self.s["lease_file"] != "auto":
            return self.s["lease_file"]
        return self.config(live=True).first("dhcp-leasefile") or "/var/lib/misc/dnsmasq.leases"

    # -- modifications en attente --------------------------------------------

    def _save_pending(self) -> None:
        if self.pending:
            atomic_write(self.pending_file, json.dumps({"files": self.pending, "labels": self.labels}))
            os.chmod(self.pending_file, 0o600)
            return
        self.labels = []                   # plus rien en attente : pas de fichier, donc rien à écrire, même sur un disque plein
        if os.path.exists(self.pending_file):
            os.unlink(self.pending_file)

    def stage(self, texts: dict[str, str], label: str, trusted: bool = False) -> None:
        """Ajoute des contenus de fichiers aux modifications en attente.

        trusted : contenu qui a déjà été en service ici (historique), et non une saisie.
        """
        with self.lock:
            old_pending, old_labels = dict(self.pending), list(self.labels)
            live = self.config(live=True)
            for path, text in texts.items():
                current = live.text(path)
                base = self.pending[path]["base"] if path in self.pending else sha(current)
                if text == (current or ""):
                    self.pending.pop(path, None)
                else:
                    self.pending[path] = {"base": base, "text": text}
            if self.pending == old_pending:
                return
            try:
                if not trusted:
                    self._refuse(live, texts)
                if problem := self.check():
                    raise ConfError(problem)
                self.labels = old_labels + [label]
                self._save_pending()
            except Exception:                  # refusé, ou impossible à enregistrer : rien n'est en attente de plus
                self.pending, self.labels = old_pending, old_labels
                raise

    def _refuse(self, live: Config, texts: dict[str, str]) -> None:
        """Voir conf.refuse_dangerous. Les lignes déjà dans les fichiers du serveur ne sont pas remises en cause."""
        known = {ln.raw for ln in live.lines if ln.role == "conf"}
        main, folder = os.path.dirname(self.s["dnsmasq_conf"]), (self.conf_dir or "").split(",")[0].rstrip("/")
        more = [d + "/" for d in (main, folder) if d and d not in ("/etc", "/")]
        conf = self.config()
        for path, text in texts.items():
            if CRITICAL.match(os.path.realpath(path)):
                raise ConfError(T("{0} appartient au système : il ne s'écrit pas depuis l'interface.", path))
            # Même dans un fichier de noms : une autre ligne pourrait ensuite le faire lire comme une configuration.
            old = set((live.text(path) or "").split("\n")) if live.files.get(path) == conf.files.get(path) else set()
            refuse_dangerous(text.split("\n"), known | old, more)
        # Et ce que ces lignes font lire en plus : un fichier inclus compte autant que celui qui l'inclut.
        refuse_dangerous([ln.raw for ln in conf.lines if ln.role == "conf" and ln.path not in texts], known, more)

    def edit(self, func, *args, said: str = "", topic: str = "") -> None:
        """Applique une fonction d'édition de conf.py à la configuration en attente.

        said : résumé à la place du libellé habituel. Il commence par `topic`, et remplace celui qui attend déjà sur le même sujet.
        """
        with self.lock:
            conf = self.config()
            edits, label = func(conf, self.managed(conf), *args)
            texts = edits.texts()
            if texts and label:
                before = self.labels
                if said:
                    self.labels = [x for x in before if not x.startswith(topic)]
                try:
                    self.stage(texts, said or label)
                except Exception:
                    self.labels = before
                    raise

    def discard(self) -> None:
        with self.lock:
            self.pending = {}
            self._save_pending()

    def check(self, binary: str = "", live: bool = False) -> str:
        """Passe la configuration en attente à « dnsmasq --test ». Renvoie l'erreur ou "".

        binary : un autre dnsmasq que celui du système ; live : la configuration en service, sans les modifications en attente.
        """
        conf = self.config(live)
        paths = [p for p, role in conf.files.items() if role == "conf"]
        with tempfile.TemporaryDirectory(prefix="homenetwork-") as tmp:
            names = {}
            for i, path in enumerate(paths):
                # Les inclusions sont neutralisées (numéros de ligne conservés) : chaque
                # fichier inclus est déjà dans la liste, sous sa forme modifiée.
                # Même « --test » lance un conf-script, en root : il ne doit pas passer, quelle que soit son écriture.
                rows = ["#" if bare_key(r) in ("conf-file", "conf-dir", "conf-script") or r.lstrip().startswith("#") and len(r) > LONGEST // 4 else r
                        for r in (conf.text(path) or "").split("\n")]
                copy = os.path.join(tmp, f"{i}.conf")
                names[copy] = path
                with open(copy, "w", encoding="utf-8", errors="surrogateescape") as f:
                    f.write("\n".join(rows))
            main = os.path.join(tmp, "main")
            with open(main, "w", encoding="utf-8") as f:
                f.write("".join(f"conf-file={c}\n" for c in names))
            code, out = run([binary or self.s["dnsmasq"], "--test", "-C", main])
        if code == 0:
            return ""
        for copy, path in names.items():
            out = out.replace(copy, path)
        out = re.sub(r"^\s*dnsmasq:\s*", "", out.strip())
        out = re.sub(r" at line (\d+) of (\S+)", r" (ligne \1 de \2)", out)
        return T("dnsmasq refuse cette configuration : {0}", out)

    def conflicts(self) -> list[str]:
        """Fichiers modifiés en SSH depuis qu'ils ont des changements en attente."""
        live = self.config(live=True)
        return [p for p, v in self.pending.items() if sha(live.text(p)) != v["base"]]

    def changes(self) -> list[dict]:
        live = self.config(live=True)
        return [{"file": p, "diff": diff(live.text(p), v["text"], p)} for p, v in sorted(self.pending.items())]

    def apply(self, user: str = "", force: bool = False) -> dict:
        with self.lock:
            if not self.pending:
                raise ConfError(T("Il n'y a rien à appliquer."))
            changed = self.conflicts()
            if changed and not force:
                raise ApplyError(T("Modifié en dehors de l'interface depuis vos changements : ") + ", ".join(changed) +
                                 T(". Abandonnez les modifications en attente puis refaites-les."))
            problem = self.check()
            if problem:
                raise ApplyError(problem)
            live = self.config(live=True)
            before = {p: live.text(p) for p in self.pending}
            after = {p: v["text"] for p, v in self.pending.items()}
            # L'historique d'abord : s'il ne peut pas s'écrire, mieux vaut le savoir avant d'avoir changé quoi que ce soit.
            entry = {"time": time.time(), "user": user, "labels": self.labels, "before": before, "after": after}
            name = time.strftime("%Y%m%d-%H%M%S") + f"-{int(time.time() * 1000) % 1000:03d}.json"
            target = os.path.join(self.s["state_dir"], "versions", name)
            try:
                atomic_write(target, json.dumps(entry))
                os.chmod(target, 0o600)
                write_all(after)
            except OSError as e:
                put_back(before)
                if os.path.exists(target):
                    os.unlink(target)
                raise ApplyError(T("Écriture impossible ({0}) : rien n'a changé, et vos modifications attendent toujours.", reason(e))) from None
            ok, log = self.restart()
            if not ok:
                put_back(before)
                os.unlink(target)
                back, log2 = self.restart()
                raise ApplyError(
                    T("dnsmasq n'a pas redémarré avec cette configuration. ") +
                    (T("L'ancienne a été remise et le service tourne.") if back else
                     T("L'ancienne a été remise, mais le service ne repart toujours pas : voyez le journal ci-dessous.")),
                    log if back else log + "\n" + log2)
            for old in self._versions()[100:]:
                os.unlink(os.path.join(self.s["state_dir"], "versions", old + ".json"))
            self.pending = {}
            self._save_pending()
            return {"count": len(entry["labels"])}

    # -- historique -----------------------------------------------------------

    def _versions(self) -> list[str]:
        names = os.listdir(os.path.join(self.s["state_dir"], "versions"))
        return sorted((n[:-5] for n in names if re.fullmatch(r"\d{8}-\d{6}-\d{3}\.json", n)), reverse=True)

    def _version(self, ident: str) -> dict:
        if ident not in self._versions():
            raise ConfError(T("Cette version n'existe plus."))
        with open(os.path.join(self.s["state_dir"], "versions", ident + ".json"), encoding="utf-8") as f:
            return json.load(f)

    def history(self) -> list[dict]:
        out = []
        for ident in self._versions():
            v = self._version(ident)
            out.append({"id": ident, "time": v["time"], "labels": v["labels"], "user": v.get("user", ""),
                        "files": [{"file": p, "diff": diff(v["before"][p], v["after"][p], p)} for p in sorted(v["after"])]})
        return out

    def restore(self, ident: str) -> None:
        """Remet en attente l'état qui précédait une version (on remonte jusqu'à elle)."""
        with self.lock:
            if self.pending:
                raise ConfError(T("Appliquez ou abandonnez d'abord les modifications en attente."))
            wanted: dict[str, str] = {}
            for v in self._versions():
                wanted.update({p: t or "" for p, t in self._version(v)["before"].items()})
                if v == ident:
                    break
            else:
                raise ConfError(T("Cette version n'existe plus."))
            labels = self._version(ident)["labels"]
            self.stage(wanted, T("Retour à l'état d'avant : ") + "; ".join(labels[:3]) + ("…" if len(labels) > 3 else ""), trusted=True)

    # -- service ----------------------------------------------------------------

    def active(self) -> bool:
        return self.service.active()

    def settled(self) -> bool:
        """Vrai si le service est actif et le reste une demi-seconde plus tard."""
        deadline = time.time() + 5
        while time.time() < deadline:
            if self.active():
                time.sleep(0.5)
                return self.active()
            time.sleep(0.2)
        return False

    def restart(self) -> tuple[bool, str]:
        self.service.forgive()
        code, out = self.service.restart()
        if code == 0 and self.settled():
            self._lasting()
            return True, ""
        return False, "\n".join(x for x in (out, self.journal(25)) if x)

    def _lasting(self) -> None:
        """Démarré depuis l'interface, dnsmasq doit aussi démarrer avec la machine : un import a pu l'en empêcher."""
        if not self.service.enabled():
            self.service.enable()

    def control(self, action: str) -> None:
        with self.lock:
            if action == "restart":
                ok, log = self.restart()
                if not ok:
                    raise ApplyError(T("dnsmasq n'a pas redémarré."), log)
            elif action == "start":
                self.service.forgive()
                code, out = self.service.start()
                if code or not self.settled():
                    raise ApplyError(T("dnsmasq n'a pas démarré."), out + "\n" + self.journal(25))
                self._lasting()
            elif action == "stop":
                code, out = self.service.stop()
                if code:
                    raise ApplyError(T("dnsmasq ne s'est pas arrêté."), out)
            else:
                raise ConfError(T("Action inconnue."))

    def status(self) -> dict:
        state, began = self.service.state()
        since = time.time() - (time.monotonic() - began) if state == "active" and began else None
        # Un fichier édité en SSH après le démarrage n'est pas encore pris en compte.
        stale = []
        if since:
            conf = self.config(live=True)
            # dnsmasq surveille lui-même ces dossiers : pas besoin de le redémarrer.
            watched = {os.path.realpath(ln.value) for key in ("hostsdir", "dhcp-hostsdir") for ln in conf.get(key)}
            for path in conf.files:
                try:
                    if os.path.dirname(os.path.realpath(path)) not in watched and os.path.getmtime(path) > since + 1:
                        stale.append(path)
                except OSError:
                    pass
        return {"active": state == "active", "state": state, "since": since, "stale": stale}

    def version(self) -> str:
        code, out = run([self.s["dnsmasq"], "--version"])
        m = re.search(r"version (\S+)", out)
        return m.group(1) if code == 0 and m else ""

    def log_file(self) -> str:
        """Fichier où dnsmasq écrit son journal, ou "" s'il passe par celui du système."""
        facility = self.config(live=True).first("log-facility") or ""
        return facility if facility.startswith("/") else ""

    def journal(self, lines: int = 200, queries: bool = True) -> str:
        """Dernières lignes du journal. Sans « queries », celles qui disent qui visite quoi sont écartées."""
        if facility := self.log_file():
            try:
                if not queries:
                    return self.useful.read(facility, lines)
                with open(facility, "rb") as f:
                    f.seek(0, os.SEEK_END)
                    f.seek(max(0, f.tell() - lines * 300))
                    return "\n".join(f.read().decode("utf-8", "replace").splitlines()[-lines:])
            except OSError as e:
                return T("Journal {0} illisible : {1}", facility, reason(e))
        count = lines if queries else max(lines, 20000)
        text = self.service.journal(count)
        return text if queries else "\n".join([r for r in text.split("\n") if not QUERY.search(r)][-lines:])

    # -- baux -----------------------------------------------------------------

    def leases(self) -> list[dict]:
        """Lit le fichier de baux : « expiration mac ip nom client-id »."""
        out, v6 = [], False
        try:
            with open(self.lease_file(), encoding="utf-8", errors="replace") as f:
                rows = f.read().splitlines()
        except OSError:
            return []
        for row in rows:
            p = row.split()
            if p and p[0] == "duid":
                v6 = True
                continue
            if len(p) < 4 or not p[0].isdigit() or not (":" in p[2] if v6 else IPV4.fullmatch(p[2])):
                continue
            out.append({"expires": int(p[0]), "mac": "" if v6 else p[1].lower(), "ip": p[2],
                        "name": "" if p[3] == "*" else p[3],
                        "clientid": "" if len(p) < 5 or p[4] == "*" else p[4].lower(), "v6": v6})
        return out

    def delete_leases(self, ips: list[str]) -> int:
        """Supprime des baux.

        dnsmasq garde ses baux en mémoire et réécrit le fichier : il faut donc
        l'arrêter, retirer les lignes, puis le relancer (moins d'une seconde).
        """
        with self.lock:
            wanted = set(ips)
            if not wanted & {le["ip"] for le in self.leases()}:
                raise ConfError(T("Ce bail n'existe plus."))
            path, was_active = self.lease_file(), self.active()
            if was_active:
                code, out = self.service.stop()
                if code:
                    raise ApplyError(T("dnsmasq ne s'est pas arrêté, aucun bail supprimé."), out)
            try:
                with open(path, encoding="utf-8", errors="surrogateescape", newline="") as f:
                    rows = f.read().split("\n")
                kept = [r for r in rows if not (len(r.split()) >= 4 and r.split()[0].isdigit() and r.split()[2] in wanted)]
                if len(kept) != len(rows):
                    atomic_write(path, "\n".join(kept))
            finally:
                if was_active:
                    self.control("start")
            return len(rows) - len(kept)
