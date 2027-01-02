"""Noms courts, verdict sur un nom et dossier de diagnostic, avec un vrai dnsmasq."""
import base64
import io
import json
import os
import shutil
import socket
import subprocess
import sys
import threading
import time
import zipfile

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from homenetwork import conf as C, diagnostic as G, dnsquery  # noqa: E402
from homenetwork.web import create_app  # noqa: E402

CTL = """#!/bin/bash
# Pilote un vrai dnsmasq comme le ferait systemctl.
D={dir}; P=$D/pid
alive() {{ [ -s $P ] && kill -0 "$(cat $P)" 2>/dev/null; }}
stop() {{ alive && kill "$(cat $P)"; for i in $(seq 100); do alive || break; sleep .05; done; rm -f $P; }}
start() {{ dnsmasq -C $D/dnsmasq.conf --pid-file=$P --user=$(id -un); }}
case "$1" in restart) stop; start;; start) start;; stop) stop;; is-active) alive;;
  show) alive && echo ActiveState=active || echo ActiveState=inactive;; esac
"""


@pytest.fixture
def web(tmp_path):
    if not shutil.which("dnsmasq"):
        pytest.skip("dnsmasq absent")
    first = 15353 + 200 * int(os.environ.get("PYTEST_XDIST_WORKER", "gw0")[2:])      # essais lancés en parallèle : chacun ses ports
    for port in range(first, first + 200):                 # libre en UDP et en TCP, et hors des ports que le système distribue
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as udp, socket.socket() as tcp:
            try:
                udp.bind(("127.0.0.1", port))
                tcp.bind(("127.0.0.1", port))
                break
            except OSError:
                continue
    (tmp_path / "dnsmasq.conf").write_text(
        f"port={port}\nlisten-address=127.0.0.1\nbind-interfaces\nno-resolv\nno-hosts\ndomain=maison.lan\n"
        "host-record=nas.maison.lan,10.0.0.5  # mot de passe: hunter2\n#dhcp-host=3c:22:fb:10:9a:07,10.0.0.9\n"
        f"dhcp-leasefile={tmp_path}/leases\n")
    (tmp_path / "leases").write_text("0 3c:22:fb:10:9a:07 10.0.0.100 pc 01:3c:22:fb:10:9a:07\n")
    ctl, journal = tmp_path / "systemctl", tmp_path / "journalctl"
    ctl.write_text(CTL.format(dir=tmp_path))
    journal.write_text("#!/bin/sh\necho 'dnsmasq[1]: started, version 2.91'\necho 'dnsmasq[1]: query[A] secret-visite.example from 10.0.0.100'\n"
                       "echo 'dnsmasq[1]: reply secret-visite.example is 1.2.3.4'\necho 'dnsmasq-dhcp[1]: DHCPACK(eth0) 10.0.0.100 3c:22:fb:10:9a:07 pc'\n")
    ctl.chmod(0o755)
    journal.chmod(0o755)
    app = create_app({"dnsmasq_conf": str(tmp_path / "dnsmasq.conf"), "conf_dir": "", "hosts": str(tmp_path / "hosts"), "state_dir": str(tmp_path / "state"),
                      "systemctl": str(ctl), "journalctl": str(journal)})
    subprocess.run([str(ctl), "start"], check=True)
    time.sleep(0.3)
    app.users.create("admin", "motdepasse-essai", "admin")
    app.users.create("invite", "motdepasse-essai", "lecture")

    def client(user):
        c, head = app.test_client(), {"X-Requested-With": "homenetwork"}

        def call(path, data=None):
            res = c.get("/api/" + path) if data is None else c.post("/api/" + path, json=data, headers=head)
            return res.status_code, res.get_json()
        assert call("login", {"user": user, "password": "motdepasse-essai"})[0] == 200
        return call
    call = client("admin")
    call.app, call.client = app, client
    yield call
    subprocess.run([str(ctl), "stop"])


def ask(web, name):
    res = web("dns/query", {"name": name, "type": "A"})[1]
    return [a["value"] for a in res["answers"]], res["why"]


def add(web, name, ip="10.0.0.4", **more):
    return web("dns", {"type": "A", "fields": {"name": name, "ip": ip}, **more})


def row(web, name):
    return next(r for r in web("dns")[1]["records"] if r["name"] == name)


