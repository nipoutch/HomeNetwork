"""Reverse proxies, services et lien avec Nginx Proxy Manager, face à un faux NPM qui imite les réponses du vrai (2.17)."""
import json
import os
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from homenetwork import conf as C, npm as M  # noqa: E402
from homenetwork.conf import ConfError  # noqa: E402
from homenetwork.web import create_app  # noqa: E402


class Fake(BaseHTTPRequestHandler):
    """Juste ce que HomeNetwork utilise : jetons, hôtes, certificats."""

    def log_message(self, *args):
        pass

    def reply(self, code, data):
        raw = json.dumps(data).encode()
        self.send_response(code)
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def error(self, code, message):
        self.reply(code, {"error": {"code": code, "message": message}})

    def do(self):
        s, path = self.server, self.path.removeprefix("/api/")
        size = int(self.headers.get("Content-Length") or 0)
        data = json.loads(self.rfile.read(size)) if size else None
        s.calls.append((self.command, path, data))
        if path == "tokens" and self.command == "POST":
            if set(data) != {"identity", "secret"}:
                return self.error(400, "data must NOT have additional properties")
            if data["secret"] != "bon":
                return self.error(400, "Invalid email or password")
            return self.reply(200, {"requires_2fa": True, "challenge_token": "defi"} if s.two_factor else {"token": "court"})
        if path == "tokens/2fa":
            return self.reply(200, {"token": "court"}) if data == {"challenge_token": "defi", "code": "123456"} else self.error(400, "Invalid verification code")
        if self.headers.get("Authorization") not in ("Bearer court", f"Bearer long{s.issued}"):
            return self.error(400, "Token has expired")
        if path == "tokens?expiry=30d":
            s.issued += 1
            return self.reply(200, {"token": f"long{s.issued}"})
        if path.startswith("nginx/access-lists"):
            ident = path.partition("?")[0].removeprefix("nginx/access-lists").strip("/")
            if s.lists is None:
                return self.error(403, "Permission Denied")
            if self.command == "GET":
                return self.reply(200, [{**x, "items": [{"username": i["username"], "password": "", "hint": "x**"} for i in x["items"]]} for x in s.lists.values()])
            if self.command == "DELETE":
                del s.lists[int(ident)]
                return self.reply(200, True)
            s.last += 1
            old = s.lists.get(int(ident)) if ident else None
            known = {i["username"]: i["password"] for i in (old or {"items": []})["items"]}
            item = {**data, "items": [{**i, "password": i["password"] or known[i["username"]]} for i in data["items"]], "id": int(ident) if ident else s.last}
            s.lists[item["id"]] = item
            return self.reply(200, item)
        if path == "nginx/certificates":
            return self.reply(200, s.certs) if s.certs is not None else self.error(403, "Permission Denied")
        if path == "nginx/proxy-hosts":
            if self.command == "GET":
                return self.reply(200, list(s.hosts.values()))
            for name in data["domain_names"]:
                if any(name in h["domain_names"] for h in s.hosts.values()):
                    return self.error(400, f"{name} is already in use")
            s.last += 1
            s.hosts[s.last] = {**data, "id": s.last, "enabled": True, "meta": s.meta}
            return self.reply(201, {**s.hosts[s.last], "meta": {}})       # le vrai ne dit pas ici que nginx a refusé
        ident, _, action = path.removeprefix("nginx/proxy-hosts/").partition("/")
        host = s.hosts.get(int(ident))
        if not host:
            return self.error(404, f"Not Found - {ident}")
        if self.command == "DELETE":
            del s.hosts[int(ident)]
        elif action:
            host["enabled"] = action == "enable"
        elif self.command == "PUT":
            host.update(data, meta=s.meta)
        else:
            return self.reply(200, host)
        return self.reply(200, True)

    do_GET = do_POST = do_PUT = do_DELETE = do


def host(ident, names, target="10.0.0.5", port=80, **more):
    return {"id": ident, "domain_names": names, "forward_scheme": "http", "forward_host": target, "forward_port": port, "certificate_id": 0,
            "ssl_forced": False, "allow_websocket_upgrade": False, "block_exploits": False, "enabled": True, "meta": {}, "locations": [],
            "advanced_config": "# à moi", **more}


def start():
    server = HTTPServer(("127.0.0.1", 0), Fake)
    server.calls, server.hosts, server.last, server.issued, server.two_factor, server.meta = [], {}, 10, 0, False, {"nginx_online": True}
    server.lists = {}
    server.certs = [{"id": 3, "nice_name": "Joker", "domain_names": ["*.maison.lan"], "expires_on": ""}]
    server.url = f"http://127.0.0.1:{server.server_port}"
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server


@pytest.fixture
def fake():
    server = start()
    yield server
    server.shutdown()
    server.server_close()


@pytest.fixture
def fake2():
    server = start()
    yield server
    server.shutdown()
    server.server_close()


@pytest.fixture
def proxies(tmp_path):
    return M.Proxies(str(tmp_path / "proxies.json"), "reverse")


@pytest.fixture
def npm(proxies, fake):
    n = proxies.get("1")
    n.connect(fake.url, "moi@maison.lan", "bon")
    return n


GOOD = {"scheme": "http", "host": "10.0.0.5", "port": "8096", "certificate_id": 3, "ssl_forced": True, "websocket": True, "block_exploits": True}


