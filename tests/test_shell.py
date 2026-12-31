"""Terminal SSH face à un vrai serveur OpenSSH, lancé sur un port libre."""
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import time

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from homenetwork import shell as T  # noqa: E402
from homenetwork.conf import ConfError  # noqa: E402

SSHD = shutil.which("sshd") or "/usr/sbin/sshd"
real = pytest.mark.skipif(os.geteuid() != 0 or not os.path.exists(SSHD) or not shutil.which("ssh"), reason="il faut root et OpenSSH")
WORKER = os.environ.get("PYTEST_XDIST_WORKER", "")      # avec « -n 2 », deux essais tournent à la fois : chacun ses comptes
NAME, SECRET = "essai-homenetwork" + WORKER, 'mot "de" pa$$e à %s\\n'


@pytest.fixture
def shells(tmp_path):
    return T.Shells(str(tmp_path))


@pytest.fixture(scope="module")
def account():
    subprocess.run(["userdel", "-r", NAME], capture_output=True)
    subprocess.run(["useradd", "-m", "-s", "/bin/bash", NAME], check=True)
    subprocess.run(["chpasswd"], input=f"{NAME}:{SECRET}\n".encode(), check=True)
    yield NAME
    subprocess.run(["userdel", "-r", "-f", NAME], capture_output=True)


@pytest.fixture
def server(tmp_path):
    """Démarre un sshd ; server.renew() le relance avec une autre identité, comme une VM recréée."""
    class Server:
        process = None

        def renew(self):
            self.stop()
            key = tmp_path / "cle"
            for f in (key, tmp_path / "cle.pub"):
                f.unlink(missing_ok=True)
            subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", str(key)], check=True)
            os.makedirs("/run/sshd", exist_ok=True)
            self.process = subprocess.Popen([SSHD, "-D", "-e", "-f", "/dev/null", "-p", str(self.port), "-h", str(key), "-o", "ListenAddress=127.0.0.1", "-o", "UsePAM=no",
                                             "-o", "PasswordAuthentication=yes", "-o", "PidFile=none"], stderr=subprocess.DEVNULL)
            for _ in range(100):
                with socket.socket() as s:
                    if s.connect_ex(("127.0.0.1", self.port)) == 0:
                        return
                time.sleep(0.05)

        def stop(self):
            if self.process:
                self.process.terminate()
                self.process.wait()
    s = Server()
    with socket.socket() as free:
        free.bind(("127.0.0.1", 0))
        s.port = free.getsockname()[1]
    s.renew()
    yield s
    s.stop()


def until(session, pattern, at=0, limit=15):
    """Lit comme le navigateur jusqu'à voir ce motif, ou la fin. Renvoie (texte, position)."""
    text, end = "", time.time() + limit
    while time.time() < end:
        data, at = session.read(at, 0.5)
        text += data.decode("utf-8", "replace")
        if re.search(pattern, text) or session.ended and not data:
            return text, at
    raise AssertionError(text)


def give(shells, host, user, password="", port=22):
    """Un identifiant et une machine qui s'en sert."""
    ident = shells.save_login("", {"user": user, "password": password})
    shells.save([host], ident, port)
    return ident


def test_one_login_for_many_machines(shells, tmp_path):
    ident = shells.save_login("", {"name": "Tous les LXC", "user": "marie", "password": "secret"})
    shells.save(["NAS.ip.maison.lan", "10.0.0.5"], ident, "2222")
    assert shells.list() == [{"host": h, "user": "marie", "port": 2222, "saved": True, "key": False, "login": ident, "name": "Tous les LXC"} for h in ("10.0.0.5", "nas.ip.maison.lan")]
    assert shells.login_list() == [{"id": ident, "name": "Tous les LXC", "user": "marie", "saved": True, "key": "", "key_name": "", "count": 2}]
    for name in ("ssh.json", "logins.json"):
        assert (tmp_path / name).stat().st_mode & 0o777 == 0o600
    shells.save_login(ident, {"user": "marie"})                                    # mot de passe non redonné : gardé
    assert shells.logins[ident]["password"] == "secret"
    shells.save_login(ident, {"user": "marie", "password": "nouveau"})             # changé une fois, changé partout
    assert {x["password"] for x in json.loads((tmp_path / "ssh.json").read_text()).values()} == {"nouveau"}
    shells.save_login(ident, {"user": "marie", "password": ""})
    assert not T.Shells(str(tmp_path)).list()[0]["saved"]
    with pytest.raises(ConfError, match="sert encore à 2 machines"):
        shells.delete_login(ident)
    other = shells.save_login("", {"user": "marie", "password": "x"})
    assert [k["name"] for k in shells.login_list()] == ["marie", "Tous les LXC"]
    shells.save(["10.0.0.5"], other)
    shells.save(["vm.ip.maison.lan"], ident, 22, "nas.ip.maison.lan")             # autre nom pour la même machine
    assert [(x["host"], x["login"]) for x in shells.list()] == [("10.0.0.5", other), ("vm.ip.maison.lan", ident)]
    with pytest.raises(ConfError, match="déjà"):
        shells.save(["10.0.0.5"], ident, 22, "vm.ip.maison.lan")
    shells.delete("vm.ip.maison.lan")
    shells.delete_login(ident)
    assert len(shells.list()) == len(shells.login_list()) == 1


