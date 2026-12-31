"""Version de dnsmasq : celle qui est installée, celle que proposent les dépôts de la distribution, et le passage de l'une à l'autre.

  1. check()  : une fois par jour, « apt-get update » puis une simulation. S'il y a du nouveau, le paquet est téléchargé dans un coin et
                son dnsmasq relit la configuration en service : on sait avant de l'installer si elle lui convient ;
  2. update() : télécharge tout, refait cet essai, garde l'ancien paquet, installe, puis vérifie que dnsmasq répond. Sinon, l'ancien est remis.

Tout est téléchargé avant d'arrêter quoi que ce soit : ce serveur se sert souvent de son propre dnsmasq pour trouver les adresses.
Les fichiers de configuration restent les vôtres (--force-confold). Les paquets viennent des dépôts du système, avec leurs signatures.
"""
from __future__ import annotations

import contextvars
import glob
import gzip
import json
import os
import re
import shutil
import subprocess
import tempfile
import threading
import time

from .conf import ConfError
from .store import Store, run
from .update import DAY, read_json, write_private
from .lang import T, log as note

NAMES = ("dnsmasq-base", "dnsmasq-base-lua", "dnsmasq", "dnsmasq-utils")
WAIT = ["-o", "DPkg::Lock::Timeout=120"]           # une mise à jour automatique du système peut être en cours
QUIET = {"DEBIAN_FRONTEND": "noninteractive", "APT_LISTCHANGES_FRONTEND": "none", "NEEDRESTART_MODE": "l", "LC_ALL": "C.UTF-8"}


def complaint(out: str) -> str:
    """Ce qu'apt reproche, sans le reste de sa sortie."""
    found = [r[2:].strip() for r in out.splitlines() if r.startswith("E:")]
    return " ".join(found)[:400] or out.strip()[-400:]