def test_url():
    assert M.clean_url(" 10.0.0.5:81/login ") == "http://10.0.0.5:81"
    assert M.clean_url("https://npm.maison.lan/") == "https://npm.maison.lan"
    for bad in ("", "ftp://x", "http://moi:secret@x", "http://x:port", "http://a b"):
        with pytest.raises(ConfError):
            M.clean_url(bad)


def test_connection_keeps_a_token_never_the_password(npm, proxies, tmp_path):
    path = tmp_path / "proxies.json"
    assert json.loads(path.read_text())["list"][0]["token"].startswith("long") and '"bon"' not in path.read_text()
    assert path.stat().st_mode & 0o777 == 0o600
    again = M.Proxies(str(path), "autre").get("1")
    assert again.connected and again.saved["target"] == "reverse"
    npm.disconnect()
    assert "token" not in path.read_text() and npm.snapshot() is None


def test_hosts_survive_a_restart_while_npm_is_down(npm, proxies, tmp_path):
    ident = npm.create("photo.maison.lan", GOOD)
    path = str(tmp_path / "proxies.json")
    npm.saved["url"] = "http://127.0.0.1:9"                  # NPM arrêté
    proxies.keep()
    proxies.save()
    p = M.Proxies(path, "reverse").get("1")
    p.refresh()
    assert "injoignable" in p.error and [h["id"] for h in p.hosts] == [ident] and p.status()["ready"]
    npm.saved["url"] = "http://ailleurs"                     # un autre NPM : l'ancienne liste ne vaut plus rien
    proxies.save()
    assert M.Proxies(path, "reverse").get("1").hosts is None


def test_list_of_proxies(proxies, tmp_path):
    two = proxies.add("Garage", "reverse2")
    assert [p.saved["id"] for p in M.Proxies(proxies.path, "x").items] == ["1", "2"]
    for bad in ("", "garage", "x" * 41):
        with pytest.raises(ConfError):
            proxies.check_label(bad)
    assert proxies.check_label(" Garage ", "2") == "Garage"
    proxies.remove("1")
    proxies.remove(two.saved["id"])
    assert M.Proxies(proxies.path, "reverse").items == []           # la liste vidée à la main le reste
    with pytest.raises(ConfError):
        proxies.get("1")


def test_wrong_password_changes_nothing(npm, fake):
    with pytest.raises(ConfError, match="refuse cet e-mail"):
        npm.connect(fake.url, "moi@maison.lan", "faux")
    assert npm.connected


def test_two_factor(proxies, fake):
    fake.two_factor, n = True, proxies.get("1")
    for code in ("", "000000"):
        with pytest.raises(M.NeedCode):
            n.connect(fake.url, "a", "bon", code)
    n.connect(fake.url, "a", "bon", " 123456 ")
    assert n.connected


def test_token_is_renewed_daily_and_failure_keeps_the_list(npm, fake):
    fake.hosts[1] = host(1, ["nas.maison.lan"])
    npm.refresh()
    old = npm.saved["token"]
    npm.saved["renewed"] = time.time() - 2 * M.DAY
    npm.refresh()
    assert npm.saved["token"] != old and not npm.error
    npm.saved["token"] = "perime"
    npm.refresh()
    assert "Reliez-le" in npm.error and len(npm.hosts) == 1


def test_unreachable_is_not_slow(npm, fake):
    fake.shutdown()
    fake.server_close()
    npm.read_at = 0
    start = time.time()
    assert npm.snapshot() == [] and time.time() - start < 0.5      # la lecture se fait en arrière-plan
    npm.refresh()
    assert "injoignable" in npm.error


def test_account_without_certificates(npm, fake):
    fake.certs = None
    npm.refresh()
    assert npm.certs == [] and npm.error == ""


def test_create_and_rollback(npm, fake):
    ident = npm.create("jelly.maison.lan", GOOD)
    made = fake.hosts[ident]
    assert (made["forward_port"], made["ssl_forced"], made["http2_support"]) == (8096, True, True)
    with pytest.raises(ConfError, match="déjà utilisé"):
        npm.create("jelly.maison.lan", GOOD)
    fake.meta = {"nginx_online": False, "nginx_err": "unknown directive"}
    with pytest.raises(ConfError, match="unknown directive"):
        npm.create("casse.maison.lan", GOOD)
    assert list(fake.hosts) == [ident]


def test_update_touches_only_what_changed(npm, fake):
    fake.hosts[1] = host(1, ["nas.maison.lan"])
    fields = {**GOOD, "port": 80, "certificate_id": 0, "ssl_forced": True, "websocket": True, "block_exploits": False}
    npm.update(1, fields)
    assert [c for c in fake.calls if c[0] == "PUT"] == [("PUT", "nginx/proxy-hosts/1", {"allow_websocket_upgrade": True})]
    assert fake.hosts[1]["advanced_config"] == "# à moi"
    count = len(fake.calls)
    npm.update(1, fields)                                          # rien de nouveau : une lecture, aucune écriture
    assert [c[0] for c in fake.calls[count:]] == ["GET"]


def test_remove_one_name_or_the_host(npm, fake):
    fake.hosts[1] = host(1, ["a.maison.lan", "b.maison.lan"])
    npm.remove(1, "a.maison.lan")
    assert fake.hosts[1]["domain_names"] == ["b.maison.lan"]
    with pytest.raises(ConfError):
        npm.remove(1, "a.maison.lan")
    npm.remove(1, "b.maison.lan")
    assert fake.hosts == {}


