"""Tests de l'édition de configuration, validés par le vrai « dnsmasq --test »."""
import json
import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from homenetwork import conf as C  # noqa: E402
from homenetwork.store import ApplyError, Store  # noqa: E402

MAIN = """# en-tete
domain=lan.test
expand-hosts
#bogus-priv
server=9.9.9.9#53 # quad9
dhcp-range=10.0.0.100,10.0.0.199,12h
dhcp-host=aa:bb:cc:dd:ee:01,10.0.0.10,nas # note
cname=a.lan.test,b.lan.test,reverse.lan.test
host-record=reverse.lan.test,10.0.0.4
"""


@pytest.fixture
def store(tmp_path):
    (tmp_path / "dnsmasq.conf").write_text(MAIN)
    (tmp_path / "hosts").write_text("127.0.0.1 localhost\n10.0.0.2 dns.lan.test dns\n")
    ctl = tmp_path / "systemctl"          # service simulé : échoue si le fichier « casse » existe
    ctl.write_text(f'#!/bin/sh\necho "$1" >> {tmp_path}/calls\n'
                   f'if grep -q 10.9.9.9 {tmp_path}/dnsmasq.conf; then case "$1" in restart|is-active) exit 1;; esac; fi\n')
    ctl.chmod(0o755)
    return Store({"dnsmasq_conf": str(tmp_path / "dnsmasq.conf"), "conf_dir": "", "hosts": str(tmp_path / "hosts"),
                  "state_dir": str(tmp_path / "state"), "lease_file": str(tmp_path / "leases"),
                  "systemctl": str(ctl), "journalctl": "true"})


def text(store):
    return store.config().text(store.s["dnsmasq_conf"])


def rec(store, name):
    return next(r for r in C.records(store.config()) if r["name"] == name)


def test_comment_and_tokens():
    assert C.split_comment("server=1.1.1.1#53 # x") == ("server=1.1.1.1#53", "x")
    assert C.split_comment('txt-record=a,"b # c"')[0] == 'txt-record=a,"b # c"'
    assert C.tokens('a,"b, \\"c\\"",d') == ["a", 'b, "c"', "d"]


def test_only_touched_line_changes(store):
    r = C.reservations(store.config())[0]
    store.edit(C.save_reservation, {"macs": r["macs"], "ip": "10.0.0.11", "name": "nas", "note": r["note"]}, r["id"])
    assert text(store) == MAIN.replace("10.0.0.10,nas # note", "10.0.0.11,nas  # note")


def test_shared_cname_line(store):
    store.edit(C.delete_records, [rec(store, "a.lan.test")["id"]])
    assert "cname=b.lan.test,reverse.lan.test\n" in text(store)


def test_hosts_short_and_long_name_go_together(store):
    store.edit(C.delete_records, [rec(store, "dns.lan.test")["id"]])
    assert store.config().text(store.s["hosts"]) == "127.0.0.1 localhost\n"


@pytest.mark.parametrize("bad", [{"ip": "10.0.0.10"}, {"ip": "10.1.0.5"}, {"macs": "aa:bb:cc:dd:ee:01"}, {"name": "a\nport=1"}])
def test_bad_reservations(store, bad):
    with pytest.raises(C.ConfError):
        store.edit(C.save_reservation, {"macs": "aa:bb:cc:dd:ee:09", "ip": "10.0.0.50", **bad}, None)
    assert not store.pending


def test_flag_uncomments_in_place(store):
    store.edit(C.save_settings, {"flags": {"bogus-priv": True}})
    assert text(store) == MAIN.replace("#bogus-priv", "bogus-priv")
    store.edit(C.save_settings, {"flags": {"bogus-priv": False}})
    assert not store.pending


def test_list_replace_only_item(store):
    s = C.read_settings(store.config())
    store.edit(C.save_settings, {"lists": {"server": [{"domain": "", "addr": "1.1.1.1"}]}})
    assert "server=1.1.1.1" in text(store) and "9.9.9.9" not in text(store)
    assert len(s["lists"]["server"]) == 1


