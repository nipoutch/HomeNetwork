"""Mise à jour de HomeNetwork depuis l'interface, à partir des Releases GitHub du dépôt.

  1. check()    : dernière Release publiée, comparée à la version en service ;
  2. install()  : télécharge le code du commit étiqueté, le contrôle, l'essaie à blanc,
                  puis confie le remplacement à un processus séparé (system.py), car
                  un service ne peut pas survivre à son propre redémarrage ;
  3. apply_job(): ce processus remplace le code, redémarre HomeNetwork et attend que la
                  nouvelle version réponde. Sinon il remet l'ancienne.

Ne sont remplacés que le code (/opt/homenetwork/homenetwork) et l'unité systemd qu'il contient. Comptes, réglages,
historique et configuration de dnsmasq ne sont jamais touchés. Le service dnsmasq non plus.

Deux canaux, au choix de chaque serveur : « stable » (les Releases de la branche main) et « early » (les versions d'essai de la branche early,
comme 2.10.0-beta.1, et les stables plus récentes). Une version d'essai peut changer le format des données, qu'une stable ne saurait plus
lire. En quittant une stable pour une version d'essai, son code et ses données sont donc gardés dans « stable » : y revenir remet les deux.

Le code installé tourne en root : le certificat HTTPS est toujours vérifié, et le dépôt ne
se change que dans /etc/homenetwork/config.json, pas depuis l'interface.
"""
from __future__ import annotations

import http.client
import io
import json
import os
import re
import shutil
import sys
import tarfile
import tempfile
import threading
import time
import urllib.error
import urllib.request

from . import VERSION
from .conf import ConfError
from .store import NAME
from .system import detached, interface, reload, run
from .lang import T, current, reason, set_default

MAX_ARCHIVE = 30 * 1024 * 1024
DAY = 86400
UNIT = "systemd.service"     # l'unité systemd, rangée avec le code
CHANNELS = ("stable", "early")
# Ce qu'un retour à la stable laisse en place : l'historique de dnsmasq, qui suit ses fichiers, et ce qui tient à la machine ou au moment.
# Une version d'essai ne doit donc pas changer le format de ces fichiers-là.
STAY = {"update", "versions", "pending.json", "secret", "sessions.json", "running.json", "import", "reprise.json", "adresse.json"}


def version_tuple(text: str) -> tuple[int, ...]:
    """Pour comparer : 2.9.0 < 2.10.0-beta.1 < 2.10.0-beta.2 < 2.10.0. Vide si ce n'est pas un numéro de version."""
    m = re.fullmatch(r"[vV]?(\d+(?:\.\d+){1,3})(?:-beta\.(\d+))?", str(text or "").strip())
    if not m:
        return ()
    parts = [int(x) for x in m.group(1).split(".")]
    return tuple(parts + [0] * (4 - len(parts)) + ([0, int(m.group(2))] if m.group(2) else [1, 0]))


def is_beta(version: str) -> bool:
    return version_tuple(version)[4:5] == (0,)


def read_json(path: str) -> dict | None:
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return None


def write_private(path: str, text: str | bytes) -> None:
    """Écrit un fichier d'un bloc, lisible de root seulement. Interrompue ou sans place, l'écriture laisse l'ancien intact."""
    fd, tmp = tempfile.mkstemp(prefix=".homenetwork-", dir=os.path.dirname(path))      # un nom à soi : deux écritures en même temps ne se mélangent pas
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(text.encode() if isinstance(text, str) else text)
        os.replace(tmp, path)
    except BaseException:
        os.unlink(tmp)
        raise


def code_version(folder: str) -> str:
    """Version écrite dans un dossier de code, lue sans l'exécuter."""
    try:
        with open(os.path.join(folder, NAME, "__init__.py"), encoding="utf-8") as f:
            m = re.search(r'^VERSION = "([^"]+)"', f.read(), re.M)
        return m.group(1) if m else ""
    except OSError:
        return ""


