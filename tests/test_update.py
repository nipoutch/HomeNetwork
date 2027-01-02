"""Mise à jour : faux GitHub local, vrai remplacement de code, vrai redémarrage du programme."""
import http.server
import io
import json
import os
import shutil
import socket
import subprocess
import sys
import tarfile
import threading
import time
import urllib.error
import urllib.request

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
from homenetwork import VERSION  # noqa: E402
from homenetwork.conf import ConfError  # noqa: E402
from homenetwork.store import Store  # noqa: E402
from homenetwork.update import _HttpsOnly, Updater, code_version, is_beta, version_tuple  # noqa: E402

HERE = "8.9.0"                                     # la version en service pendant ces essais : une stable, même quand le dépôt est à une version d'essai


def archive(version="9.0.0", extra="", member=None, api=True):
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tar:
        for folder, dirs, files in os.walk(os.path.join(ROOT, "homenetwork")):
            dirs[:] = [d for d in dirs if d != "__pycache__"]
            for name in files:
                full = os.path.join(folder, name)
                data = open(full, "rb").read()
                if name == "__init__.py":
                    data = data.replace(VERSION.encode(), version.encode())
                if name == "__main__.py":
                    assert b"    from waitress import serve\n" in data
                    data = data.replace(b"    from waitress import serve\n", b"    from waitress import serve\n" + extra.encode())
                if name == "web.py" and not api:
                    before, data = data, data.replace(b"    def health():\n", b"    def health():\n        1 / 0\n")
                    assert data != before
                info = tarfile.TarInfo("nipoutch-HomeNetwork-abc/" + os.path.relpath(full, ROOT))
                info.size = len(data)
                tar.addfile(info, io.BytesIO(data))
        info = tarfile.TarInfo("nipoutch-HomeNetwork-abc/README.md")
        tar.addfile(info)
        if member:
            tar.addfile(member)
    return buf.getvalue()


@pytest.fixture
def github():
    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            hub = self.server
            if self.path.startswith("/files"):
                return self.reply(200, hub.archive)
            if hub.renamed and self.path.startswith("/repos/nipoutch/HomeNetwork/"):      # comme GitHub après un renommage
                self.send_response(301)
                self.send_header("Location", f"http://127.0.0.1:{hub.server_port}/repositories/1/" + self.path.split("/", 4)[4])
                self.end_headers()
                return None
            if self.path.endswith("/releases/latest"):
                return self.reply(200, json.dumps({"tag_name": "v" + hub.version, "body": "Notes"}).encode())
            if self.path.endswith("/releases?per_page=30"):
                return self.reply(200, json.dumps([{"tag_name": "v" + v, "body": "Essai", "prerelease": "beta" in v, "draft": False} for v in hub.all]).encode())
            if "/commits/" in self.path:
                return self.reply(200, json.dumps({"sha": "a" * 40}).encode())
            if self.path.endswith("/tarball/" + "a" * 40):
                self.send_response(302)
                self.send_header("Location", "/files")
                self.end_headers()
                return None
            return self.reply(404, b"{}")

        def reply(self, code, data):
            self.send_response(code)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def log_message(self, *a):
            pass

    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    srv.version, srv.archive, srv.renamed = "9.0.0", archive(), False
    srv.all = ["9.0.0"]
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield srv
    srv.shutdown()