def test_access_lists(npm, fake):
    save = lambda ident, **f: npm.save_list(ident, {"name": "Famille", "users": [], "clients": [], **f})  # noqa: E731
    save(None, users=[{"username": "moi", "password": "x1"}, {"username": "", "password": ""}], clients=[{"address": "192.168.1.7/24", "directive": "allow"}], any=True)
    (ident, made), = fake.lists.items()
    assert made["clients"] == [{"address": "192.168.1.0/24", "directive": "allow"}] and made["satisfy_any"] is True
    assert npm.lists == [{"id": ident, "name": "Famille", "any": True, "pass_auth": False, "users": ["moi"], "clients": made["clients"]}]
    save(ident, users=[{"username": "moi", "password": ""}, {"username": "toi", "password": "y"}])       # « moi » garde son mot de passe
    assert [i["password"] for i in fake.lists[ident]["items"]] == ["x1", "y"]
    for bad in ({"name": " "}, {}, {"users": [{"username": "neuf", "password": ""}]}, {"users": [{"username": "a:b", "password": "x"}]},
                {"users": [{"username": "a", "password": "x"}] * 2}, {"clients": [{"address": "chez moi"}]}):
        with pytest.raises(ConfError):
            save(ident, **bad)
    with pytest.raises(ConfError, match="déjà"):
        save(None, name="famille", clients=[{"address": "all"}])


def test_access_list_in_use_cannot_be_deleted(npm, fake):
    npm.save_list(None, {"name": "Maison", "clients": [{"address": "10.0.0.0/24", "directive": "allow"}]})
    ident = npm.lists[0]["id"]
    host_id = npm.create("jelly.maison.lan", {**GOOD, "access_list_id": ident})
    assert fake.hosts[host_id]["access_list_id"] == ident
    with pytest.raises(ConfError, match="jelly.maison.lan"):
        npm.drop_list(ident)
    npm.update(host_id, {**GOOD, "port": 1})                         # sans liste précisée : la protection reste
    assert fake.hosts[host_id]["access_list_id"] == ident
    npm.update(host_id, {**GOOD, "access_list_id": 0})
    npm.drop_list(ident)
    assert fake.lists == {} and npm.lists == []


def test_account_without_access_lists(npm, fake):
    fake.lists = None
    npm.refresh()
    assert npm.lists is None and npm.error == "" and npm.hosts == []
    with pytest.raises(ConfError, match="Access Lists"):
        npm.save_list(None, {"name": "x", "clients": [{"address": "all"}]})


def test_bad_fields(npm):
    for change in ({"port": "x"}, {"port": 70000}, {"host": "a;b"}, {"scheme": "ftp"}):
        with pytest.raises(ConfError):
            npm.create("x.maison.lan", {**GOOD, **change})


# -- services : DNS et NPM ensemble, par l'API de HomeNetwork ------------------------

CONF = """domain=maison.lan
dhcp-range=10.0.0.100,10.0.0.150,255.255.255.0,1h
host-record=reverse.maison.lan,10.0.0.80
host-record=nas.maison.lan,10.0.0.5
cname=stock.maison.lan,nas.maison.lan
cname=photo.maison.lan,reverse.maison.lan
host-record=photo.ip.maison.lan,10.0.0.5
cname=seul.maison.lan,reverse.maison.lan
host-record=seul.ip.maison.lan,10.0.0.7
"""


@pytest.fixture
def web(tmp_path, fake):
    (tmp_path / "dnsmasq.conf").write_text(CONF + f"dhcp-leasefile={tmp_path}/leases\n")
    (tmp_path / "hosts").write_text("")
    (tmp_path / "leases").write_text("0 3c:22:fb:00:00:02 10.0.0.100 pc *\n")
    app = create_app({"dnsmasq_conf": str(tmp_path / "dnsmasq.conf"), "conf_dir": "", "hosts": str(tmp_path / "hosts"),
                      "state_dir": str(tmp_path / "state")})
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
    return call


FIRST = {"id": "1", "label": "NPM", "target": "reverse", "ip": "10.0.0.80"}


def link(web, fake):
    fake.hosts[1] = host(1, ["photo.maison.lan", "public.exemple.fr"], "photo.ip.maison.lan", 2283)
    fake.hosts[2] = host(2, ["oubli.maison.lan"], "10.0.0.5", 81)
    assert web("proxies", {**FIRST, "url": fake.url, "email": "a", "password": "bon"}) == (200, {"ok": True, "dns": False})


