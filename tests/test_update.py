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
from homenetwork.update import _HttpsOnly, Updater, code_version, version_tuple  # noqa: E402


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
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield srv
    srv.shutdown()


@pytest.fixture
def up(tmp_path, github):
    """Installation complète dans tmp_path, pilotée par un faux systemctl qui lance le vrai programme."""
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    app = tmp_path / "opt"
    shutil.copytree(os.path.join(ROOT, "homenetwork"), app / "homenetwork", ignore=shutil.ignore_patterns("__pycache__"))
    unit = tmp_path / "homenetwork.service"
    unit.write_text("ancienne unité\n")
    (tmp_path / "dnsmasq.conf").write_text("")
    (tmp_path / "hosts").write_text("")
    ctl = tmp_path / "systemctl"
    ctl.write_text(f"""#!/bin/bash
cd {app}
[ "$1" = restart ] || exit 0
[ -e {tmp_path}/pid ] && kill $(cat {tmp_path}/pid) 2>/dev/null && sleep .3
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
    assert code_version(up.path("previous")) == VERSION      # vu par la 9.0.0 : « Revenir à la… »
    up.rollback()
    assert finish(up)["ok"] and VERSION in installed(up)
    assert up.unit.read_text() == "ancienne unité\n"


def test_broken_version_is_reverted(up):
    """Se charge correctement mais plante au démarrage : seul le contrôle HTTP le voit."""
    up.hub.archive = archive(extra="    raise RuntimeError('cassee')\n")
    up.install()
    last = finish(up)
    assert not last["ok"] and "a été remise." in last["error"] and "cassee" in last["log"]
    assert VERSION in installed(up) and up.unit.read_text() == "ancienne unité\n"


def test_version_with_a_broken_api_is_reverted(up):
    """La page s'affiche, mais rien derrière ne marche."""
    up.hub.archive = archive(api=False)
    up.install()
    last = finish(up)
    assert not last["ok"] and "a été remise." in last["error"] and VERSION in installed(up)


def test_refused_archives(up):
    link = tarfile.TarInfo("r/homenetwork/lien")
    link.type, link.linkname = tarfile.SYMTYPE, "/etc/passwd"
    for bad in (archive(version="8.0.0"), b"rien", archive(member=tarfile.TarInfo("r/homenetwork/../../x")), archive(member=link)):
        up.hub.archive = bad
        with pytest.raises(ConfError):
            up.install()
    up.hub.version = VERSION
    with pytest.raises(ConfError, match="déjà à jour"):
        up.install()
    assert VERSION in installed(up) and not up.busy()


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