def test_refused_by_dnsmasq(store):
    path = store.s["dnsmasq_conf"]
    with pytest.raises(C.ConfError, match="ligne 10"):
        store.stage({path: MAIN + "nimporte=1\n"}, "x")
    assert not store.pending


def test_apply_history_restore(store):
    store.edit(C.save_service, {"name": "n8n", "ip": "10.0.0.11"}, "reverse", "ip")
    store.apply()
    assert "host-record=n8n.ip.lan.test,10.0.0.11" in open(store.s["dnsmasq_conf"]).read()
    store.restore(store.history()[0]["id"])
    assert text(store) == MAIN


def test_rollback_when_service_fails(store):
    store.edit(C.save_settings, {"lists": {"listen-address": [{"value": "10.9.9.9"}]}})
    with pytest.raises(ApplyError):
        store.apply()
    assert open(store.s["dnsmasq_conf"]).read() == MAIN
    assert store.pending                  # la saisie n'est pas perdue


def test_delete_lease(store):
    rows = "100 aa:bb:cc:dd:ee:01 10.0.0.10 nas *\n200 aa:bb:cc:dd:ee:02 10.0.0.101 * 01:aa\n"
    open(store.s["lease_file"], "w").write(rows)
    assert store.delete_leases(["10.0.0.101"]) == 1
    assert open(store.s["lease_file"]).read() == rows.split("\n")[0] + "\n"


def client(store, user=None, password=None):
    from homenetwork.web import create_app
    c = create_app(store.s).test_client()
    c.post_json = lambda url, data=None: c.post(url, json=data or {}, headers={"X-Requested-With": "homenetwork"})
    if user:
        assert c.post_json("/api/login", {"user": user, "password": password}).status_code == 200
    return c


@pytest.fixture
def users(store):
    from homenetwork.users import Users
    u = Users(os.path.join(store.s["state_dir"], "users.json"))
    u.create("admin", "admin-essai-pass", "admin")
    u.create("lecteur", "lecteur-essai-pass", "lecture")
    return u


def test_api_needs_login(store, users):
    c = client(store)
    assert c.get("/api/state").status_code == 401
    assert c.post("/api/service/stop", data=json.dumps({})).status_code == 403
    assert c.post_json("/api/login", {"user": "admin", "password": "non"}).status_code == 403
    assert c.post_json("/api/login", {"user": "inconnu", "password": "admin-essai-pass"}).status_code == 403


def test_reader_cannot_write(store, users):
    """Parcourt toutes les routes : une nouvelle route d'écriture est donc couverte d'office."""
    from homenetwork.web import READER_POSTS
    c = client(store, "lecteur", "lecteur-essai-pass")
    assert c.get("/api/state").get_json()["user"] == {"name": "lecteur", "label": "", "role": "lecture", "lang": "", "color": ""}
    assert c.get("/api/users").status_code == 403
    tried = 0
    for rule in c.application.url_map.iter_rules():
        if "POST" in rule.methods and rule.rule not in READER_POSTS | {"/api/login"}:
            url = rule.rule.replace("<action>", "stop").replace("<ident>", "x").replace("<name>", "admin")
            assert c.post_json(url).status_code == 403, url
            tried += 1
    assert tried >= 12
    assert not os.path.exists(os.path.join(os.path.dirname(store.s["dnsmasq_conf"]), "calls")) or \
        "stop" not in open(os.path.join(os.path.dirname(store.s["dnsmasq_conf"]), "calls")).read()