def test_address_sheet(web, fake):
    sheet = web("address/10.0.0.5")[1]
    assert [(r["name"], r["direct_of"]) for r in sheet["records"]] == [("nas.maison.lan", []), ("photo.ip.maison.lan", ["photo"]), ("stock.maison.lan", [])]
    assert [r["name"] for r in web("address/10.0.0.7")[1]["records"]] == ["seul.ip.maison.lan"]
    assert [(s["short"], s["warn"]) for s in sheet["services"]] == [("photo", [])]               # NPM non relié : aucun reproche
    assert web("address/10.0.0.100")[1]["device"]["name"] == "pc"
    assert web("address/10.0.0.33")[1]["device"] is None and web("address/nimporte")[0] == 400
    link(web, fake)
    found = {s["name"]: s for s in web("address/10.0.0.5")[1]["services"]}
    assert set(found) == {"photo.maison.lan", "public.exemple.fr", "oubli.maison.lan"}
    assert found["photo.maison.lan"]["warn"] == [] and found["public.exemple.fr"]["warn"] == []
    assert found["oubli.maison.lan"]["warn"] == ["Présent dans NPM, absent du DNS local."]
    assert "Aucun hôte dans NPM" in web("address/10.0.0.7")[1]["services"][0]["warn"][0]
    rows = {r["name"]: r for r in web("dns")[1]["records"]}
    assert rows["oubli.maison.lan"]["type"] == "NPM" and "public.exemple.fr" not in rows
    p = web("proxies")[1]["proxies"][0]
    assert (p["target"], p["ip"], p["cnames"], p["stale"], p["others"], p["certificates"][0]["id"]) == ("reverse.maison.lan", "10.0.0.80", 2, 0, [], 3)


def test_publish_move_and_remove(web, fake):
    link(web, fake)
    text = lambda: web.app.store.config().text(web.app.store.s["dnsmasq_conf"])  # noqa: E731
    assert web("services", {"proxy": "1", "name": "jelly", "ip": "10.0.0.5", "npm": GOOD})[1] == {"ok": True, "dns": True, "npm": True}
    assert "cname=jelly.maison.lan,reverse.maison.lan" in text() and "host-record=jelly.ip.maison.lan,10.0.0.5" in text()
    ident = max(fake.hosts)
    web("services", {"proxy": "1", "name": "jelly.maison.lan", "ip": "10.0.0.9", "npm_id": ident, "npm": {**GOOD, "host": "10.0.0.9"}})
    assert "jelly.ip.maison.lan,10.0.0.9" in text() and "jelly.ip.maison.lan,10.0.0.5" not in text()
    assert fake.hosts[ident]["forward_host"] == "10.0.0.9"
    s = next(s for s in web("address/10.0.0.9")[1]["services"])
    assert s["pending"] and not s["warn"]
    web("services/delete", {"name": s["name"], "ids": [s["cname_id"], s["direct_id"]], "hosts": [{"proxy": "1", "id": ident}]})
    assert "jelly" not in text() and ident not in fake.hosts


def test_failure_on_one_side_leaves_both_untouched(web, fake):
    link(web, fake)
    assert web("services", {"proxy": "1", "name": "oubli", "ip": "10.0.0.5", "npm": GOOD})[0] == 400           # NPM refuse : pas de DNS
    assert web("state")[1]["pending"]["labels"] == []
    count = len(fake.hosts)
    assert web("services", {"proxy": "1", "name": "nas", "ip": "10.0.0.5", "npm": GOOD})[0] == 400             # DNS refuse : pas d'hôte
    assert len(fake.hosts) == count
    assert web("services", {"proxy": "1", "name": "photo", "ip": "10.0.0.5"})[0] == 400                        # déjà là, rien à faire


def test_name_outside_the_local_domain_never_reaches_the_dns(web, fake):
    link(web, fake)
    code, res = web("services", {"proxy": "1", "name": "public.exemple.fr", "ip": "10.0.0.5", "dns": False, "npm_id": 1, "npm": {**GOOD, "port": 99}})
    assert code == 200 and not res["dns"] and fake.hosts[1]["forward_port"] == 99
    assert web("state")[1]["pending"]["labels"] == []


def test_reader_sees_but_cannot_touch(web, fake):
    link(web, fake)
    reader = web.client("invite")
    assert len(reader("address/10.0.0.5")[1]["services"]) == 3
    assert not {"url", "email", "token"} & set(reader("proxies")[1]["proxies"][0])
    for path, data in (("services", {"name": "x", "ip": "10.0.0.5"}), ("services/delete", {}), ("proxies", FIRST), ("proxies/1/delete", {}),
                       ("proxies/1/move", {}), ("proxies/1/hosts/1/disable", {})):
        assert reader(path, data)[0] == 403


# -- accès direct : nom au choix, gardé ou non au retrait --------------------------

def publish(web, name, ip="10.0.0.5", **more):
    return web("services", {"proxy": "1", "name": name, "ip": ip, **more})


def test_direct_name_is_free(web):
    publish(web, "adguard", direct="adguard-lan", note="filtre")
    t = texts(web)
    assert "cname=adguard.maison.lan,reverse.maison.lan  # filtre ; direct access: adguard-lan" in t
    assert "host-record=adguard-lan.maison.lan,10.0.0.5  # filtre" in t and "adguard.ip" not in t
    s = found(web)["adguard"]
    assert (s["direct_name"], s["ip"], s["note"], bool(s["direct_id"])) == ("adguard-lan.maison.lan", "10.0.0.5", "filtre", True)
    publish(web, "cam", "10.0.0.6", direct="cam.ip")                  # nom par défaut : rien à noter
    assert "cname=cam.maison.lan,reverse.maison.lan\n" in texts(web) and "host-record=cam.ip.maison.lan,10.0.0.6\n" in texts(web)


def test_no_direct_access(web):
    assert publish(web, "muet", "", direct="")[0] == 200
    assert "cname=muet.maison.lan,reverse.maison.lan" in texts(web) and "muet.ip" not in texts(web)
    assert publish(web, "muet", "10.0.0.9", direct="muet.ip")[0] == 200            # ajouté plus tard
    assert "host-record=muet.ip.maison.lan,10.0.0.9" in texts(web)