def test_refused_values(shells):
    ident = shells.save_login("", {"name": "a", "user": "x"})
    for data in ({"user": "-oProxyCommand=x"}, {"user": "a b"}, {"user": ""}, {"user": "x", "password": "a\nb"}, {"user": "x", "name": "A"}):
        with pytest.raises(ConfError):
            shells.save_login("", data)
    for hosts, login, port in ((["a b"], ident, 22), ([""], ident, 22), (["-oProxyCommand=x"], ident, 22), ([], ident, 22), (["nas"], ident, 0), (["nas"], "99", 22), (["nas"], "", 22)):
        with pytest.raises(ConfError):
            shells.save(hosts, login, port)
    assert shells.list() == []
    with pytest.raises(ConfError):
        shells.start("10.0.0.5", "10.0.0.5", "admin", 80, 24)


def test_connections_of_version_1_10(tmp_path):
    """Une connexion par machine, avec son mot de passe : regroupées, et toujours lisibles par la 1.10."""
    old = {"n8n.ip.maison.lan": {"user": "root", "port": 22, "password": "a"}, "wol.ip.maison.lan": {"user": "root", "port": 22, "password": "a"},
           "nas.ip.maison.lan": {"user": "root", "port": 2222, "password": "b"}, "10.0.0.5": {"user": "marie", "port": 22, "password": ""}}
    (tmp_path / "ssh.json").write_text(json.dumps(old))
    shells = T.Shells(str(tmp_path))
    assert not (tmp_path / "logins.json").exists() and json.loads((tmp_path / "ssh.json").read_text()) == old       # rien d'écrit avant un vrai changement
    assert {(k["name"], k["user"], k["count"]) for k in shells.login_list()} == {("marie", "marie", 1), ("root", "root", 2), ("root (nas)", "root", 1)} or \
        {(k["name"], k["user"], k["count"]) for k in shells.login_list()} == {("marie", "marie", 1), ("root", "root", 1), ("root (n8n)", "root", 2)}
    shells.save_login("", {"user": "autre"})
    after = json.loads((tmp_path / "ssh.json").read_text())
    assert {h: {k: x[k] for k in ("user", "port", "password")} for h, x in after.items()} == old
    # La 1.10 a changé une machine entre-temps : c'est elle qui a raison pour celle-là.
    after["wol.ip.maison.lan"] = {"user": "root", "port": 22, "password": "c"}
    (tmp_path / "ssh.json").write_text(json.dumps(after))
    again = T.Shells(str(tmp_path))
    assert again.logins[again.saved["wol.ip.maison.lan"]["login"]]["password"] == "c" and again.logins[again.saved["n8n.ip.maison.lan"]["login"]]["password"] == "a"


@real
def test_terminal(shells, server, account):
    give(shells, "vm.ip.maison.lan", account, SECRET, server.port)
    s = shells.start("vm.ip.maison.lan", "127.0.0.1", "admin", 91, 33)
    _, at = until(s, r"\$ (\x1b\[K)?$")
    s.write("stty size; echo fini-$((40+2)) é; cat /proc/$PPID/environ 2>&1 | grep -c HOMENETWORK_SSH\n")
    text, at = until(s, r"fini-42 é[\s\S]*\$ (\x1b\[K)?$", at)
    assert "33 91" in text and SECRET not in text
    s.resize(120, 40)
    s.write("stty size\n")
    text, at = until(s, r"40 120", at)
    # Le mot de passe ne se voit pas dans la liste des processus.
    assert SECRET not in subprocess.run(["ps", "axww", "-o", "args"], capture_output=True, text=True).stdout
    s.write("seq 200000\n")                                      # gros affichage : rien ne se perd
    text, at = until(s, r"\n200000\r\n", at, 40)
    assert "\n77777\r\n" in text and "\n150001\r\n" in text
    with pytest.raises(ConfError):
        shells.get(s.id, "quelqu'un d'autre")
    s.write("exit\n")
    until(s, r"jamais", at)
    assert s.ended and s.process.wait(5) is not None             # l'affichage se ferme juste avant la fin de ssh