def test_accounts_lifecycle(store, users):
    c = client(store, "admin", "admin-essai-pass")
    assert c.post_json("/api/users", {"name": "Paul", "password": "court", "role": "admin"}).status_code == 400
    assert c.post_json("/api/users", {"name": "Paul", "password": "paul-essai-pass", "role": "admin"}).status_code == 200
    assert c.post_json("/api/users", {"name": "paul", "password": "paul-essai-pass", "role": "admin"}).status_code == 400
    assert "password" not in c.get("/api/users").get_data(as_text=True)
    paul = client(store, "paul", "paul-essai-pass")
    c.post_json("/api/users/paul", {"role": "lecture"})
    assert paul.post_json("/api/service/stop").status_code == 403     # effet immédiat
    c.post_json("/api/users/paul", {"password": "autre-essai-pass"})
    assert paul.get("/api/state").status_code == 401                  # session fermée
    assert c.post_json("/api/users/admin/delete").status_code == 400
    assert c.post_json("/api/users/paul/delete").status_code == 200


def test_own_password_and_last_admin(store, users):
    c = client(store, "lecteur", "lecteur-essai-pass")
    assert c.post_json("/api/me/password", {"current": "faux", "password": "nouveau-essai-pass"}).status_code == 400
    assert c.post_json("/api/me/password", {"current": "lecteur-essai-pass", "password": "nouveau-essai-pass"}).status_code == 200
    assert c.get("/api/state").status_code == 200
    with pytest.raises(C.ConfError):
        users.delete("admin")
    with pytest.raises(C.ConfError):
        users.update("admin", role="lecture")


def test_old_single_password_becomes_admin(store):
    from werkzeug.security import generate_password_hash
    store.s["password"] = generate_password_hash("ancien-essai-pass")
    assert client(store, "admin", "ancien-essai-pass").get("/api/state").status_code == 200


PVE = "127.0.0.1 localhost\n::1 localhost ip6-localhost\nff02::1 ip6-allnodes\n127.0.1.1 seul\n10.0.0.7 vieux\n# --- BEGIN PVE ---\n10.0.0.2 HOMENETWORK.lan.test HOMENETWORK\n# --- END PVE ---\n"


def test_names_written_by_proxmox_move_to_dnsmasq(store):
    hosts = store.s["hosts"]
    with open(hosts, "w") as f:
        f.write(PVE)
    before = {(r["name"], r["value"]) for r in C.records(store.config()) if r["type"] == "A"}
    found = C.read_hosts(store.config())
    assert found["used"] and [(x["ip"], x["names"], x["proxmox"]) for x in found["names"]] == [
        ("10.0.0.7", ["vieux"], False), ("10.0.0.2", ["HOMENETWORK.lan.test", "HOMENETWORK"], True)]
    store.edit(C.adopt_hosts)
    conf = store.config()
    assert hosts not in conf.files and hosts not in store.pending and not C.read_hosts(conf)["used"]
    rows = [r for r in C.records(conf) if r["type"] == "A"]
    after = {(r["name"], r["value"]) for r in rows}
    assert before - {("seul.lan.test", "127.0.1.1")} <= after and ("homenetwork", "10.0.0.2") in after      # le nom court répond toujours
    assert not any(r["readonly"] for r in rows)
    with pytest.raises(C.Unchanged):
        store.edit(C.adopt_hosts)
    store.edit(C.save_settings, {"flags": {"no-hosts": False}})
    assert hosts in store.config().files


def test_adopted_names_are_not_doubled(store):
    with open(store.s["hosts"], "w") as f:
        f.write("10.0.0.7 double.lan.test\n10.0.0.8 alias.lan.test\n")
    main = store.s["dnsmasq_conf"]
    with open(main, "a") as f:
        f.write("host-record=double.lan.test,double,10.0.0.7\ncname=alias.lan.test,double.lan.test\n")
    store.edit(C.adopt_hosts)
    new = store.config().text(main)
    assert new.count("10.0.0.7") == 1                          # déjà déclaré : rien à ajouter
    assert "10.0.0.8" not in new                               # déjà un alias : il ne supporte pas d'adresse