def test_existing_name_can_be_shared(web):
    before = texts(web).count("host-record")
    publish(web, "un", direct="nas")
    publish(web, "deux", direct="nas")
    assert texts(web).count("host-record") == before                  # « nas » existe déjà, à la même adresse
    one = found(web)["un"]
    assert one["direct_shared"] == ["deux"] and one["ip"] == "10.0.0.5"
    assert next(r for r in web("address/10.0.0.5")[1]["records"] if r["name"] == "nas.maison.lan")["direct_of"] == ["deux", "un"]
    code, res = publish(web, "un", "10.0.0.6", direct="nas")          # « un » déménage, « deux » non
    assert code == 400 and "deux" in res["error"]
    publish(web, "un", "10.0.0.6", direct="un.ip")
    assert "host-record=nas.maison.lan,10.0.0.5" in texts(web) and "host-record=un.ip.maison.lan,10.0.0.6" in texts(web)
    assert "accès direct" not in next(x for x in texts(web).split("\n") if x.startswith("cname=un."))


def test_refused_direct_names(web):
    before = texts(web)
    for name, ip, why in (("x", "10.0.0.5", "autre nom que le service"), ("nas", "10.0.0.6", "existe déjà"), ("stock", "10.0.0.5", "CNAME"), ("a b", "10.0.0.5", "pas valide")):
        code, res = publish(web, "x", ip, direct=name)
        assert code == 400 and why in res["error"], res
    assert texts(web) == before


def test_renaming_the_direct_access(web):
    publish(web, "photo", direct="photo-lan")                         # « photo.ip » n'appartient qu'à ce service : il est remplacé
    t = texts(web)
    assert "photo.ip" not in t and "host-record=photo-lan.maison.lan,10.0.0.5" in t and "reverse.maison.lan  # direct access: photo-lan" in t
    publish(web, "photo", direct="nas")                               # « photo-lan » pourrait être une machine : il reste
    assert "photo-lan.maison.lan,10.0.0.5" in texts(web) and "# direct access: nas" in texts(web)
    publish(web, "seul", "10.0.0.7", direct="seul.ip")
    assert found(web)["seul"]["direct_name"] == "seul.ip.maison.lan"


def test_link_follows_a_record_renamed_in_the_dns(web):
    with open(web.app.store.s["dnsmasq_conf"], "a") as f:
        f.write("cname=a.maison.lan,b.maison.lan,reverse.maison.lan  # accès direct : nas\n")
    rows = {r["name"]: r for r in web("dns")[1]["records"]}
    web("dns", {"type": "A", "id": rows["nas.maison.lan"]["id"], "fields": {"name": "stockage", "ip": "10.0.0.5"}})
    assert "cname=a.maison.lan,b.maison.lan,reverse.maison.lan  # direct access: stockage" in texts(web)
    rows = {r["name"]: r for r in web("dns")[1]["records"]}
    web("dns", {"type": "A", "id": rows["photo.ip.maison.lan"]["id"], "fields": {"name": "photo2", "ip": "10.0.0.5"}})
    assert found(web)["photo"]["direct_name"] == "photo2.maison.lan" and found(web)["photo"]["direct_id"]


def test_removing_a_service_can_keep_its_direct_access(web):
    s = found(web)["photo"]
    web("services/delete", {"name": s["name"], "ids": [s["cname_id"]]})
    assert "cname=photo" not in texts(web) and "host-record=photo.ip.maison.lan,10.0.0.5" in texts(web)
    assert "photo" not in found(web)


def test_links_survive_a_new_proxy_name(web):
    publish(web, "adguard", direct="nas")
    web("proxies", {**FIRST, "target": "entree"})
    assert "cname=adguard.maison.lan,entree.maison.lan  # direct access: nas" in texts(web) and found(web)["adguard"]["direct_id"]


# -- paramètres d'un reverse proxy : tout ce qui pointe vers lui change d'un coup ---

def texts(web):
    return web.app.store.config().text(web.app.store.s["dnsmasq_conf"])


def proxy(web, ident="1"):
    return next(p for p in web("proxies")[1]["proxies"] if p["id"] == ident)


def test_rename_moves_every_cname(web):
    assert web("proxies", {**FIRST, "target": "entree"}) == (200, {"ok": True, "dns": True})
    t = texts(web)
    assert "cname=photo.maison.lan,entree.maison.lan" in t and "cname=seul.maison.lan,entree.maison.lan" in t
    assert "host-record=entree.maison.lan,10.0.0.80" in t and "reverse" not in t
    assert "cname=stock.maison.lan,nas.maison.lan" in t                # un alias ordinaire n'est pas concerné
    assert web("state")[1]["pending"]["labels"] == ["Reverse proxy entree.maison.lan : 2 enregistrements changés"]
    assert {s["short"] for s in web("proxies")[1]["services"]} == {"photo", "seul"}


def test_abandoned_rename_is_recognised_and_can_be_redone(web):
    web("proxies", {**FIRST, "target": "entree"})
    web("pending/discard", {})
    p, services = proxy(web), web("proxies")[1]["services"]
    assert (p["target"], p["ip"], p["stale"], p["services"]) == ("entree.maison.lan", "", 2, 2)
    assert "ancien nom" in services[0]["warn"][0]
    web("proxies", {**FIRST, "target": "entree"})
    assert proxy(web)["stale"] == 0 and "cname=photo.maison.lan,entree.maison.lan" in texts(web)
    web("pending/discard", {})
    web("proxies", FIRST)                                             # ou retour à l'ancien nom : plus rien à changer
    assert proxy(web)["stale"] == 0 and web("state")[1]["pending"]["labels"] == []