@real
def test_password_asked_in_the_terminal(shells, server, account):
    give(shells, "vm", account, port=server.port)
    s = shells.start("vm", "127.0.0.1", "admin", 80, 24)
    _, at = until(s, r"password: ")
    s.write(SECRET + "\n")
    until(s, r"\$ (\x1b\[K)?$", at)
    s.close()
    assert s.ended and s.process.poll() is not None


@real
def test_wrong_password_and_new_identity(shells, server, account):
    ident = give(shells, "vm", account, "faux", server.port)
    text, _ = until(shells.start("vm", "127.0.0.1", "admin", 80, 24), "jamais")
    assert "Permission denied" in text
    shells.save_login(ident, {"user": account, "password": SECRET})
    server.renew()
    s = shells.start("vm", "127.0.0.1", "admin", 80, 24)
    until(s, "jamais")
    assert s.changed                                             # le mot de passe n'est pas envoyé à une inconnue
    shells.forget("vm")
    s = shells.start("vm", "127.0.0.1", "admin", 80, 24)
    until(s, r"\$ (\x1b\[K)?$")
    assert not s.changed
    s.close()


# -- clés ------------------------------------------------------------------------------

NEW = "essai-cle" + WORKER


def test_keys(shells, tmp_path):
    one = shells.save_key("", {})
    [k] = shells.key_list()
    assert k["name"] == "HomeNetwork" and k["type"] == "ed25519" and k["public"].endswith(" homenetwork") and k["logins"] == []
    path = tmp_path / "ssh-cles" / one
    assert path.stat().st_mode & 0o777 == 0o600 and path.parent.stat().st_mode & 0o777 == 0o700 and [p.name for p in path.parent.iterdir()] == [one]
    assert k["seal"] in subprocess.run(["ssh-keygen", "-l", "-f", str(path)], capture_output=True, text=True).stdout
    # Importer : avec sa phrase secrète, et des fins de ligne de Windows.
    subprocess.run(["ssh-keygen", "-q", "-t", "ecdsa", "-N", "phrase à moi", "-f", str(tmp_path / "mienne")], check=True)
    mine, public = (tmp_path / "mienne").read_text(), (tmp_path / "mienne.pub").read_text()
    for private, phrase, why in ((mine, "", "phrase secrète"), (mine, "faux", "incorrecte"), (public, "", "clé publique"), ("PuTTY-User-Key-File-3: ssh-ed25519", "", "PuTTYgen"),
                                 ("bonjour", "", "pas une clé"), (path.read_text()[:200], "", "incomplète"), (path.read_text(), "", "déjà enregistrée")):
        with pytest.raises(ConfError, match=why):
            shells.save_key("", {"name": "Mienne", "private": private, "phrase": phrase})
    two = shells.save_key("", {"name": "Mienne", "private": mine.replace("\n", "\r\n"), "phrase": "phrase à moi"})
    assert shells.keys[two]["public"].split()[:2] == public.split()[:2] and shells.key_list()[1]["type"] == "ecdsa-sha2-nistp256"
    with pytest.raises(ConfError, match="déjà"):
        shells.save_key(one, {"name": "mienne"})
    # Un identifiant s'en sert : elle ne peut pas être supprimée.
    ident = shells.save_login("", {"user": "marie", "key": one})
    shells.save_login(ident, {"user": "marie"})
    assert shells.login_list()[0]["key_name"] == "HomeNetwork" and T.Shells(str(tmp_path)).key_list()[0]["logins"] == ["marie"]
    with pytest.raises(ConfError, match="sert encore"):
        shells.delete_key(one)
    with pytest.raises(ConfError, match="n'existe plus"):
        shells.save_login("", {"user": "x", "key": "99"})
    shells.save_login(ident, {"user": "marie", "key": ""})
    shells.delete_key(one)
    assert not path.exists() and [k["name"] for k in shells.key_list()] == ["Mienne"]


def test_script(shells, tmp_path):
    key = shells.save_key("", {})
    text = shells.script(key, "marie", ["192.168.1.2", "10.0.0.2"])
    assert "|| COMPTE='marie'\n" in text and f"""|| CLES='from="192.168.1.2,10.0.0.2" {shells.keys[key]['public']}'\n""" in text
    assert "|| CLES='ssh-ed25519 " in shells.script(key, "marie", [])
    for bad in ("", "a'; reboot; '", "-x", "a b"):
        with pytest.raises(ConfError):
            shells.script(key, bad, [])
    with pytest.raises(ConfError):
        shells.script("9", "marie", [])
    assert subprocess.run(["sh", "-n"], input=text, text=True).returncode == 0


def wait(shells, ident, limit=120):
    end = time.time() + limit
    while time.time() < end and not shells.jobs[ident]["done"]:
        time.sleep(0.1)
    return shells.jobs[ident]