def test_short_direct_name_gets_the_domain(web):
    add(web, "adguard.ip")                                           # la forme courte que montre l'interface
    assert ask(web, "adguard.ip.maison.lan")[1].startswith("Ce nom est dans vos modifications en attente")
    assert web("pending/apply", {})[0] == 200
    assert ask(web, "adguard.ip.maison.lan") == (["10.0.0.4"], "")
    add(web, "cam.ailleurs.fr", "10.0.0.7")                          # un vrai autre domaine n'est pas touché
    assert row(web, "cam.ailleurs.fr")["warn"] == []


def test_incomplete_name_is_reported_and_repaired(web):
    path = web.app.store.s["dnsmasq_conf"]
    with open(path, "a") as f:
        f.write("host-record=adguard.ip,10.0.0.4\nhost-record=seul,10.0.0.6\nhost-record=duo,duo.maison.lan,10.0.0.7\n")
    web("service/restart", {})
    assert ask(web, "adguard.ip")[0] == ["10.0.0.4"]
    values, why = ask(web, "adguard.ip.maison.lan")
    assert values == [] and why == "Le nom déclaré est « adguard.ip », pas « adguard.ip.maison.lan »."
    r = row(web, "adguard.ip")
    assert r["full"] == "adguard.ip.maison.lan" and "Il manque le domaine" in r["warn"][0]
    assert row(web, "seul")["full"] == "seul.maison.lan" and "full" not in row(web, "duo")
    add(web, r["full"], id=r["id"])
    web("pending/apply", {})
    assert ask(web, "adguard.ip.maison.lan") == (["10.0.0.4"], "") and ask(web, "adguard.ip")[0] == []


def test_editing_completes_only_what_was_typed(web):
    with open(web.app.store.s["dnsmasq_conf"], "a") as f:
        f.write("host-record=court,10.0.0.6\n")
    add(web, "court", "10.0.0.8", id=row(web, "court")["id"])        # nom inchangé : il reste comme dans le fichier
    assert row(web, "court")["value"] == "10.0.0.8"
    add(web, "stock", "10.0.0.8", id=row(web, "court")["id"])
    assert row(web, "stock.maison.lan")["value"] == "10.0.0.8"


def test_declared_but_not_served(web):
    with open(web.app.store.s["dnsmasq_conf"], "a") as f:
        f.write("host-record=tard.maison.lan,10.0.0.6\n")
    assert "redémarrez-le" in ask(web, "tard.maison.lan")[1]
    web("dns/delete", {"ids": [row(web, "nas.maison.lan")["id"]]})
    values, why = ask(web, "nas.maison.lan")
    assert values == ["10.0.0.5"] and "encore servi" in why


def test_other_servers_given_by_dhcp(web, monkeypatch):
    with open(web.app.store.s["dnsmasq_conf"], "a") as f:
        f.write("dhcp-option=option:dns-server,0.0.0.0,10.0.0.4\ndhcp-option=tag:enfants,6,10.0.0.4,10.0.0.3\nhost-record=adguard.maison.lan,10.0.0.4\n")
    web("service/restart", {})
    assert G.dns_servers(web.app.store.config(), []) == ["10.0.0.4", "10.0.0.3"]
    monkeypatch.setattr(G, "ask_all", lambda name, typ, servers: [{"server": ip, "rcode": "NXDOMAIN", "values": []} for ip in servers])
    others = web("dns/query", {"name": "nas.maison.lan", "type": "A"})[1]["others"]
    assert [(o["server"], o["name"], o["same"]) for o in others] == [("10.0.0.4", "adguard.maison.lan", False), ("10.0.0.3", "", False)]


def test_masker():
    m = G.Masker(True)
    assert m("3C:22:fb:10:9a:07 et 01:3c:22:fb:10:9a:07, autre 3c:22:fb:10:9a:08") == "3c:22:fb:00:00:01 et 01:3c:22:fb:00:00:01, autre 3c:22:fb:00:00:02"
    assert m("fd00::1 12:30:45 server=1.1.1.1#53") == "fd00::1 12:30:45 server=1.1.1.1#53"
    assert m("token=abc http://moi:secret@nas/ Mot de passe : toto") == "token=(hidden) http://moi:(hidden)@nas/ Mot de passe : (hidden)"
    assert G.Masker(False)("3c:22:fb:10:9a:07") == "3c:22:fb:10:9a:07"