def test_new_address_and_the_records_that_follow(web):
    path = web.app.store.s["dnsmasq_conf"]
    with open(path, "a") as f:
        f.write("host-record=npm.maison.lan,10.0.0.80\naddress=/lab.lan/10.0.0.80\n")
    assert proxy(web)["others"] == ["npm.maison.lan", "lab.lan"]
    web("proxies", {**FIRST, "ip": "10.0.0.81", "follow": False})
    assert "reverse.maison.lan,10.0.0.81" in texts(web) and "npm.maison.lan,10.0.0.80" in texts(web) and "/lab.lan/10.0.0.80" in texts(web)
    web("pending/discard", {})
    web("proxies", {**FIRST, "ip": "10.0.0.81", "follow": True})
    assert "10.0.0.80" not in texts(web) and texts(web).count("10.0.0.81") == 3


def test_rename_to_a_machine_that_already_has_a_name(web):
    web("dns", {"type": "A", "fields": {"name": "reverse2", "ip": "10.0.0.82"}})
    web("proxies", {**FIRST, "target": "reverse2"})                   # adresse laissée telle quelle : celle de reverse2 l'emporte
    t = texts(web)
    assert "host-record=reverse2.maison.lan,10.0.0.82" in t and "host-record=reverse.maison.lan,10.0.0.80" in t
    assert "cname=photo.maison.lan,reverse2.maison.lan" in t and proxy(web)["ip"] == "10.0.0.82"
    web("pending/discard", {})
    web("dns", {"type": "A", "fields": {"name": "reverse3", "ip": "10.0.0.83"}})
    web("proxies", {**FIRST, "target": "reverse3", "ip": "10.0.0.84"})      # nom existant et adresse neuve : reverse3 change, pas reverse
    assert "host-record=reverse3.maison.lan,10.0.0.84" in texts(web) and "host-record=reverse.maison.lan,10.0.0.80" in texts(web)


@pytest.mark.parametrize("line, args, expected", [
    ("host-record=reverse,reverse.lan,nas.lan,10.0.0.8", {"new": "entree.lan"}, ["host-record=entree.lan,reverse,nas.lan,10.0.0.8"]),
    ("host-record=reverse.lan,nas.lan,10.0.0.8,fd00::8,300  # x", {"ip": "10.0.0.9"},
     ["host-record=reverse.lan,10.0.0.9,fd00::8,300  # x", "host-record=nas.lan,10.0.0.8,fd00::8,300  # x"]),
    ("host-record=reverse.lan,nas.lan,10.0.0.8", {"ip": "10.0.0.9", "follow": True}, ["host-record=reverse.lan,nas.lan,10.0.0.9"]),
    ("cname=a.lan,b.lan,reverse.lan,60", {"new": "entree.lan"}, ["cname=a.lan,b.lan,entree.lan,60", "host-record=entree.lan,10.0.0.8"]),
    ("host-record=nas.lan,10.0.0.8", {}, ["host-record=nas.lan,10.0.0.8"]),
])
def test_retarget_lines(tmp_path, line, args, expected):
    (tmp_path / "c").write_text("domain=lan\n" + line + "\n")
    conf = C.Config(str(tmp_path / "c"), None, str(tmp_path / "hosts"))
    edits, _ = C.retarget(conf, str(tmp_path / "c"), ["reverse.lan"], args.get("new", "reverse.lan"), "10.0.0.8", args.get("ip", "10.0.0.8"), "",
                          args.get("follow", False))
    assert edits.texts().get(str(tmp_path / "c"), "domain=lan\n" + line + "\n").split("\n")[1:-1] == expected


def test_retarget_in_a_hosts_file(tmp_path):
    (tmp_path / "c").write_text("domain=lan\nexpand-hosts\n")
    (tmp_path / "hosts").write_text("10.0.0.8 reverse.lan reverse autre\n")
    conf = C.Config(str(tmp_path / "c"), None, str(tmp_path / "hosts"))
    change = lambda *a: C.retarget(conf, str(tmp_path / "c"), ["reverse.lan"], *a)[0].texts()  # noqa: E731
    assert change("reverse.lan", "10.0.0.8", "10.0.0.9", "", False) == {str(tmp_path / "hosts"): "10.0.0.9 reverse.lan reverse\n10.0.0.8 autre\n"}
    assert change("entree.lan", "10.0.0.8", "10.0.0.8", "", False) == {str(tmp_path / "hosts"): "10.0.0.8 entree.lan autre\n"}


def test_bad_settings(web, fake):
    for change in ({"label": ""}, {"target": "a b"}, {"target": "photo"}, {"ip": "x"}, {"url": fake.url}):
        before = texts(web)
        code, res = web("proxies", {**FIRST, **change})
        assert texts(web) == before and code == 400, (change, res)
    assert "adresse IP" in web("proxies", {"label": "Neuf", "target": "neuf"})[1]["error"]
    assert web("proxies", {"label": "Neuf", "target": "neuf", "ip": "10.0.0.83", "url": fake.url, "email": "a", "password": "faux"})[0] == 400
    assert len(web("proxies")[1]["proxies"]) == 1 and "neuf" not in texts(web)      # rien d'à moitié créé