@pytest.fixture
def sudoer(account):
    """Le compte d'essai passe root avec son mot de passe, comme sur une Ubuntu."""
    rule = f"/etc/sudoers.d/{NAME}"
    with open(rule, "w") as f:
        f.write(f"{NAME} ALL=(ALL:ALL) ALL\n")
    os.chmod(rule, 0o440)
    yield account
    for name in (rule, f"/etc/sudoers.d/zz-ssh-{NEW}"):
        if os.path.exists(name):
            os.unlink(name)
    subprocess.run(["userdel", "-r", "-f", NEW], capture_output=True)


@real
@pytest.mark.skipif(not shutil.which("sudo"), reason="il faut sudo")
def test_key_installed_on_a_machine(shells, account, server, sudoer, tmp_path):
    key = shells.save_key("", {})
    old = give(shells, "vm.ip.maison.lan", account, SECRET, server.port)
    run = lambda user=NEW, sources=("127.0.0.1",): wait(shells, shells.install("vm.ip.maison.lan", "127.0.0.1", key, user, list(sources), "admin"))  # noqa: E731
    # La clé n'est pas acceptée depuis cette adresse : l'identifiant qui marche est gardé.
    job = run(sources=["10.9.9.9"])
    assert not job["ok"] and "la machine la refuse" in job["text"] and shells.list()[0]["login"] == old
    job = run()
    assert job["ok"], job
    assert any("conditions sont mises à jour" in t for t in job["lines"]) and not any(SECRET in t for t in job["lines"])
    allowed = open(f"/home/{NEW}/.ssh/authorized_keys").read()
    assert allowed == f"""from="127.0.0.1" {shells.keys[key]['public']}\n"""
    x = shells.list()[0]
    assert (x["user"], x["name"], x["key"], x["saved"], x["port"]) == (NEW, f"{NEW} (clé)", True, False, server.port)
    # Terminal ouvert par la clé seule, puis root sans mot de passe.
    s = shells.start("vm.ip.maison.lan", "127.0.0.1", "admin", 80, 24)
    text, at = until(s, r"[$#] ")
    s.write("sudo -n id -un\n")
    assert "assword" not in text + until(s, r"l?root\r\n", at)[0]
    s.close()
    assert run()["ok"] and len(shells.logins) == 2                                   # par la clé cette fois, sans doublon
    # Un compte qui ne passe pas root, puis un mauvais mot de passe.
    os.unlink(f"/etc/sudoers.d/{NAME}")
    shells.save(["vm.ip.maison.lan"], old, server.port)
    assert "ne peut pas passer root" in run()["text"]
    shells.save_login(old, {"user": account, "password": "faux"})
    assert "accès refusé" in run()["text"]
    shells.save_login(old, {"user": account, "password": ""})
    with pytest.raises(ConfError, match="ne peut pas entrer seul"):
        run()


@real
@pytest.mark.skipif(os.environ.get("HOMENETWORK_MACHINE_JETABLE") != "1", reason="touche aux clés de root")
def test_key_for_root(shells, account, server, sudoer):
    key = shells.save_key("", {})
    give(shells, "vm.ip.maison.lan", account, SECRET, server.port)
    job = wait(shells, shells.install("vm.ip.maison.lan", "127.0.0.1", key, "root", [], "admin"))
    assert job["ok"] and shells.list()[0]["user"] == "root" and not os.path.exists("/etc/sudoers.d/zz-ssh-root")
    with open("/root/.ssh/authorized_keys") as f:
        assert shells.keys[key]["public"] in f.read()


def test_closed_terminals_never_read_another_connection():
    """Un terminal fermé rendait son numéro de fichier pendant qu'un fil l'attendait encore : ce fil pouvait lire la connexion suivante."""
    from homenetwork.shell import Session
    kept, before = [], len(os.listdir("/proc/self/fd"))
    for _ in range(15):
        s = Session(["sh", "-c", "echo pret; exec cat"], dict(os.environ), "admin", "x", 80, 24)
        until(s, "pret")
        s.write("bonjour\n")
        until(s, "bonjour")
        s.close()
        assert s.ended and not s.listener.is_alive() and s.process.poll() is not None
        r, w = os.pipe()                                                                     # reprend les numéros libérés
        os.write(w, b"secret d'une autre connexion")
        kept.append((s, r, w))
        s.write("trop tard")
        s.resize(90, 20)
        s.close()
    assert all(b"secret" not in s.data and os.read(r, 100) == b"secret d'une autre connexion" for s, r, _ in kept)
    for _, r, w in kept:
        os.close(r)
        os.close(w)
    assert len(os.listdir("/proc/self/fd")) <= before + 1
