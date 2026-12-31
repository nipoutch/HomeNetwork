"""Connexions SSH : des identifiants, les machines qui s'en servent, et un terminal dans le navigateur.

Le client « ssh » du système fait tout le travail, dans un pseudo-terminal. Le navigateur envoie les
touches par POST et attend l'affichage par des GET qui durent jusqu'à ce qu'il y ait du nouveau : cela
passe par n'importe quel reverse proxy, sans réglage de WebSocket.

Un identifiant (compte, avec un mot de passe, une clé, ou les deux) sert à autant de machines qu'on veut : le
changer une fois suffit. Dans /var/lib/homenetwork, lisible par root seulement :

  - logins.json : les identifiants, qui font foi ;
  - keys.json, et ssh-cles/ : les clés publiques, et les clés privées ;
  - ssh.json : les machines. Chacune garde aussi une copie de son compte, au format de la 1.10 : on peut
    revenir à cette version sans rien perdre, et ses connexions sont reprises telles quelles.

Un mot de passe ou une clé privée ne sont jamais renvoyés au navigateur. Ils ne sont pas chiffrés : HomeNetwork
doit pouvoir s'en servir seul. Sans clé ni mot de passe enregistré, ssh le demande dans le terminal.

« Installer » une clé sur une machine déjà enregistrée : HomeNetwork s'y connecte comme d'habitude, y lance
preparer-ssh.sh en root, vérifie que la clé ouvre bien la porte, et seulement alors change son identifiant.
"""
from __future__ import annotations

import base64
import contextvars
import fcntl
import hashlib
import json
import os
import pty
import re
import secrets
import select
import shutil
import struct
import subprocess
import tempfile
import termios
import threading
import time

from .conf import ConfError, check_int, check_ip, check_name
from .update import read_json, write_private
from .lang import T, log, several

AHEAD = 512 * 1024             # affichage gardé pour un navigateur en retard ; au-delà, ssh attend
ASLEEP = 900                   # terminal fermé si plus aucun navigateur ne l'écoute
MOST = 8                       # terminaux ouverts à la fois
CHANGED = b"REMOTE HOST IDENTIFICATION HAS CHANGED"
SCRIPT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "preparer-ssh.sh")
LONGEST = 600                  # installation d'une clé : la machine peut avoir à télécharger sudo
MARK = "DEBUT-HOMENETWORK"
# Lancé sur la machine : passe root, puis exécute ce qui suit la marque sur l'entrée standard. Ce qui la précède est le mot
# de passe pour sudo ; s'il n'a pas été lu, il est sauté, jamais exécuté.
BECOME_ROOT = """sh -c 'L="while IFS= read -r l; do [ \\"\\$l\\" = """ + MARK + """ ] && exec sh -s; done; exit 98"; \
[ "$(id -u)" != 0 ] || exec sh -c "$L"; command -v sudo > /dev/null || exit 97; \
! sudo -n true 2> /dev/null || exec sudo -n sh -c "$L"; exec sudo -S -p "" sh -c "$L"'"""