@pytest.fixture
def up(tmp_path, github, monkeypatch):
    """Installation complète dans tmp_path, pilotée par un faux systemctl qui lance le vrai programme."""
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    app = tmp_path / "opt"
    shutil.copytree(os.path.join(ROOT, "homenetwork"), app / "homenetwork", ignore=shutil.ignore_patterns("__pycache__"))
    first = app / "homenetwork" / "__init__.py"
    first.write_text(first.read_text().replace(VERSION, HERE))
    monkeypatch.setattr("homenetwork.update.VERSION", HERE)
    unit = tmp_path / "homenetwork.service"
    unit.write_text("ancienne unité\n")
    (tmp_path / "dnsmasq.conf").write_text("")
    (tmp_path / "hosts").write_text("")
    ctl = tmp_path / "systemctl"
    ctl.write_text(f"""#!/bin/bash
cd {app}
[ "$1" = restart ] || [ "$1" = stop ] || exit 0
[ -e {tmp_path}/pid ] && kill $(cat {tmp_path}/pid) 2>/dev/null && sleep .3
[ "$1" = restart ] || exit 0
nohup {sys.executable} -B -m homenetwork serve --config {tmp_path}/config.json >> {tmp_path}/log 2>&1 &
echo $! > {tmp_path}/pid
""")
    run = tmp_path / "systemd-run"
    run.write_text("""#!/bin/bash
while [[ "$1" == --* ]]; do case "$1" in --property=WorkingDirectory=*) cd "${1#*=*=}";; esac; shift; done
nohup "$@" > /dev/null 2>&1 &
""")
    journal = tmp_path / "journalctl"
    journal.write_text(f"#!/bin/sh\ntail -n 20 {tmp_path}/log\n")
    for f in (ctl, run, journal):
        f.chmod(0o755)
    settings = {"dnsmasq_conf": str(tmp_path / "dnsmasq.conf"), "conf_dir": "", "hosts": str(tmp_path / "hosts"),
                "state_dir": str(tmp_path / "state"), "listen": "127.0.0.1", "port": port, "systemctl": str(ctl),
                "journalctl": str(journal), "systemd_run": str(run), "app_dir": str(app), "unit_file": str(unit),
                "github_api": f"http://127.0.0.1:{github.server_port}"}
    (tmp_path / "config.json").write_text(json.dumps(settings))
    u = Updater(Store(settings).s)
    u.app, u.unit, u.hub = app, unit, github
    subprocess.run([str(ctl), "restart"], check=True)
    yield u
    subprocess.run(f"kill $(cat {tmp_path}/pid)", shell=True)


def finish(u):
    end = time.time() + 70
    while u.busy() and time.time() < end:
        time.sleep(0.2)
    return u.status()["last"]


def installed(u):
    return (u.app / "homenetwork" / "__init__.py").read_text()


def test_versions():
    assert version_tuple("v1.10.0") > version_tuple("1.9") > version_tuple("1.1")
    assert version_tuple("1.2") == version_tuple("1.2.0") and not version_tuple("../x")


def test_beta_versions():
    order = ["2.9.0", "2.10.0-beta.1", "2.10.0-beta.2", "2.10.0-beta.10", "2.10.0", "2.10.1-beta.1"]
    assert sorted(order, key=version_tuple) == order and version_tuple("v2.10.0-beta.1") == version_tuple("2.10.0-beta.1")
    assert [is_beta(v) for v in ("2.10.0-beta.1", "2.10.0", "x", "")] == [True, False, False, False]
    assert not version_tuple("2.10.0-beta") and not version_tuple("2.10.0-rc.1") and not version_tuple("2.10.0-beta.1/../x")


def test_channels(up):
    up.hub.all = ["9.1.0-beta.1", "9.0.0", "9.1.0-beta.2", "pas une version"]
    up.check()
    assert up.channel == "stable" and up.available() == "9.0.0"
    up.choose("early")
    assert up.channel == "early" and up.available() == "9.1.0-beta.2" and up.status()["latest"]["notes"] == "Essai"
    up.hub.all.append("9.1.0")                     # la stable qu'elles préparaient est sortie
    assert up.check()["version"] == "9.1.0"
    up.choose("stable")
    assert up.available() == "9.0.0"
    up.hub.version = "9.2.0-beta.1"                # jamais proposée au canal stable, même si GitHub la donnait
    with pytest.raises(ConfError):
        up.check()
    with pytest.raises(ConfError):
        up.choose("autre")
    up.hub.shutdown()
    up.hub.server_close()
    up.choose("early")                             # GitHub muet : le choix est gardé, rien de l'autre canal n'est proposé
    assert up.channel == "early" and not up.available()


def as_version(monkeypatch, version):
    monkeypatch.setattr("homenetwork.update.VERSION", version)