class _HttpsOnly(urllib.request.HTTPRedirectHandler):
    """Le code téléchargé s'exécute en root : une redirection vers une adresse en clair est refusée."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if req.full_url.startswith("https://") and not newurl.startswith("https://"):
            raise urllib.error.HTTPError(newurl, code, T("redirection sans chiffrement refusée"), headers, fp)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


class Updater:
    def __init__(self, settings: dict):
        self.s = settings
        self.dir = os.path.join(settings["state_dir"], "update")
        os.makedirs(self.dir, mode=0o700, exist_ok=True)
        # Avant l'ouverture du dépôt, un jeton GitHub était gardé ici. Il ne sert plus : un secret inutile s'efface.
        stale = os.path.join(settings["state_dir"], "github-token")
        if os.path.exists(stale):
            os.unlink(stale)
        self.lock = threading.Lock()
        self.started = 0.0
        self.tried = 0.0

    def path(self, *parts: str) -> str:
        return os.path.join(self.dir, *parts)

    # -- canal ------------------------------------------------------------------

    @property
    def channel(self) -> str:
        found = (read_json(self.path("channel.json")) or {}).get("channel")
        return found if found in CHANNELS else "stable"

    def choose(self, channel: str) -> None:
        """Change de canal. Rien n'est installé : seules les versions proposées changent."""
        if channel not in CHANNELS:
            raise ConfError(T("Ce canal n'existe pas."))
        with self.lock:
            if self.busy():
                raise ConfError(T("Une mise à jour est déjà en cours."))
            write_private(self.path("channel.json"), json.dumps({"channel": channel}))
            if os.path.exists(self.path("latest.json")):      # elle venait de l'autre canal
                os.unlink(self.path("latest.json"))
        try:
            self.check()
        except (ConfError, ValueError):
            pass                           # GitHub ne répond pas : le choix est gardé, la recherche se refera

    def kept(self) -> dict | None:
        """La version stable quittée pour une version d'essai : {"version", "time"}."""
        found = read_json(self.path("stable", "info.json")) if is_beta(VERSION) else None
        return found if found and code_version(self.path("stable")) == found.get("version") else None

    # -- GitHub ----------------------------------------------------------------

    def _get(self, path: str, limit: int) -> bytes:
        req = urllib.request.Request(f"{self.s['github_api']}/repos/{self.s['repo']}/{path}", headers={
            "User-Agent": f"HomeNetwork/{VERSION}", "Accept": "application/vnd.github+json", "X-GitHub-Api-Version": "2022-11-28"})
        try:
            with urllib.request.build_opener(_HttpsOnly).open(req, timeout=30) as res:
                data = res.read(limit + 1)
        except urllib.error.HTTPError as e:
            raise ConfError({
                403: T("GitHub a reçu trop de requêtes de votre connexion. Réessayez dans une heure."),
                429: T("GitHub a reçu trop de requêtes de votre connexion. Réessayez dans une heure."),
                404: T("Aucune version trouvée sur GitHub."),
            }.get(e.code, T("GitHub a répondu une erreur {0}.", e.code))) from None
        except (OSError, http.client.HTTPException) as e:
            raise ConfError(T("GitHub est injoignable depuis ce serveur ({0}).", reason(e.reason if isinstance(getattr(e, "reason", None), BaseException) else e))) from None
        if len(data) > limit:
            raise ConfError(T("La réponse de GitHub est anormalement grosse, rien n'a été installé."))
        return data

    def check(self) -> dict:
        self.tried = time.time()
        channel = self.channel
        if channel == "early":             # la plus récente des deux canaux : une stable remplace les versions d'essai qui l'ont préparée
            rows = [r for r in json.loads(self._get("releases?per_page=30", 10_000_000)) if not r.get("draft") and version_tuple(r.get("tag_name"))]
            if not rows:
                raise ConfError(T("Aucune version trouvée sur GitHub."))
            rel = max(rows, key=lambda r: version_tuple(r["tag_name"]))
        else:                              # GitHub en écarte les versions d'essai
            rel = json.loads(self._get("releases/latest", 2_000_000))
        tag = str(rel.get("tag_name") or "")
        if not version_tuple(tag) or channel == "stable" and is_beta(tag):
            raise ConfError(T("L'étiquette de la dernière Release (« {0} ») n'est pas un numéro de version.", tag))
        info = {"version": tag.lstrip("vV"), "tag": tag, "date": rel.get("published_at"),
                "notes": str(rel.get("body") or "")[:20000], "checked": time.time()}
        write_private(self.path("latest.json"), json.dumps(info))
        return info

    def check_daily(self) -> None:
        """Recherche en arrière-plan, une fois par jour au plus."""
        last = (read_json(self.path("latest.json")) or {}).get("checked", 0)
        if time.time() - max(last, self.tried) < DAY:
            return
        self.tried = time.time()

        def work():
            try:
                self.check()
            except (ConfError, ValueError, OSError):
                pass                       # on réessaiera demain ; le bouton affiche l'erreur
        threading.Thread(target=work, daemon=True).start()

    def available(self) -> str:
        latest = read_json(self.path("latest.json")) or {}
        v = latest.get("version", "")
        return v if version_tuple(v) > version_tuple(VERSION) else ""

    def status(self) -> dict:
        previous = code_version(self.path("previous"))
        if version_tuple(previous) >= version_tuple(VERSION) or is_beta(VERSION) and not is_beta(previous):
            previous = ""                  # après un retour en arrière, il n'y a plus rien à défaire ; vers une stable, c'est « kept », avec ses données
        return {"version": VERSION, "beta": is_beta(VERSION), "channel": self.channel, "stable": self.kept(), "repo": self.s["repo"], "latest": read_json(self.path("latest.json")),
                "available": self.available(),
                "previous": previous, "last": read_json(self.path("last.json")),
                "busy": self.busy()}

    def busy(self) -> bool:
        """Vrai entre le lancement du remplacement et son résultat."""
        if not self.started or time.time() - self.started > 90:
            return False
        return (read_json(self.path("last.json")) or {}).get("time", 0) < self.started

    # -- préparation --------------------------------------------------------------

    def _unpack(self, data: bytes, version: str) -> str:
        ready = self.path("ready")
        shutil.rmtree(ready, ignore_errors=True)
        os.makedirs(ready, mode=0o700)
        try:
            with tarfile.open(fileobj=io.BytesIO(data), mode="r:gz") as tar:
                total = 0
                for m in tar:
                    # GitHub range tout sous un dossier « proprietaire-depot-commit ».
                    parts = m.name.split("/")[1:]
                    if not parts or parts[0] != NAME:
                        continue
                    if any(p in ("", ".", "..") for p in parts) or not (m.isfile() or m.isdir()):
                        raise ConfError(T("Archive refusée : élément inattendu ({0}).", m.name))
                    target = os.path.join(ready, *parts)
                    if m.isdir():
                        os.makedirs(target, exist_ok=True)
                        continue
                    total += m.size
                    if total > 2 * MAX_ARCHIVE:
                        raise ConfError(T("Archive refusée : contenu anormalement gros."))
                    os.makedirs(os.path.dirname(target), exist_ok=True)
                    with open(target, "wb") as f:
                        shutil.copyfileobj(tar.extractfile(m), f)
        except (tarfile.TarError, EOFError, OSError) as e:
            raise ConfError(T("Archive illisible ({0}).", e)) from None
        if version_tuple(code_version(ready)) != version_tuple(version) or \
                not os.path.isfile(os.path.join(ready, NAME, UNIT)):
            raise ConfError(T("Le code téléchargé n'est pas celui de la version {0}, rien n'a été installé.", version))
        return ready

    def _dry_run(self, folder: str) -> None:
        """Charge la nouvelle version à part : une dépendance manquante se voit avant l'installation."""
        code, out = run([sys.executable, "-B", "-c", f"import sys; sys.path.insert(0, {folder!r}); "
                         f"import {NAME}.web, {NAME}.__main__, waitress"])
        if code:
            raise ConfError(T("La nouvelle version ne se charge pas sur ce serveur, rien n'a été installé : ") +
                            (out.splitlines() or [T("erreur inconnue")])[-1])

    def install(self) -> str:
        with self.lock:
            if self.busy():
                raise ConfError(T("Une mise à jour est déjà en cours."))
            info = self.check()
            if version_tuple(info["version"]) <= version_tuple(VERSION):
                raise ConfError(T("HomeNetwork est déjà à jour."))
            commit = json.loads(self._get(f"commits/{info['tag']}", 5_000_000))["sha"]
            if not re.fullmatch(r"[0-9a-f]{40,64}", commit):
                raise ConfError(T("Réponse inattendue de GitHub, rien n'a été installé."))
            folder = self._unpack(self._get(f"tarball/{commit}", MAX_ARCHIVE), info["version"])
            self._dry_run(folder)
            self._launch("ready", info["version"])
            return info["version"]

    def rollback(self) -> str:
        with self.lock:
            if self.busy():
                raise ConfError(T("Une mise à jour est déjà en cours."))
            version = code_version(self.path("previous"))
            if not version:
                raise ConfError(T("Il n'y a pas de version précédente gardée."))
            if is_beta(VERSION) and not is_beta(version):
                raise ConfError(T("Cette version stable se remet avec ses données : « Revenir à la version stable »."))
            self._dry_run(self.path("previous"))
            self._launch("previous", version)
            return version

    def back_to_stable(self) -> str:
        """Remet la stable quittée pour les versions d'essai, avec ses données d'alors, et repasse sur son canal."""
        with self.lock:
            if self.busy():
                raise ConfError(T("Une mise à jour est déjà en cours."))
            found = self.kept()
            if not found:
                raise ConfError(T("Il n'y a pas de version stable gardée."))
            self._dry_run(self.path("stable"))
            self._launch("stable", found["version"], back=True)
            return found["version"]

    def _launch(self, source: str, version: str, back: bool = False) -> None:
        # Le remplaçant tourne depuis sa propre copie : il ne scie pas la branche où il est assis.
        runner = self.path("runner")
        shutil.rmtree(runner, ignore_errors=True)
        shutil.copytree(os.path.dirname(os.path.abspath(__file__)), os.path.join(runner, NAME),
                        ignore=lambda folder, names: [n for n in names if n == "__pycache__" or os.path.basename(folder) == "static" and n != "lang"])          # les textes, sans la page
        job = {k: self.s[k] for k in ("app_dir", "unit_file", "app_service", "systemctl", "journalctl", "listen", "port",
                                      "state_dir")}
        job.update(source=self.path(source), version=version, old=VERSION, lang=current(), back=back, keep=is_beta(version) and not is_beta(VERSION))
        write_private(self.path("job.json"), json.dumps(job))
        self.started = time.time()
        code, out = detached(self.s, f"{self.s['app_service']}-update", runner, sys.executable, "-B", "-m", f"{NAME}.update", self.path("job.json"))
        if code:
            self.started = 0.0
            raise ConfError(T("Le programme de mise à jour n'a pas démarré : {0}", out))