class Session:
    """Un ssh en cours, et ce qu'il a affiché que le navigateur n'a pas encore reçu."""

    def __init__(self, command: list[str], env: dict, who: str, title: str, cols: int, rows: int):
        self.id, self.who, self.title = secrets.token_urlsafe(24), who, title
        self.data, self.start = b"", 0             # « start » : position du premier octet gardé
        self.ended, self.changed = False, False
        self.news, self.seen = threading.Condition(), time.monotonic()
        self.fd, child = pty.openpty()
        try:
            self.resize(cols, rows)
            # setsid --ctty : le pseudo-terminal devient celui de ssh, qui y pose ses questions.
            self.process = subprocess.Popen(["setsid", "--ctty", "--wait", *command], stdin=child, stdout=child, stderr=child, env=env, close_fds=True)
        except OSError:
            os.close(self.fd)
            raise
        finally:
            os.close(child)
        # Seul ce fil ferme le terminal : fermé pendant qu'il l'attend, son numéro pourrait resservir à une autre connexion, qu'il se mettrait à lire.
        self.bell, self.ring = os.pipe()
        self.listener = threading.Thread(target=self._listen, daemon=True, name="ssh")
        self.listener.start()

    def resize(self, cols: int, rows: int) -> None:
        with self.news:
            if not self.ended:
                fcntl.ioctl(self.fd, termios.TIOCSWINSZ, struct.pack("HHHH", rows, cols, 0, 0))

    def _listen(self) -> None:
        try:
            while not self.ended and time.monotonic() - self.seen < ASLEEP:
                if len(self.data) > AHEAD:
                    time.sleep(0.05)
                    continue
                if self.fd not in select.select([self.fd, self.bell], [], [], 5)[0]:
                    continue
                try:
                    chunk = os.read(self.fd, 65536)
                except OSError:                    # plus personne de l'autre côté
                    break
                if not chunk:
                    break
                with self.news:
                    self.data += chunk
                    self.changed = self.changed or CHANGED in self.data[-4000:]
                    self.news.notify_all()
        finally:
            with self.news:
                self.ended = True
                self.news.notify_all()
                for fd in (self.fd, self.bell, self.ring):      # ssh perd son terminal et s'arrête
                    os.close(fd)
            try:
                self.process.wait(3)
            except subprocess.TimeoutExpired:
                self.process.kill()
                self.process.wait()

    def read(self, at: int, wait: float) -> tuple[bytes, int]:
        """(affichage depuis la position « at », position suivante). Attend un peu s'il n'y a rien."""
        self.seen = time.monotonic()
        with self.news:
            if at > self.start:                    # reçu par le navigateur : on n'a plus besoin de le garder
                self.data, self.start = self.data[at - self.start:], at
            if not self.data and not self.ended:
                self.news.wait(wait)
            self.seen = time.monotonic()
            return self.data, self.start + len(self.data)

    def write(self, text: str) -> None:
        data, end = text.encode(), time.monotonic() + 5
        while data and time.monotonic() < end:
            with self.news:
                if self.ended:
                    return
                if ready := select.select([], [self.fd], [], 0)[1]:
                    try:
                        data = data[os.write(self.fd, data[:1024]):]
                    except OSError:
                        return
            if not ready:
                time.sleep(0.02)

    def close(self) -> None:
        with self.news:
            if self.ended:
                return
            self.ended = True
            self.news.notify_all()
            os.write(self.ring, b"x")
        self.listener.join(5)


# Ce que preparer-ssh.sh dit : dire "…", arret "…" ou demander "…".
SAID = re.compile(r'''\b(dire|arret|demander) "((?:[^"\\$]|\\.|\$(?!\()|\$\(adresse\))*)"''')


def translated(script: str) -> str:
    """Le script dans la langue de l'interface. Ses variables ($COMPTE…) restent telles quelles."""
    script = script.replace("printf 'Erreur : %s\\n'", "printf '" + T("Erreur : {0}", "%s") + "\\n'")
    return SAID.sub(lambda m: f'{m[1]} "{T(m[2])}"', script)