def test_beta_and_back(up, monkeypatch, tmp_path):
    """Une version d'essai change les données. Le retour à la stable les remet, sans toucher à l'historique de dnsmasq."""
    state = tmp_path / "state"
    (state / "essai.json").write_text('{"avant": 1}')
    (state / "ssh-cles").mkdir(mode=0o700)
    (state / "ssh-cles" / "a").write_text("clé")
    (state / "ssh-cles" / "a").chmod(0o600)
    up.hub.all, up.hub.archive = ["9.1.0-beta.1", "9.0.0"], archive("9.1.0-beta.1")
    up.choose("early")
    assert up.install() == "9.1.0-beta.1" and finish(up)["ok"] and "9.1.0-beta.1" in installed(up)
    as_version(monkeypatch, "9.1.0-beta.1")
    now = up.status()
    assert now["beta"] and now["stable"]["version"] == HERE and not now["previous"]       # pas de retour sans les données
    with pytest.raises(ConfError, match="avec ses données"):
        up.rollback()
    assert os.stat(up.path("stable")).st_mode & 0o777 == 0o700
    (state / "essai.json").write_text('{"nouveau format": []}')
    (state / "courriel.json").write_text("inconnu de la stable")
    (state / "ssh-cles" / "b").write_text("nouvelle")
    (state / "versions" / "20270101").write_text("historique")
    (state / "pending.json").write_text('{"files": {}, "labels": []}')
    up.hub.archive = archive("9.1.0-beta.2")       # une deuxième version d'essai ne remplace pas ce qui est gardé
    up.hub.all.append("9.1.0-beta.2")
    assert up.install() == "9.1.0-beta.2" and finish(up)["ok"]
    as_version(monkeypatch, "9.1.0-beta.2")
    assert up.status()["previous"] == "9.1.0-beta.1" and up.kept()["version"] == HERE
    assert up.back_to_stable() == HERE
    last = finish(up)
    assert last["ok"], last
    as_version(monkeypatch, HERE)
    assert HERE in installed(up) and up.unit.read_text() == "ancienne unité\n"
    assert (state / "essai.json").read_text() == '{"avant": 1}' and not (state / "courriel.json").exists()
    assert os.listdir(state / "ssh-cles") == ["a"] and (state / "ssh-cles" / "a").stat().st_mode & 0o777 == 0o600
    assert (state / "versions" / "20270101").exists() and (state / "pending.json").exists()
    assert up.channel == "stable" and not os.path.exists(up.path("stable")) and not up.status()["stable"]


def test_broken_beta_gives_the_data_back(up, tmp_path):
    """Elle change les données, puis plante : le code et les données d'avant sont remis."""
    notes = tmp_path / "state" / "essai.json"
    notes.write_text('{"avant": 1}')
    up.hub.all, up.hub.archive = ["9.1.0-beta.1"], archive("9.1.0-beta.1", extra=f"    open({str(notes)!r}, 'w').write('abime')\n    raise RuntimeError('cassee')\n")
    up.choose("early")
    up.install()
    last = finish(up)
    assert not last["ok"] and "a été remise." in last["error"] and HERE in installed(up) and notes.read_text() == '{"avant": 1}'


def job_of(tmp_path, back=False):
    """Un remplacement de toutes pièces, et un faux service qui note s'il tourne."""
    update, code, state = tmp_path / "state" / "update", tmp_path / "opt" / "homenetwork", tmp_path / "state"
    for folder, mark in ((code, "avant"), (update / "ready" / "homenetwork", "après")):
        folder.mkdir(parents=True)
        (folder / "marque").write_text(mark)
        (folder / "systemd.service").write_text(mark)
    (tmp_path / "unit").write_text("avant")
    (state / "notes.json").write_text("avant")
    (update / "job.json").write_text(json.dumps({"app_dir": str(tmp_path / "opt"), "unit_file": str(tmp_path / "unit"), "app_service": "h", "systemctl": "true", "journalctl": "true", "listen": "127.0.0.1", "port": 1,
                                                 "state_dir": str(state), "source": str(update / "ready"), "version": "9.1.0-beta.1", "old": HERE, "lang": "fr", "back": back, "keep": True}))

    class Service:
        runs = True

        def stop(self):
            self.runs = False

        def restart(self):
            self.runs = True

        def journal(self, *a, **k):
            return ""
        forgive = stop
    return update, code, state, Service()