# --------------------------------------------------------------------------
# Processus séparé
# --------------------------------------------------------------------------

def _answers(job: dict, version: str, since: float, timeout: float) -> bool:
    """Attend que la version voulue ait démarré et réponde en HTTP."""
    host = "127.0.0.1" if job["listen"] in ("0.0.0.0", "", "::") else job["listen"]
    url = f"http://{'[' + host + ']' if ':' in host else host}:{job['port']}/"
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    end = time.time() + timeout
    while time.time() < end:
        mark = read_json(os.path.join(job["state_dir"], "running.json")) or {}
        if mark.get("version") == version and mark.get("time", 0) >= since:
            try:
                with opener.open(url, timeout=3) as res:
                    page = res.status == 200
                # La page est un simple fichier : c'est /api/health qui dit si le reste marche.
                try:
                    with opener.open(url + "api/health", timeout=8) as res:
                        good = res.status == 200
                except urllib.error.HTTPError as e:
                    good = e.code < 500            # avant la 1.10, cette adresse demandait un compte
                if page and good:
                    return True
            except OSError:
                pass
        time.sleep(0.4)
    return False


def copy_data(state: str, folder: str) -> None:
    """Copie les données de HomeNetwork, sauf celles de STAY."""
    shutil.rmtree(folder, ignore_errors=True)
    os.makedirs(folder, mode=0o700)
    for name in os.listdir(state):
        if name in STAY or name.endswith(".tmp") or name.startswith(".homenetwork-"):
            continue
        full, target = os.path.join(state, name), os.path.join(folder, name)
        if os.path.isdir(full) and not os.path.islink(full):
            shutil.copytree(full, target, symlinks=True)
        else:
            shutil.copy2(full, target, follow_symlinks=False)