# -- adresse hors DHCP où plus rien ne répond : ce qui part avec elle ----------------

def silence(web, *up):
    """Un passage de la vérification, où seules ces adresses répondent."""
    see = web.app.presence
    see.record(see.targets(web.app.store.config()), {f"10.0.0.{n}": 1.0 for n in up}, time.time())


def rest(web, n):
    """(machine au carnet, noms, services, ce qui reste)."""
    x = web(f"address/10.0.0.{n}")[1]["leftovers"]
    return x and (x["device"], [r["name"].removesuffix(".maison.lan") for r in x["names"]], [s["short"] for s in x["services"]], [r.removesuffix(".maison.lan") for r in x["kept"]])


def test_dead_address_with_services(web, fake, monkeypatch):
    link(web, fake)
    web.app.presence.last = 0
    assert rest(web, 5) is None                                       # rien n'a encore été vérifié
    silence(web, 80)
    assert rest(web, 5) == (False, ["nas", "stock"], ["oubli", "photo", "public.exemple.fr"], [])
    assert rest(web, 7) == (False, [], ["seul"], []) and rest(web, 33) is None and rest(web, 100) is None                          # .33 est libre, .100 a un bail
    silence(web)
    assert rest(web, 80) is None and web("address/forget", {"ip": "10.0.0.80"})[0] == 400                                          # le reverse proxy, même muet
    assert web.client("invite")("address/10.0.0.5")[1]["leftovers"] is None and web.client("invite")("address/forget", {"ip": "10.0.0.5"})[0] == 403
    # Les noms seuls : les services et leurs accès directs restent, et peuvent partir ensuite.
    assert web("address/forget", {"ip": "10.0.0.5", "names": ["nas.maison.lan", "stock.maison.lan", "photo.ip.maison.lan"]}) == (200, {"ok": True})
    t = texts(web)
    assert "nas.maison.lan" not in t and "stock" not in t and "cname=photo.maison.lan" in t and "photo.ip.maison.lan" in t and set(fake.hosts) == {1, 2}
    assert rest(web, 5) == (False, [], ["oubli", "photo", "public.exemple.fr"], [])
    # NPM ne répond pas : rien ne change.
    npm, every = web.app.proxies.items[0], {"ip": "10.0.0.5", "services": ["oubli.maison.lan", "photo.maison.lan", "public.exemple.fr"]}

    def broken(*a):
        raise ConfError("NPM ne répond pas.")
    with monkeypatch.context() as m:
        m.setattr(npm, "_write", broken)
        assert web("address/forget", every) == (400, {"error": "NPM ne répond pas.", "log": ""}) and texts(web) == t and set(fake.hosts) == {1, 2}
    silence(web, 5)
    assert rest(web, 5) is None and "répond de nouveau" in web("address/forget", every)[1]["error"] and set(fake.hosts) == {1, 2}
    silence(web)
    assert web("address/forget", every)[0] == 200 and not fake.hosts and "photo" not in texts(web) and "seul.ip" in texts(web)
    assert rest(web, 5) is None and web("address/forget", every)[0] == 400
    # Sans hôte dans NPM, seul le DNS est à nettoyer.
    assert web("address/forget", {"ip": "10.0.0.7", "services": ["seul.maison.lan"]})[0] == 200 and "seul" not in texts(web)
    assert web("address/forget", {"ip": "10.0.0.7"})[0] == 400 and web("address/forget", {})[0] == 400 and web("address/forget", {"ip": "10.0.0.5", "names": 3})[0] == 400


def test_dead_address_keeps_what_lives_elsewhere(web, fake):
    with open(web.app.store.s["dnsmasq_conf"], "a") as f:
        f.write("cname=jeedom.maison.lan,reverse.maison.lan\nhost-record=jeedom.ip.maison.lan,10.0.0.6\n"                          # NPM l'envoie vers .9 : le service vit
                "host-record=double.maison.lan,10.0.0.40\nhost-record=double.maison.lan,10.0.0.41\ncname=suit.maison.lan,double.maison.lan\n"
                "host-record=vieux.maison.lan,10.0.0.42\ncname=un.maison.lan,vieux.maison.lan\ncname=deux.maison.lan,un.maison.lan\n"
                "host-record=ancien.maison.lan,10.0.0.43\ncname=reste.maison.lan,ancien.maison.lan\n"
                "host-record=vm.maison.lan,10.0.0.44,fd00::44\n")
    link(web, fake)
    web.app.proxies.items[0].saved["was"] = ["ancien"]                # l'ancien reverse proxy, éteint : « reste » passe encore par lui
    fake.hosts[3] = host(3, ["jeedom.maison.lan"], "10.0.0.9", 80)
    web.app.proxies.items[0].refresh()
    silence(web, 80, 9)
    assert rest(web, 6) == (False, ["jeedom.ip"], [], []) and rest(web, 40) == (False, ["double"], [], ["suit"])
    assert rest(web, 42) == (False, ["vieux", "un", "deux"], [], []) and rest(web, 43) is None and rest(web, 44) == (False, ["vm"], [], [])
    for n in (6, 40, 42, 44):
        assert web("address/forget", {"ip": f"10.0.0.{n}", "names": [r["name"] for r in web(f"address/10.0.0.{n}")[1]["leftovers"]["names"]]})[0] == 200
    t = texts(web)
    assert "cname=jeedom.maison.lan,reverse.maison.lan" in t and "jeedom.ip" not in t and 3 in fake.hosts
    assert "double.maison.lan,10.0.0.41" in t and "10.0.0.40" not in t and "cname=suit" in t and "vieux" not in t and "=un." not in t and "=deux." not in t and "vm." not in t