@pytest.mark.parametrize("full", ["copy_data", "copytree", "put"])
def test_full_disk(tmp_path, monkeypatch, full):
    """Plus de place, à n'importe quel moment : l'interface repart, avec son code et ses données d'avant, et dit pourquoi."""
    from homenetwork import update as U
    update, code, state, service = job_of(tmp_path)
    monkeypatch.setattr(U, "interface", lambda job: service)
    monkeypatch.setattr(U, "reload", lambda job: None)
    monkeypatch.setattr(U, "_answers", lambda job, version, *a: version == HERE)
    monkeypatch.setattr(U.time, "sleep", lambda s: None)
    real = shutil.copytree

    def no_room(*a, **k):
        raise OSError(28, "No space left on device")
    if full == "copy_data":
        monkeypatch.setattr(U, "copy_data", no_room)
    elif full == "copytree":                       # dès la toute première copie, et toutes les suivantes
        monkeypatch.setattr(U.shutil, "copytree", no_room)
    else:                                          # seulement en posant le nouveau code
        monkeypatch.setattr(U.shutil, "copytree", lambda a, b, *x, **k: no_room() if str(b).endswith(".new") and "opt" in str(b) else real(a, b, *x, **k))
    assert not U.apply_job(str(update / "job.json"))
    assert service.runs and (code / "marque").read_text() == "avant" and (state / "notes.json").read_text() == "avant" and (tmp_path / "unit").read_text() == "avant"
    last = json.loads((update / "last.json").read_text())
    assert not last["ok"] and "le disque est plein" in last["error"] and "a été remise" in last["error"]
    assert sorted(os.listdir(tmp_path / "opt")) == ["homenetwork"]


def test_data_survives_a_full_disk(tmp_path, monkeypatch):
    from homenetwork import update as U
    kept, state = tmp_path / "kept", tmp_path / "state"
    kept.mkdir()
    state.mkdir()
    (kept / "a").write_text("gardé")
    (state / "a").write_text("en place")

    def no_room(a, b, **k):
        os.mkdir(b)
        raise OSError(28, "No space left on device")
    with monkeypatch.context() as m:
        m.setattr(U.shutil, "copytree", no_room)
        with pytest.raises(OSError):
            U.put_data(str(kept), str(state))
    assert os.listdir(state) == ["a"] and (state / "a").read_text() == "en place"
    U.put_data(str(kept), str(state))
    assert (state / "a").read_text() == "gardé" and os.listdir(state) == ["a"] and os.listdir(kept) == ["a"]


def test_broken_second_beta(up, monkeypatch, tmp_path):
    """Entre deux versions d'essai aussi, et la stable gardée ne bouge pas."""
    up.hub.all, up.hub.archive = ["9.1.0-beta.1"], archive("9.1.0-beta.1")
    up.choose("early")
    up.install()
    assert finish(up)["ok"]
    as_version(monkeypatch, "9.1.0-beta.1")
    notes = tmp_path / "state" / "essai.json"
    notes.write_text('{"beta": 1}')
    up.hub.all, up.hub.archive = ["9.1.0-beta.2"], archive("9.1.0-beta.2", extra=f"    open({str(notes)!r}, 'w').write('abime')\n    raise RuntimeError('cassee')\n")
    up.install()
    last = finish(up)
    assert not last["ok"] and "9.1.0-beta.1" in installed(up) and notes.read_text() == '{"beta": 1}' and up.kept()["version"] == HERE


def test_next_stable_keeps_the_data(up, monkeypatch, tmp_path):
    """L'autre sortie : attendre la stable suivante. Rien n'est perdu, et la copie gardée ne sert plus."""
    up.hub.all, up.hub.archive = ["9.1.0-beta.1"], archive("9.1.0-beta.1")
    up.choose("early")
    up.install()
    assert finish(up)["ok"] and os.path.exists(up.path("stable"))
    as_version(monkeypatch, "9.1.0-beta.1")
    (tmp_path / "state" / "essai.json").write_text('{"nouveau": 1}')
    up.choose("stable")
    assert not up.available()                      # la 9.0.0 est plus ancienne
    up.hub.version, up.hub.archive = "9.1.0", archive("9.1.0")
    assert up.install() == "9.1.0" and finish(up)["ok"]
    assert "nouveau" in (tmp_path / "state" / "essai.json").read_text() and not os.path.exists(up.path("stable"))