def test_folder(web):
    web.app.proxies.get("1").saved.update(token="JETONSECRET", url="http://10.0.0.80:81", email="moi@maison.lan")
    w = web.app.watch
    w.ways.update(ntfy={"url": "http://ntfy.maison.lan", "topic": "SUJETSECRET", "auth": "token", "secret": "tk_JETONNTFY"}, webhook={"url": "http://n8n/webhook/CHEMINSECRET"})
    w.on, w.errors, w.told = ["ntfy"], {"ntfy": "smtp.x refuse l'expéditeur moi@maison.lan"}, {"mac:3c:22:fb:10:9a:07": {"ok": True, "since": 0}, "dnsmasq": {"ok": True, "since": 0}}
    w.standing = {"port:10.0.0.5:22": {"kind": "port", "since": 5, "why": "fermé", "name": "nas"}}
    add(web, "neuf")
    code, res = web("diagnostic", {"devices": True, "journal": True, "mask": True})
    assert code == 200
    files = {f["name"]: f["text"] for f in res["files"]}
    path = web.app.store.s["dnsmasq_conf"]
    assert "host-record=nas.maison.lan,10.0.0.5" in files["config" + path] and "+host-record=neuf.maison.lan" in files["pending" + path + ".diff"]
    assert files["dns-check.txt"].startswith("1 noms répondent comme prévu, 0 non.")
    whole = "\n".join(files.values())
    hashes = [u["password"] for u in web.app.users._read().values()]
    notes = json.loads(files["notifications.json"])
    assert list(notes["outages"]) == ["port:10.0.0.5:22"] and notes["channels"]["ntfy"] == {"on": True, "muted_kinds": [], "last_sent": None, "error": "smtp.x refuse l'expéditeur (hidden)"} and len(notes["told"]) == 2
    for secret in ("hunter2", "JETONSECRET", "SUJETSECRET", "JETONNTFY", "CHEMINSECRET", "moi@maison.lan", "10:9a:07", "secret-visite", web.app.secret_key, *hashes):
        assert secret not in whole, secret
    assert "3c:22:fb:00:00:01" in files["leases.txt"] and "DHCPACK" in files["log-dnsmasq.txt"] and "started" in files["log-dnsmasq.txt"]
    with zipfile.ZipFile(io.BytesIO(base64.b64decode(res["zip"]))) as z:
        assert {n.partition("/")[2] for n in z.namelist()} == set(files)
    small = {f["name"]: f["text"] for f in web("diagnostic", {"devices": False, "journal": False})[1]["files"]}
    assert list(json.loads(small["notifications.json"])["told"]) == ["dnsmasq"]
    assert not set(small) & {"leases.txt", "devices.json", "log-dnsmasq.txt"}
    assert web.client("invite")("diagnostic", {})[0] == 403


def test_check_names_reports_the_gap(web):
    conf = web.app.store.config()
    port = int(conf.first("port"))
    with open(web.app.store.s["dnsmasq_conf"], "a") as f:
        f.write("host-record=absent.maison.lan,10.0.0.6\ncname=alias.maison.lan,nas.maison.lan\n")
    text = G.check_names(web.app.store.config(), ("127.0.0.1", port), {})
    assert "absent.maison.lan : attendu 10.0.0.6, obtenu REFUSED" in text and text.startswith("1 noms répondent")
    assert isinstance(C.records(conf), list)


def test_long_answer(web):
    """Une réponse de plus de 512 octets ne tient pas dans un paquet : la question est reposée en TCP."""
    texts = ["x" * 250, "y" * 250, "z" * 250]
    with open(web.app.store.s["dnsmasq_conf"], "a") as f:
        f.write("txt-record=long.maison.lan," + ",".join(texts) + "\n")
    web("service/restart", {})
    status, res = web("dns/query", {"name": "long.maison.lan", "type": "TXT"})
    assert status == 200 and [a["value"] for a in res["answers"]] == [" ".join(texts)]


def test_unreadable_answer(monkeypatch):
    """Ce qui répond sur le port 53 n'est pas forcément un serveur DNS."""
    for answer in (b"", b"\0", b"\x81\x80\0\x01", b"\x81\x80\0\x01\0\x01\0\0\0\0\x03nas\0\0\x01\0\x01\xc0\x0c\0\x01\0\x01\0\0\0\x09\0\x07abc", b"\x81\x80\0\x01\0\0\0\0\0\0\xc0\x0c"):
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.bind(("127.0.0.1", 0))

            def reply(s=s, answer=answer):
                msg, who = s.recvfrom(2048)
                s.sendto(msg[:2] + answer, who)
            threading.Thread(target=reply, daemon=True).start()
            with pytest.raises(OSError, match="illisible"):
                dnsquery.query("nas", "A", *s.getsockname(), timeout=2)