class Package:
    def __init__(self, store: Store):
        self.store, self.path = store, os.path.join(store.s["state_dir"], "dnsmasq.json")
        self.saved: dict = read_json(self.path) or {}
        self.lock = threading.Lock()               # une recherche ou une mise à jour à la fois
        self.step, self.error, self.tried = "", "", 0.0
        self.version = store.version()             # numéro de dnsmasq lui-même, sans celui du paquet

    # -- état -----------------------------------------------------------------

    def installed(self) -> dict[str, str]:
        """Paquets de dnsmasq installés, avec leur version. Vide sans apt, ou si dnsmasq a été installé autrement."""
        if not shutil.which("apt-get"):
            return {}
        out = run(["dpkg-query", "-W", "-f=${Package} ${Version} ${db:Status-Status}\\n", *NAMES])[1]
        rows = [r.split() for r in out.splitlines() if r.endswith(" installed")]
        return {r[0]: r[1] for r in rows if len(r) == 3 and r[0] in NAMES}

    def _base(self, have: dict[str, str]) -> str:
        return next((have[n] for n in NAMES if n in have), "")

    def available(self) -> dict:
        """Nouvelle version trouvée à la dernière recherche, si elle n'a pas été installée depuis, par ici ou en SSH."""
        found = self.saved.get("found")
        return found if found and self.saved.get("installed") == self._base(self.installed()) else {}

    def status(self) -> dict:
        have = self.installed()
        return {"version": self.version, "package": self._base(have), "managed": bool(have), "system": self._system(), "checked": self.saved.get("checked", 0), "warn": self.saved.get("warn", ""),
                "found": self.available(), "step": self.step, "error": self.error, "last": self.saved.get("last")}

    @staticmethod
    def _system() -> str:
        try:
            with open("/etc/os-release", encoding="utf-8") as f:
                m = re.search(r'^PRETTY_NAME="?([^"\n]+)', f.read(), re.M)
            return m.group(1) if m else ""
        except OSError:
            return ""

    def _save(self, **changes) -> None:
        self.saved = {**self.saved, **changes}
        write_private(self.path, json.dumps(self.saved, ensure_ascii=False))

    # -- recherche --------------------------------------------------------------

    def _apt(self, *args: str, timeout: int = 180, cwd: str = "") -> str:
        if not cwd:
            code, out = run(["env", *(f"{k}={v}" for k, v in QUIET.items()), "apt-get", *WAIT, *args], timeout)
        else:                                      # « apt-get download » écrit là où il est lancé
            p = subprocess.run(["apt-get", *WAIT, *args], cwd=cwd, env={**os.environ, **QUIET}, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=timeout)
            code, out = p.returncode, p.stdout.decode("utf-8", "replace")
        if code:
            raise ConfError(T("apt a refusé : {0}", complaint(out)))
        return out

    def _plan(self, have: dict[str, str]) -> dict:
        """Ce que ferait la mise à jour, d'après une simulation. Vide : tout est à jour."""
        out = self._apt("-s", "install", "--only-upgrade", *have)
        rows = [m.groups() for r in out.splitlines() if (m := re.match(r"Inst (\S+) (?:\[([^\]]+)\] )?\((\S+) ([^\[\)]*)", r))]
        gone = [r.split()[1] for r in out.splitlines() if r.startswith("Remv ")]
        new = {name: version for name, _, version, _ in rows if name in have}
        if not new:
            return {}
        if gone:
            raise ConfError(T("Cette mise à jour retirerait {0} : faites-la en SSH, avec « apt install dnsmasq ».", ', '.join(gone)))
        return {"version": self._base(new), "packages": new, "others": sorted({name for name, *_ in rows} - set(have)),
                "security": any("security" in origin.lower() for name, _, _, origin in rows if name in have)}

    def _trial(self, plan: dict, folder: str) -> dict:
        """Télécharge le nouveau dnsmasq sans l'installer, et lui fait lire la configuration en service."""
        self._apt("download", *(f"{n}={v}" for n, v in plan["packages"].items()), cwd=folder)
        for deb in glob.glob(os.path.join(folder, "*.deb")):
            run(["dpkg-deb", "-x", deb, folder])
        binary = os.path.join(folder, "usr/sbin/dnsmasq")
        out = {"problem": "", "tried": False, "notes": self._notes(folder)}
        if os.path.exists(binary) and run([binary, "--version"])[0] == 0:       # sinon : il lui faut une bibliothèque pas encore installée
            out.update(tried=True, problem=self.store.check(binary=binary, live=True))
        return out

    def _room(self) -> tempfile.TemporaryDirectory:
        """Dossier de travail. Pas dans /tmp : beaucoup de serveurs interdisent d'y lancer un programme, or il faut y essayer dnsmasq."""
        return tempfile.TemporaryDirectory(prefix=".homenetwork-", dir=self.store.s["state_dir"])

    def _notes(self, folder: str) -> str:
        """Ce qui a changé depuis la version installée, d'après le journal de Debian (en anglais)."""
        for path in sorted(glob.glob(os.path.join(folder, "usr/share/doc/dnsmasq*/changelog.Debian.gz"))):
            try:
                with gzip.open(path, "rt", encoding="utf-8", errors="replace") as f:
                    text = f.read(200_000)
            except (OSError, EOFError):
                continue
            old = self._base(self.installed())
            cut = re.search(rf"^dnsmasq \({re.escape(old)}\)", text, re.M)
            kept = [r for r in (text[:cut.start()] if cut else text[:1500]).splitlines() if not r.startswith(" -- ")]
            return re.sub(r"\n{2,}", "\n", "\n".join(kept)).strip()[:4000]
        return ""

    def check(self) -> None:
        """Cherche une nouvelle version. Peut durer une minute : voir launch()."""
        have = self.installed()
        if not have:
            raise ConfError(T("dnsmasq n'a pas été installé par un paquet de ce système : HomeNetwork ne peut pas le mettre à jour."))
        self.step = T("Lecture des dépôts…")
        silent = [r for r in self._apt("update", "-q").splitlines() if r.startswith("W: Failed to fetch")]
        plan = self._plan(have)
        if plan:
            self.step = T("Essai de votre configuration avec la nouvelle version…")
            with self._room() as folder:
                plan.update(self._trial(plan, folder))
        self._save(checked=time.time(), installed=self._base(have), found=plan, warn=T("Un dépôt n'a pas répondu : il y a peut-être plus récent.") if silent else "")

    # -- mise à jour --------------------------------------------------------------

    def _outside(self, *cmd: str) -> tuple[int, str]:
        """Lance une installation hors de HomeNetwork : s'il s'arrêtait au milieu, elle irait quand même au bout."""
        return run([self.store.s["systemd_run"], "--quiet", "--wait", "--collect", "--pipe", "--unit=homenetwork-dnsmasq", *(f"--setenv={k}={v}" for k, v in QUIET.items()), *cmd], 600)

    def _answers(self) -> bool:
        return self.store.settled() or self.store.restart()[0]

    def update(self, user: str = "") -> None:
        have = self.installed()
        plan = self._plan(have)
        if not plan:
            self._save(installed=self._base(have), found={})
            raise ConfError(T("dnsmasq est déjà à jour."))
        old, new, keep = self._base(have), plan["version"], ["-o", "Dpkg::Options::=--force-confdef", "-o", "Dpkg::Options::=--force-confold"]
        with self._room() as folder:
            self.step = T("Téléchargement…")
            self._apt("-y", "install", "--only-upgrade", "--download-only", *have, timeout=600)
            back, fresh = os.path.join(folder, "avant"), os.path.join(folder, "apres")
            os.mkdir(back)
            os.mkdir(fresh)
            self.step = T("Essai de votre configuration avec la nouvelle version…")
            if problem := self._trial(plan, fresh)["problem"]:
                raise ConfError(T("Rien n'a changé : la version {0} ne veut pas de votre configuration. {1}", new, problem))
            try:                                   # l'ancien paquet n'est plus toujours dans les dépôts
                self._apt("download", *(f"{n}={have[n]}" for n in plan["packages"]), cwd=back)
            except (ConfError, subprocess.TimeoutExpired):
                pass
            debs = sorted(glob.glob(os.path.join(back, "*.deb")))
            with self.store.lock:                  # personne n'applique une modification pendant ce temps
                self.step = T("Installation : dnsmasq redémarre…")
                was = self.store.active()
                code, out = self._outside("apt-get", *WAIT, "-y", *keep, "install", "--only-upgrade", *have)
                good = code == 0
                if was:
                    good = self._answers() and good
                elif self.store.active():          # arrêté exprès, ou en attente de l'ancien serveur : il le reste
                    self.store.control("stop")
                text = T("dnsmasq est passé de {0} à {1}.", old, new)
                if not good:
                    self.step = T("La nouvelle version ne marche pas : retour à l'ancienne…")
                    log = "\n".join(x for x in (out[-3000:], self.store.journal(25)) if x)
                    if code and self.installed() == have and self.store.active() == was:
                        text = T("apt n'a rien installé : la version {0} est toujours là et dnsmasq tourne.", old) if was else T("apt n'a rien installé : la version {0} est toujours là.", old)
                    elif debs and self._outside("dpkg", "--force-confold", "--force-downgrade", "-i", *debs)[0] == 0 and (not was or self._answers()):
                        text = T("La version {0} n'a pas marché. L'ancienne ({1}) a été remise et dnsmasq tourne.", new, old) if was else T("La version {0} n'a pas marché. L'ancienne ({1}) a été remise.", new, old)
                    elif was and self.store.active():
                        text = T("L'installation de {0} s'est mal terminée, mais dnsmasq tourne. Sur le serveur : apt install -f", new)
                    else:
                        text = T("La version {0} n'a pas marché, et l'ancienne n'a pas pu être remise. Sur le serveur : apt install -f, puis journalctl -u {1}", new, self.store.s['service'])
        self.version = self.store.version()
        now = self._base(self.installed())
        self._save(installed=now, found={} if good else self.saved.get("found", {}), last={"time": time.time(), "ok": good, "from": old, "to": new, "user": user, "text": text, "log": "" if good else log})
        note("Mise à jour de dnsmasq demandée par {0} : {1}", user or '-', text)

    # -- en arrière-plan ------------------------------------------------------------

    def launch(self, work, *args) -> None:
        """Lance une recherche ou une mise à jour ; l'interface en suit l'avancement par status()."""
        if not self.lock.acquire(blocking=False):
            raise ConfError(T("Une recherche ou une mise à jour de dnsmasq est déjà en cours."))
        self.step, self.error, self.tried = T("Préparation…"), "", time.time()

        def job():
            try:
                work(*args)
            except ConfError as e:
                self.error = str(e)
            except (OSError, ValueError, subprocess.SubprocessError) as e:
                self.error = T("Échec inattendu : {0}", e)
            finally:
                self.step = ""
                self.lock.release()
        threading.Thread(target=contextvars.copy_context().run, args=(job,), daemon=True, name="dnsmasq").start()          # dans la langue de qui le demande

    def daily(self) -> None:
        """Une recherche par jour. Après un échec, on attend une heure."""
        if time.time() - self.saved.get("checked", 0) > DAY and time.time() - self.tried > 3600 and self.installed():
            try:
                self.launch(self.check)
            except ConfError:
                pass