def test_back_from_the_keyboard(up, tmp_path):
    """« homenetwork stable », quand l'interface ne s'ouvre plus."""
    def stable():
        return subprocess.run([sys.executable, "-B", "-m", "homenetwork", "stable", "--config", str(tmp_path / "config.json")], cwd=up.app, capture_output=True, text=True, timeout=80)
    assert stable().returncode == 1                # déjà sur une stable
    up.hub.all, up.hub.archive = ["9.1.0-beta.1"], archive("9.1.0-beta.1")
    up.choose("early")
    up.install()
    assert finish(up)["ok"]
    got = stable()
    assert got.returncode == 0 and HERE in got.stdout, got.stderr
    assert HERE in installed(up) and up.channel == "stable"


def test_nothing_kept(up):
    with pytest.raises(ConfError, match="pas de version stable"):
        up.back_to_stable()


def test_daily_check(up):
    up.check_daily()
    for _ in range(100):
        if up.available():
            break
        time.sleep(.05)
    assert up.available() == "9.0.0" and up.status()["latest"]["notes"] == "Notes"


def test_token_of_older_versions_is_erased(up, tmp_path):
    stale = os.path.join(up.s["state_dir"], "github-token")
    with open(stale, "w") as f:
        f.write("x")
    Updater(up.s)
    assert not os.path.exists(stale)


def test_install_then_rollback(up):
    assert up.install() == "9.0.0"
    assert up.busy()
    last = finish(up)
    assert last["ok"], last
    assert '"9.0.0"' in installed(up) and "homenetwork serve" in up.unit.read_text()
    assert code_version(up.path("previous")) == HERE      # vu par la 9.0.0 : « Revenir à la… »
    up.rollback()
    assert finish(up)["ok"] and HERE in installed(up)
    assert up.unit.read_text() == "ancienne unité\n"


def test_broken_version_is_reverted(up):
    """Se charge correctement mais plante au démarrage : seul le contrôle HTTP le voit."""
    up.hub.archive = archive(extra="    raise RuntimeError('cassee')\n")
    up.install()
    last = finish(up)
    assert not last["ok"] and "a été remise." in last["error"] and "cassee" in last["log"]
    assert HERE in installed(up) and up.unit.read_text() == "ancienne unité\n"


def test_version_with_a_broken_api_is_reverted(up):
    """La page s'affiche, mais rien derrière ne marche."""
    up.hub.archive = archive(api=False)
    up.install()
    last = finish(up)
    assert not last["ok"] and "a été remise." in last["error"] and HERE in installed(up)


def test_refused_archives(up):
    link = tarfile.TarInfo("r/homenetwork/lien")
    link.type, link.linkname = tarfile.SYMTYPE, "/etc/passwd"
    for bad in (archive(version="8.0.0"), b"rien", archive(member=tarfile.TarInfo("r/homenetwork/../../x")), archive(member=link)):
        up.hub.archive = bad
        with pytest.raises(ConfError):
            up.install()
    up.hub.version = HERE
    with pytest.raises(ConfError, match="déjà à jour"):
        up.install()
    assert HERE in installed(up) and not up.busy()


def test_renamed_repository(up):
    """GitHub redirige l'ancien nom du dépôt."""
    up.hub.renamed = True
    assert up.install() == "9.0.0" and finish(up)["ok"]


def test_download_never_leaves_https():
    """Le code téléchargé s'exécute en root : une redirection vers une adresse en clair est refusée."""
    req = urllib.request.Request("https://api.github.com/x")
    with pytest.raises(urllib.error.HTTPError):
        _HttpsOnly().redirect_request(req, None, 302, "", {}, "http://codeload.github.com/x")
    assert _HttpsOnly().redirect_request(req, None, 302, "", {}, "https://codeload.github.com/x").full_url == "https://codeload.github.com/x"