class Shells:
    def __init__(self, folder: str):
        self.path, self.known = os.path.join(folder, "ssh.json"), os.path.join(folder, "ssh-machines")
        self.answer = os.path.join(folder, "ssh-reponse")
        self.asked, self.lock = False, threading.Lock()
        self.logins_path = os.path.join(folder, "logins.json")
        self.logins: dict[str, dict] = read_json(self.logins_path) or {}       # n° → {name, user, password}
        self.keys_path, self.folder = os.path.join(folder, "keys.json"), os.path.join(folder, "ssh-cles")
        self.keys: dict[str, dict] = read_json(self.keys_path) or {}           # n° → {name, public}
        self.saved: dict[str, dict] = read_json(self.path) or {}       # nom ou adresse → {user, port, password, login}
        self.jobs: dict[str, dict] = {}                                # installations de clé, en cours ou finies depuis peu
        self.open_ones: dict[str, Session] = {}
        self._adopt()

    def _adopt(self) -> None:
        """Connexions écrites par la 1.10, une par machine : mêmes compte et mot de passe, même identifiant."""
        for host, x in sorted(self.saved.items()):
            if x.get("login") in self.logins:
                continue
            same = [i for i, k in self.logins.items() if (k["user"], k["password"]) == (x["user"], x.get("password", ""))]
            x["login"] = same[0] if same else self._new(self._free(x["user"], host), x["user"], x.get("password", ""))

    def _free(self, user: str, host: str = "") -> str:
        """Un nom d'identifiant pas encore pris : « root », sinon « root (nas) », sinon « root 2 »."""
        taken = {k["name"].lower() for k in self.logins.values()}
        names = [user, *([f"{user} ({host.split('.')[0] if not re.match(r'[0-9.]+$', host) else host})"] if host else []), *(f"{user} {n}" for n in range(2, 1000))]
        return next(n for n in names if n.lower() not in taken)

    def _new(self, name: str, user: str, password: str, key: str = "") -> str:
        ident = str(max((int(i) for i in self.logins), default=0) + 1)
        self.logins[ident] = {"name": name, "user": user, "password": password, "key": key}
        return ident

    def _key(self, login: dict) -> str:
        """N° de la clé d'un identifiant, ou rien."""
        return login.get("key") if login.get("key") in self.keys else ""

    def _save(self) -> None:
        for x in self.saved.values():
            x.update(user=self.logins[x["login"]]["user"], password=self.logins[x["login"]]["password"])
        write_private(self.logins_path, json.dumps(self.logins, ensure_ascii=False))
        write_private(self.path, json.dumps(self.saved, ensure_ascii=False))

    # -- identifiants -----------------------------------------------------------------

    def login_list(self) -> list[dict]:
        """Identifiants, sans les mots de passe, avec le nombre de machines qui s'en servent."""
        used = [x["login"] for x in self.saved.values()]
        return sorted(({"id": i, "name": k["name"], "user": k["user"], "saved": bool(k["password"]), "key": self._key(k), "key_name": self.keys.get(self._key(k), {}).get("name", ""),
                        "count": used.count(i)} for i, k in self.logins.items()), key=lambda k: k["name"].lower())

    def _check_login(self, data: dict) -> tuple[str, str | None]:
        user = str(data.get("user") or "").strip()
        if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9._-]{0,63}\$?", user):
            raise ConfError(T("Le compte n'est pas valide. Exemple : root"))
        password = data.get("password")
        if password is not None and (len(str(password)) > 1000 or re.search(r"[\x00\r\n]", str(password))):
            raise ConfError(T("Ce mot de passe contient un caractère que SSH n'accepte pas."))
        return user, None if password is None else str(password)

    def save_login(self, ident: str, data: dict) -> str:
        """Change un identifiant, ou en ajoute un (ident vide). « password » ou « key » absent : l'ancien reste ; vide : il est effacé."""
        user, password = self._check_login(data)
        key = None if data.get("key") is None else str(data["key"])
        name = re.sub(r"\s+", " ", str(data.get("name") or "")).strip()[:60]
        with self.lock:
            if ident and ident not in self.logins:
                raise ConfError(T("Cet identifiant n'existe plus. Rechargez la page."))
            if name and any(k["name"].lower() == name.lower() for i, k in self.logins.items() if i != ident):
                raise ConfError(T("Un autre identifiant s'appelle déjà « {0} ».", name))
            if key and key not in self.keys:
                raise ConfError(T("Cette clé n'existe plus. Rechargez la page."))
            if not ident:
                ident = self._new(name or self._free(user), user, password or "", key or "")
            else:
                k = self.logins[ident]
                k.update(name=name or k["name"], user=user, password=k["password"] if password is None else password, key=self._key(k) if key is None else key)
            self._save()
            return ident

    def delete_login(self, ident: str) -> None:
        with self.lock:
            if ident not in self.logins:
                raise ConfError(T("Cet identifiant n'existe plus. Rechargez la page."))
            if hosts := [h for h, x in self.saved.items() if x["login"] == ident]:
                raise ConfError(several(len(hosts), T("Cet identifiant sert encore à {0} machine : {1}. Donnez-lui-en un autre d'abord."), T("Cet identifiant sert encore à {0} machines : {1}. Donnez-leur-en un autre d'abord."), ", ".join(sorted(hosts)[:5])))
            del self.logins[ident]
            self._save()

    # -- clés -------------------------------------------------------------------------

    def key_list(self) -> list[dict]:
        """Clés, sans leur partie privée, avec les identifiants qui s'en servent."""
        out = []
        for i, k in self.keys.items():
            kind, body = k["public"].split()[:2]
            seal = base64.b64encode(hashlib.sha256(base64.b64decode(body)).digest()).decode().rstrip("=")
            out.append({"id": i, "name": k["name"], "public": k["public"], "type": kind.removeprefix("ssh-"), "seal": "SHA256:" + seal,
                        "logins": sorted(x["name"] for x in self.logins.values() if self._key(x) == i)})
        return sorted(out, key=lambda k: k["name"].lower())

    def _askpass(self, secret: str) -> dict:
        """Environnement qui répond à la question de ssh ou de ssh-keygen : le secret n'est ni dans la commande, ni sur le disque."""
        if not self.asked:                         # une seule fois : un autre ssh peut être en train de le lire
            fd = os.open(self.answer + ".tmp", os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o700)
            with os.fdopen(fd, "w") as f:
                f.write('#!/bin/sh\nprintf "%s\\n" "$HOMENETWORK_SSH"\n')
            os.replace(self.answer + ".tmp", self.answer)
            self.asked = True
        return {"SSH_ASKPASS": self.answer, "SSH_ASKPASS_REQUIRE": "force", "HOMENETWORK_SSH": secret}

    def save_key(self, ident: str, data: dict) -> str:
        """Renomme une clé, ou en ajoute une (ident vide) : importée si « private » est rempli, sinon créée."""
        name = re.sub(r"\s+", " ", str(data.get("name") or "")).strip()[:60]
        with self.lock:
            if ident and ident not in self.keys:
                raise ConfError(T("Cette clé n'existe plus. Rechargez la page."))
            if name and any(k["name"].lower() == name.lower() for i, k in self.keys.items() if i != ident):
                raise ConfError(T("Une autre clé s'appelle déjà « {0} ».", name))
            if ident:
                self.keys[ident]["name"] = name or self.keys[ident]["name"]
            else:
                os.makedirs(self.folder, mode=0o700, exist_ok=True)
                with tempfile.TemporaryDirectory(dir=self.folder) as work:
                    private, public = self._make(os.path.join(work, "cle"), str(data.get("private") or "").strip(), str(data.get("phrase") or ""))
                if found := [k["name"] for k in self.keys.values() if k["public"] == public]:
                    raise ConfError(T("Cette clé est déjà enregistrée, sous le nom « {0} ».", found[0]))
                ident = str(max((int(i) for i in self.keys), default=0) + 1)
                taken = {k["name"].lower() for k in self.keys.values()}
                name = name or next(n for n in ("HomeNetwork", *(f"HomeNetwork {i}" for i in range(2, 1000))) if n.lower() not in taken)
                write_private(os.path.join(self.folder, ident), private)
                self.keys[ident] = {"name": name, "public": public}
            write_private(self.keys_path, json.dumps(self.keys, ensure_ascii=False))
            return ident

    def _make(self, path: str, private: str, phrase: str) -> tuple[str, str]:
        """(clé privée sans phrase secrète, clé publique)."""
        if not shutil.which("ssh-keygen"):
            raise ConfError(T("Le client SSH n'est pas installé sur ce serveur : apt install openssh-client"))

        def keygen(*args: str, secret: str = "") -> subprocess.CompletedProcess:
            env = {"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "LANG": "C.UTF-8", "HOME": "/root", **self._askpass(secret)}
            return subprocess.run(["ssh-keygen", *args, "-f", path], env=env, stdin=subprocess.DEVNULL, capture_output=True, text=True, start_new_session=True)
        if not private:
            if (p := keygen("-q", "-t", "ed25519", "-N", "", "-C", "homenetwork")).returncode:
                raise ConfError(T("La clé n'a pas pu être créée : ") + p.stderr.strip())
        else:
            if private.startswith("PuTTY-User-Key-File"):
                raise ConfError(T("Cette clé est au format de PuTTY. Ouvrez-la dans PuTTYgen, puis « Conversions », « Export OpenSSH key », et collez le résultat ici."))
            if re.match(r"(ssh|ecdsa|sk)-", private):
                raise ConfError(T("C'est la clé publique. Il faut la clé privée, qui commence par « -----BEGIN »."))
            if len(private) > 20000 or not re.match(r"-----BEGIN [A-Z ]*PRIVATE KEY-----", private):
                raise ConfError(T("Ce n'est pas une clé privée SSH. Elle commence par « -----BEGIN OPENSSH PRIVATE KEY----- »."))
            write_private(path, private.replace("\r", "") + "\n")
            if keygen("-y", "-P", "").returncode:              # illisible sans phrase secrète : on l'enlève, HomeNetwork doit s'en servir seul
                if not phrase:
                    raise ConfError(T("Cette clé est protégée par une phrase secrète, ou incomplète. Indiquez la phrase secrète, et vérifiez que la clé est copiée en entier."))
                if keygen("-p", "-N", "", secret=phrase).returncode:
                    raise ConfError(T("Phrase secrète incorrecte, ou clé incomplète."))
        public = keygen("-y").stdout.split()
        if len(public) < 2 or not re.fullmatch(r"(ssh|ecdsa)-[a-z0-9-]+", public[0]) or not re.fullmatch(r"[A-Za-z0-9+/=]+", public[1]):
            raise ConfError(T("Ce type de clé ne peut pas servir ici : il a besoin d'un appareil branché, ou n'est pas connu de ssh."))
        with open(path, encoding="utf-8") as f:
            return f.read(), f"{public[0]} {public[1]} homenetwork"

    def delete_key(self, ident: str) -> None:
        with self.lock:
            if ident not in self.keys:
                raise ConfError(T("Cette clé n'existe plus. Rechargez la page."))
            if names := [k["name"] for k in self.logins.values() if self._key(k) == ident]:
                raise ConfError(several(len(names), T("Cette clé sert encore à {0} identifiant : {1}. Retirez-la-lui d'abord."), T("Cette clé sert encore à {0} identifiants : {1}. Retirez-la-leur d'abord."), ", ".join(sorted(names)[:5])))
            del self.keys[ident]
            write_private(self.keys_path, json.dumps(self.keys, ensure_ascii=False))
            try:
                os.unlink(os.path.join(self.folder, ident))
            except FileNotFoundError:
                pass

    def script(self, key: str, user: str, sources: list[str]) -> str:
        """preparer-ssh.sh rempli : ce compte, cette clé, acceptée depuis ces adresses seulement (toutes si la liste est vide)."""
        if key not in self.keys:
            raise ConfError(T("Choisissez une clé."))
        user = self._check_login({"user": user})[0]
        line = (f'from="{",".join(check_ip(a) for a in sources)}" ' if sources else "") + self.keys[key]["public"]
        with open(SCRIPT, encoding="utf-8") as f:
            text = translated(f.read())
        for name, value in (("COMPTE", user), ("CLES", line)):
            text, count = re.subn(rf"^(\[ -n .*\|\| {name}=)''$", lambda m, v=value: f"{m[1]}'{v}'", text, flags=re.M)
            if count != 1:
                raise ConfError(T("Le script fourni avec HomeNetwork est abîmé."))
        return text

    def install(self, host: str, ip: str, key: str, user: str, sources: list[str], who: str) -> str:
        """Installe une clé sur une machine enregistrée, en arrière-plan. Renvoie le n° du travail."""
        text = self.script(key, user, sources)
        user = user.strip()
        with self.lock:
            if host not in self.saved:
                raise ConfError(T("Aucune connexion SSH n'est enregistrée pour cette machine."))
            x = {**self.saved[host], **self.logins[self.saved[host]["login"]]}
            if not x["password"] and not self._key(x):
                raise ConfError(T("L'identifiant « {0} » n'a ni mot de passe ni clé enregistrés : HomeNetwork ne peut pas entrer seul. Lancez le script sur la machine.", x['name']))
            if not ip:
                raise ConfError(T("{0} ne mène à aucune adresse. Vérifiez son enregistrement DNS.", host))
            now = time.monotonic()
            self.jobs = {i: j for i, j in self.jobs.items() if not j["done"] or now - j["time"] < 600}
            if any(j["host"] == host and not j["done"] for j in self.jobs.values()):
                raise ConfError(T("Une installation est déjà en cours sur cette machine."))
            job = {"host": host, "who": who, "time": now, "done": False, "ok": False, "text": "", "lines": []}
            ident = secrets.token_urlsafe(12)
            self.jobs[ident] = job

        def work():
            try:
                job["lines"] = self._install(host, ip, x, text, key, user)
                # Une ligne qui commence par « ! » demande qu'on la lise.
                job.update(ok=True, text=T("Clé installée"), notice=any(t.startswith("! ") for t in job["lines"]), lines=[t.removeprefix("! ") for t in job["lines"]])
                log("Clé SSH « {0} » installée par {1} : {2}@{3} ({4})", self.keys[key]['name'], who, user, host, ip)
            except ConfError as e:
                job["text"] = str(e)
            except Exception as e:  # noqa: BLE001
                job["text"] = T("Erreur inattendue : {0}", e)
            job.update(done=True, time=time.monotonic())
        # La suite se fait dans un autre fil, mais dans la langue de qui l'a demandée.
        threading.Thread(target=contextvars.copy_context().run, args=(work,), daemon=True).start()
        return ident

    def _install(self, host: str, ip: str, x: dict, text: str, key: str, user: str) -> list[str]:
        code, out, err = self._run(host, ip, x, BECOME_ROOT, f"{x['password']}\n{MARK}\n{text}", LONGEST)
        if code:
            told = [m[1] for m in re.finditer(rf"^{re.escape(T('Erreur : {0}', ''))}(.+)", err, re.M)]
            if told:
                raise ConfError(told[-1])
            if code == 97:
                raise ConfError(T("{0} n'est pas root, et sudo n'est pas installé sur cette machine. Lancez-y le script en root.", x['user']))
            if code == 255:
                raise ConfError(self._why(err, x["user"]))
            raise ConfError(T("{0} ne peut pas passer root sur cette machine. Lancez-y le script en root.", x['user']) if "sudo" in err or code == 98 else (err.strip().splitlines() or [T("le script a échoué.")])[-1])
        lines = [t.strip() for t in out.splitlines() if t.strip()][:-1]          # la dernière dit que c'est prêt : on le dit déjà
        # La clé doit ouvrir la porte à elle seule, et donner root, avant qu'on remplace l'identifiant qui marche.
        code, out, err = self._run(host, ip, {"user": user, "port": x["port"], "key": key, "password": ""}, "id -u" if user == "root" else "sudo -n id -u", "", 30)
        if code or out.split()[-1:] != ["0"]:
            raise ConfError(T("La clé est installée, mais la machine la refuse : {0} L'ancien identifiant est gardé.", self._why(err, user)))
        with self.lock:
            if host in self.saved and key in self.keys:
                same = [i for i, k in self.logins.items() if k["user"] == user and self._key(k) == key]
                self.saved[host]["login"] = same[0] if same else self._new(self._free(T("{0} (clé)", user)), user, "", key)
                self._save()
        return lines

    @staticmethod
    def _why(err: str, user: str) -> str:
        """Ce que ssh reproche, en clair."""
        for sign, text in ((CHANGED.decode(), T("l'identité de cette machine a changé. Ouvrez son terminal pour l'accepter, puis recommencez.")),
                           ("Permission denied", T("accès refusé au compte {0}.", user)), ("Connection refused", T("cette machine n'a pas de serveur SSH sur ce port.")),
                           ("timed out", T("la machine ne répond pas.")), ("No route to host", T("la machine ne répond pas.")), ("trop long", T("la machine n'a pas fini à temps."))):
            if sign in err:
                return text
        return (err.strip().splitlines() or [T("la connexion a échoué.")])[-1]

    def _run(self, host: str, ip: str, x: dict, command: str, data: str, limit: int) -> tuple[int, str, str]:
        """Lance une commande sur une machine, sans terminal ni question."""
        ssh, env = self._ssh(host, x)
        if not x.get("password"):
            ssh += ["-o", "BatchMode=yes"]
        p = subprocess.Popen([*ssh, "-T", "--", ip, command], env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, start_new_session=True)
        try:
            out, err = p.communicate(data.encode(), limit)
        except subprocess.TimeoutExpired:
            p.kill()
            p.communicate()
            return 255, "", "trop long"
        return p.returncode, out.decode("utf-8", "replace"), err.decode("utf-8", "replace")

    # -- machines ---------------------------------------------------------------------

    def list(self) -> list[dict]:
        """Machines enregistrées, sans les mots de passe."""
        out = []
        for h, x in sorted(self.saved.items()):
            k = self.logins[x["login"]]
            out.append({"host": h, "user": k["user"], "port": x["port"], "saved": bool(k["password"]), "key": bool(self._key(k)), "login": x["login"], "name": k["name"]})
        return out

    @staticmethod
    def clean_host(host) -> str:
        host = str(host or "").strip().lower()
        return check_ip(host) if re.fullmatch(r"[\d.]+|.*:.*", host) else check_name(host, T("Le nom de la machine"))

    def save(self, hosts: list[str], login: str, port=22, old: str = "") -> None:
        """Donne un identifiant à une ou plusieurs machines. « old » : ancien nom de la machine, si on le change."""
        hosts = list(dict.fromkeys(self.clean_host(h) for h in hosts))
        port = check_int(22 if port in (None, "") else port, 1, 65535, T("Le port SSH"))
        if not hosts:
            raise ConfError(T("Choisissez au moins une machine."))
        with self.lock:
            if login not in self.logins:
                raise ConfError(T("Choisissez un identifiant."))
            if old and old != hosts[0]:
                if hosts[0] in self.saved:
                    raise ConfError(T("{0} a déjà une connexion SSH.", hosts[0]))
                self.saved.pop(old, None)
            for h in hosts:
                self.saved[h] = {"port": port, "login": login}
            self._save()

    def delete(self, host: str) -> None:
        with self.lock:
            if self.saved.pop(host, None) is None:
                raise ConfError(T("Cette connexion n'existe plus. Rechargez la page."))
            self._save()
        self.forget(host)

    def forget(self, host: str) -> None:
        """Oublie l'identité d'une machine recréée : la prochaine connexion apprendra la nouvelle."""
        try:
            with open(self.known, encoding="utf-8") as f:
                rows = f.read().splitlines()
        except FileNotFoundError:
            return
        write_private(self.known, "".join(r + "\n" for r in rows if r.split(" ")[0] != host))

    # -- terminaux ----------------------------------------------------------------------

    def _ssh(self, host: str, x: dict) -> tuple[list[str], dict]:
        """Commande ssh, sans l'adresse, et son environnement."""
        if not shutil.which("ssh"):
            raise ConfError(T("Le client SSH n'est pas installé sur ce serveur : apt install openssh-client"))
        command = ["ssh", "-F", "/dev/null", "-p", str(x["port"]), "-l", x["user"]]
        # Première connexion : l'identité de la machine est retenue. Ensuite, si elle change, ssh refuse.
        options = ["StrictHostKeyChecking=accept-new", f"UserKnownHostsFile={self.known}", "GlobalKnownHostsFile=/dev/null", f"HostKeyAlias={host}",
                   "CheckHostIP=no", "UpdateHostKeys=no", "ConnectTimeout=10", "ServerAliveInterval=20", "ServerAliveCountMax=3",
                   "ClearAllForwardings=yes", "ForwardAgent=no", "ForwardX11=no", "PermitLocalCommand=no", "IdentityAgent=none"]
        env = {"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "HOME": "/root", "LANG": "C.UTF-8", "TERM": "xterm-256color"}
        if key := self._key(x):
            options += [f"IdentityFile={os.path.join(self.folder, key)}", "IdentitiesOnly=yes"]
        else:
            options.append("PubkeyAuthentication=no")
        if x.get("password"):
            env.update(self._askpass(x["password"]))
            options.append("NumberOfPasswordPrompts=1")
        for o in options:
            command += ["-o", o]
        return command, env

    def start(self, host: str, ip: str, who: str, cols: int, rows: int) -> Session:
        x = self.saved.get(host) and {**self.saved[host], **self.logins[self.saved[host]["login"]]}
        if not x:
            raise ConfError(T("Aucune connexion SSH n'est enregistrée pour cette machine."))
        if not ip:
            raise ConfError(T("{0} ne mène à aucune adresse. Vérifiez son enregistrement DNS.", host))
        with self.lock:
            self.open_ones = {k: s for k, s in self.open_ones.items() if not s.ended or time.monotonic() - s.seen < 60}
            if sum(not s.ended for s in self.open_ones.values()) >= MOST:
                raise ConfError(T("{0} terminaux sont déjà ouverts. Fermez-en un.", MOST))
            command, env = self._ssh(host, x)
            command += ["-tt", "-e", "none"]
            s = Session([*command, "--", ip], env, who, f"{x['user']}@{host}", cols, rows)
            self.open_ones[s.id] = s
        log("SSH ouvert par {0} : {1} ({2})", who, s.title, ip)
        return s

    def get(self, ident: str, who: str) -> Session:
        s = self.open_ones.get(str(ident))
        if not s or s.who != who:
            raise ConfError(T("Ce terminal est fermé."))
        return s