# -- plusieurs NPM ----------------------------------------------------------------

@pytest.fixture
def two(web, fake, fake2):
    link(web, fake)
    assert web("proxies", {"label": "Garage", "target": "reverse2", "ip": "10.0.0.81", "url": fake2.url, "email": "a", "password": "bon"})[0] == 200
    return web


def found(web):
    return {s["short"]: s for s in web("proxies")[1]["services"]}


def test_each_service_belongs_to_its_proxy(two, fake2):
    assert "host-record=reverse2.maison.lan,10.0.0.81" in texts(two)
    two("services", {"proxy": "2", "name": "cam", "ip": "10.0.0.9", "npm": GOOD})
    assert "cname=cam.maison.lan,reverse2.maison.lan" in texts(two) and len(fake2.hosts) == 1
    assert (found(two)["cam"]["label"], found(two)["photo"]["label"]) == ("Garage", "NPM")
    assert two("proxies", {"label": "X", "target": "reverse2"})[0] == 400                        # un nom, un seul proxy


def test_move_everything_at_once(two, fake, fake2):
    code, res = two("proxies/1/move", {"to": "2", "copy": True, "names": ["photo.maison.lan", "seul.maison.lan"]})
    assert code == 200 and res == {"moved": 2, "copied": 1, "skipped": []}
    t = texts(two)
    assert "cname=photo.maison.lan,reverse2.maison.lan" in t and "cname=seul.maison.lan,reverse2.maison.lan" in t
    copy = next(iter(fake2.hosts.values()))
    assert copy["domain_names"] == ["photo.maison.lan"] and copy["advanced_config"] == "# à moi"  # l'autre nom de l'hôte reste où il est
    assert fake.hosts[1]["domain_names"] == ["photo.maison.lan", "public.exemple.fr"]             # l'ancien NPM n'est pas touché
    photo = found(two)["photo"]
    assert photo["label"] == "Garage" and [x["label"] for x in photo["extra"]] == ["NPM"] and photo["warn"] == []
    two("services/delete", {"name": "photo.maison.lan", "hosts": [{"proxy": "1", "id": 1}]})
    assert fake.hosts[1]["domain_names"] == ["public.exemple.fr"] and found(two)["photo"]["extra"] == []


@pytest.mark.parametrize("change, why", [
    ({"access_list_id": 4}, "créez-en une du même nom"),
    ({"access_list_id": 9}, "pas le droit de voir"),
    ({"locations": [{"path": "/a", "forward_scheme": "http", "forward_host": "x", "forward_port": 1, "access_list_id": 4}]}, "« Famille »"),
    ({"certificate_id": 9}, "aucun certificat"),
    ({"forward_host": "immich"}, "que seul"),
])
def test_what_cannot_be_copied_stays_put(two, fake, fake2, change, why):
    fake2.certs = []
    fake.lists[4] = {"id": 4, "name": "Famille", "satisfy_any": False, "pass_auth": False, "items": [{"username": "moi", "password": "x"}], "clients": []}
    fake.hosts[1].update(change)
    two.app.proxies.get("1").refresh()
    res = two("proxies/1/move", {"to": "2", "copy": True, "names": ["photo.maison.lan", "seul.maison.lan"]})[1]
    assert [x["name"] for x in res["skipped"]] == ["photo.maison.lan"] and why in res["skipped"][0]["why"]
    assert res["moved"] == 1 and "cname=photo.maison.lan,reverse.maison.lan" in texts(two) and fake2.hosts == {}


@pytest.mark.parametrize("there", [True, False])
def test_protection_follows_the_service(two, fake, fake2, there):
    rules = {"satisfy_any": False, "pass_auth": False, "clients": [{"address": "10.0.0.0/24", "directive": "allow"}]}
    fake.lists[4] = {"id": 4, "name": "Maison", "items": [], **rules}
    if there:                                                         # une liste du même nom existe déjà en face : on la prend
        fake2.lists[8] = {"id": 8, "name": "maison", "items": [{"username": "a", "password": "b"}], **rules}
    fake.hosts[1]["access_list_id"] = 4
    two.app.proxies.get("1").refresh()
    res = two("proxies/1/move", {"to": "2", "copy": True, "names": ["photo.maison.lan"]})[1]
    copy, = fake2.hosts.values()
    assert res["copied"] == 1 and len(fake2.lists) == 1 and copy["access_list_id"] in fake2.lists
    assert fake2.lists[copy["access_list_id"]]["clients"] == rules["clients"]


def test_move_when_the_other_npm_is_down(two, fake2):
    fake2.shutdown()
    fake2.server_close()
    before = texts(two)
    assert two("proxies/1/move", {"to": "2", "copy": True, "names": ["photo.maison.lan"]})[0] == 400
    assert texts(two) == before


def test_forget_a_proxy(two):
    before = texts(two)
    assert two("proxies/2/delete", {})[0] == 200
    assert texts(two) == before and [p["label"] for p in two("proxies")[1]["proxies"]] == ["NPM"]