def put_data(folder: str, state: str, move: bool = False) -> None:
    """Remet des données gardées par copy_data, et retire celles que la version stable ne connaît pas.

    Tout est recopié à côté avant d'effacer quoi que ce soit : un disque plein laisse les données en place. « move » : la copie
    ne resservira pas, on la déplace, ce qui ne demande pas de place.
    """
    fresh = folder
    if not move:
        fresh = os.path.join(state, "donnees.tmp")
        shutil.rmtree(fresh, ignore_errors=True)
        try:
            shutil.copytree(folder, fresh, symlinks=True)
        except OSError:
            shutil.rmtree(fresh, ignore_errors=True)
            raise
    for name in os.listdir(state):
        full = os.path.join(state, name)
        if name not in STAY and full != fresh:
            shutil.rmtree(full) if os.path.isdir(full) and not os.path.islink(full) else os.unlink(full)
    for name in os.listdir(fresh):
        os.rename(os.path.join(fresh, name), os.path.join(state, name))
    os.rmdir(fresh)


def apply_job(path: str, timeout: float = 25) -> bool:
    job = read_json(path)
    set_default(job.get("lang", ""))
    update_dir = os.path.dirname(path)
    code, unit = os.path.join(job["app_dir"], NAME), job["unit_file"]
    old, service = os.path.join(update_dir, "replaced"), interface(job)
    aside = code + ".old"
    stable, state, saved = os.path.join(update_dir, "stable"), job["state_dir"], ""      # saved : données à remettre si la nouvelle version échoue

    def put(folder: str) -> None:
        fresh = code + ".new"
        shutil.rmtree(fresh, ignore_errors=True)
        shutil.copytree(os.path.join(folder, NAME), fresh, ignore=shutil.ignore_patterns("__pycache__"))
        shutil.rmtree(aside, ignore_errors=True)
        os.rename(code, aside)             # gardé à côté : le remettre ne demande pas de place sur le disque
        os.rename(fresh, code)
        kept = os.path.join(folder, f"{NAME}.service")      # version qu'on remet : son unité a été gardée à côté
        shutil.copyfile(kept if os.path.isfile(kept) else os.path.join(code, UNIT), unit)

    def put_back() -> None:
        """Remet le code d'avant, s'il a été remplacé."""
        shutil.rmtree(code + ".new", ignore_errors=True)
        if os.path.isdir(aside):
            shutil.rmtree(code, ignore_errors=True)
            os.rename(aside, code)
            shutil.copyfile(os.path.join(old, f"{NAME}.service"), unit)

    def restart() -> None:
        reload(job)
        service.forgive()
        service.restart()

    time.sleep(0.8)                        # laisse partir la réponse HTTP vers le navigateur
    error, start = "", time.time()
    shutil.rmtree(old, ignore_errors=True)
    shutil.rmtree(aside, ignore_errors=True)
    try:
        os.makedirs(old)
        shutil.copytree(code, os.path.join(old, NAME), ignore=shutil.ignore_patterns("__pycache__"))
        shutil.copyfile(unit, os.path.join(old, f"{NAME}.service"))
        if job["back"] or is_beta(job["version"]):
            service.stop()                 # personne n'écrit pendant la copie
            copy_data(state, os.path.join(old, "data"))
            saved = os.path.join(old, "data")
        if job["keep"]:
            fresh = stable + ".new"        # complet, ou absent
            shutil.rmtree(fresh, ignore_errors=True)
            shutil.copytree(old, fresh, symlinks=True)
            os.chmod(fresh, 0o700)
            write_private(os.path.join(fresh, "info.json"), json.dumps({"version": job["old"], "time": start}))
            shutil.rmtree(stable, ignore_errors=True)
            os.rename(fresh, stable)
        if job["back"]:
            put_data(os.path.join(job["source"], "data"), state)
        put(job["source"])
        restart()
        if not _answers(job, job["version"], start, timeout):
            error = T("La nouvelle version n'a pas démarré.")
    except OSError as e:
        error = T("Remplacement impossible : {0}.", reason(e))
    log = ""
    if error:
        log = service.journal(30, dates=False)
        shutil.rmtree(stable + ".new", ignore_errors=True)      # une copie inachevée prend peut-être la place qui manque
        again = time.time()
        try:
            if saved and os.path.isdir(aside):      # la nouvelle version a tourné : elle a pu les changer
                service.stop()
                put_data(saved, state, move=True)
            elif saved and job["back"]:             # arrêté entre les données et le code
                put_data(saved, state, move=True)
            put_back()
        except OSError as e:
            log += f"\n{e}"
        restart()                          # quoi qu'il arrive, l'interface ne reste pas arrêtée
        error += " " + (T("La version {0} a été remise.", job['old']) if _answers(job, job["old"], again, timeout) else T("La version {0} a été remise, mais elle ne répond pas non plus.", job['old']))
    else:
        previous = os.path.join(update_dir, "previous")
        shutil.rmtree(aside, ignore_errors=True)
        shutil.rmtree(previous, ignore_errors=True)
        os.rename(old, previous)
        if not is_beta(job["version"]):    # de retour sur une stable : rien à garder
            shutil.rmtree(stable, ignore_errors=True)
        if job["back"]:
            write_private(os.path.join(update_dir, "channel.json"), json.dumps({"channel": "stable"}))
            if os.path.exists(seen := os.path.join(update_dir, "latest.json")):
                os.unlink(seen)
    for name in ("ready", "replaced"):
        shutil.rmtree(os.path.join(update_dir, name), ignore_errors=True)
    write_private(os.path.join(update_dir, "last.json"), json.dumps(
        {"time": time.time(), "ok": not error, "from": job["old"], "to": job["version"], "error": error, "log": log}))
    return not error


if __name__ == "__main__":
    sys.exit(0 if apply_job(sys.argv[1]) else 1)
