"""Page d'accueil : tuiles, personnalisation et recherche d'icônes, face à un faux site."""
import base64
import http.server
import json
import os
import sys
import socket
import threading
import time

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from homenetwork import dashboard as B  # noqa: E402
from homenetwork.conf import ConfError  # noqa: E402
from homenetwork.web import create_app  # noqa: E402

PNG = b"\x89PNG\r\n\x1a\n" + b"0" * 20
SVG = b'<svg xmlns="http://www.w3.org/2000/svg"><script>alert(1)</script></svg>'


def service(name, ip="10.0.0.5", port=80, scheme="http", cert=3, enabled=True):
    return {"name": f"{name}.maison.lan", "short": name, "ip": ip, "npm": {"enabled": enabled, "certificate_id": cert, "scheme": scheme, "host": ip, "port": port}}


@pytest.fixture
def board(tmp_path):
    return B.Dashboard(str(tmp_path))


@pytest.fixture
def site():
    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            code, data = self.server.pages.get(self.path, (404, b""))
            self.send_response(code)
            if code == 302:
                self.send_header("Location", data.decode())
                data = b""
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def log_message(self, *a):
            pass
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    srv.pages, srv.url = {}, f"http://127.0.0.1:{srv.server_port}"
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield srv
    srv.shutdown()


def test_tiles_come_from_npm(board):
    services = [service("photo", port=2283), service("off", enabled=False), service("nas", "10.0.0.6", 443, "https", 0), {**service("x"), "npm": None}]
    shown, hidden = board.tiles(services)
    assert [(t["title"], t["proxy"], t["direct"], t["first"], t["quiet"]) for t in shown] == [
        ("nas", "http://nas.maison.lan", "https://10.0.0.6:443", "proxy", False),
        ("photo", "https://photo.maison.lan", "http://10.0.0.5:2283", "proxy", False)] and hidden == []


def test_customise_and_reload(board, tmp_path):
    services = [service("a"), service("b"), service("c")]
    names = {s["name"] for s in services}
    board.edit("b.maison.lan", {"title": " Mes  photos ", "direct": True}, names)
    mine = board.edit("", {"title": "Box", "url": "192.168.1.1"}, names)
    board.reorder([mine, "c.maison.lan"])
    board.hide("a.maison.lan")
    again = B.Dashboard(str(tmp_path))
    shown, hidden = again.tiles([*services, service("neuf")])         # un nouveau service arrive à la fin, tout seul
    assert [t["title"] for t in shown] == ["Box", "c", "Mes photos", "neuf"] and [t["title"] for t in hidden] == ["a"]
    assert shown[0]["direct"] == "http://192.168.1.1" and shown[2]["first"] == "direct"
    again.show("a.maison.lan")
    again.hide(mine)
    assert {t["title"] for t in again.tiles(services)[0]} == {"a", "c", "Mes photos"}
    for bad in ("javascript:alert(1)", "file:///etc/passwd", "", "http://", "http://a b", "http://x:port"):
        with pytest.raises(ConfError):
            again.edit("", {"url": bad}, names)
    with pytest.raises(ConfError):
        again.edit("perdu", {"url": "http://x"}, names)


@pytest.mark.parametrize("title, name, slug", [
    ("Immich", "photo", "immich"), ("TrueNAS", "adminnas", "truenas"), ("pve - Proxmox Virtual Environment", "proxmox", "proxmox"),
    ("pbs - Proxmox Backup Server", "pbs", "proxmox-backup-server"), ("", "pbs", "proxmox-backup-server"), ("Zigbee2MQTT", "zigbee", "zigbee2mqtt"),
    ("n8n.io - Workflow Automation", "n8n", "n8n"), ("Login", "adguard", "adguard-home"), ("Frigate", "frigate", "frigate"), ("", "jeedom", "jeedom"), ("Bonjour", "wol", "")])
def test_recognise(title, name, slug):
    assert B.recognise(title, name)[1] == slug


def test_icon_of_the_site(site, monkeypatch):
    def offline(slug):
        raise OSError
    monkeypatch.setattr(B, "from_library", offline)
    site.pages = {"/": (302, b"/login"), "/login": (200, b'<title>Immich</title><link rel="icon" sizes="16x16" href="petite.png"><link rel="apple-touch-icon" sizes="180x180" href="/grande.png">'),
                  "/petite.png": (200, b"\x89PNG\r\n\x1a\npetite"), "/grande.png": (200, PNG)}
    assert B.Dashboard.look(site.url, "photo") == (PNG, "Immich")
    site.pages["/grande.png"] = (200, b"<html>connectez-vous</html>")        # annoncée comme image, mais n'en est pas une
    assert B.Dashboard.look(site.url, "photo")[0].endswith(b"petite")
    monkeypatch.setattr(B, "from_library", lambda slug: SVG)
    assert B.Dashboard.look(site.url, "photo")[0] == SVG
    site.pages = {}
    assert B.Dashboard.look(site.url, "wol") == (b"", "") and B.Dashboard.look("http://127.0.0.1:1", "wol") == (b"", "")


def test_search_keeps_the_chosen_icon(board, site, monkeypatch):
    site.pages = {"/": (200, b""), "/favicon.ico": (200, PNG)}
    ident = board.edit("", {"title": "Box", "url": site.url}, set())
    board.search(board.tiles([])[0])
    for _ in range(100):
        if not board.working:
            break
        time.sleep(0.05)
    assert board.icon(ident) == (PNG, "image/png") and board.tiles([])[0][0]["icon"].startswith("/api/dashboard/icon/perso-1?v=")
    with pytest.raises(ConfError):
        board.choose(ident, {"image": "data:image/png;base64," + base64.b64encode(b"<html>").decode()})
    with pytest.raises(ConfError):
        board.choose(ident, {"slug": "../../x"})
    board.choose(ident, {"image": "data:image/svg+xml;base64," + base64.b64encode(SVG).decode()})
    board.edit(ident, {"title": "Box", "url": "http://ailleurs"}, set())
    assert board.icon(ident) == (SVG, "image/svg+xml")
    board.choose(ident, {})
    assert board.tiles([])[0][0]["icon"] == ""


def test_api(tmp_path, site):
    (tmp_path / "c").write_text("domain=maison.lan\n")
    (tmp_path / "hosts").write_text("")
    app = create_app({"dnsmasq_conf": str(tmp_path / "c"), "conf_dir": "", "hosts": str(tmp_path / "hosts"), "state_dir": str(tmp_path / "state")})
    app.dashboard.enable(True)
    head = {"X-Requested-With": "homenetwork"}
    app.users.create("admin", "motdepasse-essai", "admin")
    app.users.create("invite", "motdepasse-essai", "lecture")
    web, reader = app.test_client(), app.test_client()
    assert web.get("/api/dashboard").get_json()["tiles"] == []
    for c, name in ((web, "admin"), (reader, "invite")):
        c.post("/api/login", json={"user": name, "password": "motdepasse-essai"}, headers=head)
    icon = {"image": "data:;base64," + base64.b64encode(SVG).decode()}
    res = web.post("/api/dashboard/tile", json={"title": "Box", "url": site.url, "icon": icon}, headers=head).get_json()
    tile = reader.get("/api/dashboard").get_json()["tiles"][0]
    assert res["id"] == tile["id"]
    shown = reader.get(tile["icon"])
    # Ouverte seule, une image SVG ne doit pas pouvoir exécuter de script avec la session de l'administrateur.
    assert shown.data == SVG and "sandbox" in shown.headers["Content-Security-Policy"] and "script-src" not in shown.headers["Content-Security-Policy"]
    assert "X-Icon" not in shown.headers and web.get("/api/dashboard/icon/rien").status_code == 404
    for path in ("tile", "hide", "show", "order"):
        assert reader.post("/api/dashboard/" + path, json={}, headers=head).status_code == 403
    assert web.post("/api/proxies/1/refresh", json={}, headers=head).status_code == 400


def test_without_account(tmp_path, monkeypatch):
    """Sans se connecter : l'accueil en lecture, et rien d'autre."""
    (tmp_path / "c").write_text("domain=maison.lan\n")
    (tmp_path / "hosts").write_text("")
    app = create_app({"dnsmasq_conf": str(tmp_path / "c"), "conf_dir": "", "hosts": str(tmp_path / "hosts"), "state_dir": str(tmp_path / "state")})
    app.dashboard.enable(True)
    monkeypatch.setattr("homenetwork.web.S.build", lambda *a: [service("photo"), service("nas"), service("secret")])
    board, names = app.dashboard, {f"{n}.maison.lan" for n in ("photo", "nas", "secret")}
    board.search = lambda tiles: None
    board.edit("nas.maison.lan", {"direct": True}, names)
    board.choose("secret.maison.lan", {"image": "data:;base64," + base64.b64encode(PNG).decode()})
    board.hide("secret.maison.lan")
    guest = app.test_client()
    page = guest.get("/api/dashboard")
    assert [(t["title"], t["proxy"], t["direct"]) for t in page.get_json()["tiles"]] == [("nas", "", "http://10.0.0.5:80"), ("photo", "https://photo.maison.lan", "")]
    assert "secret" not in page.text and guest.get("/api/dashboard/icon/secret.maison.lan").status_code == 404
    head = {"X-Requested-With": "homenetwork"}
    for rule in app.url_map.iter_rules():                # y compris les routes ajoutées plus tard
        path = str(rule).replace("<path:ident>", "x").replace("<int:", "<").replace("<", "").replace(">", "")
        if not path.startswith("/api/") or path in ("/api/login", "/api/health", "/api/import/result"):
            continue
        if "GET" in rule.methods and path != "/api/dashboard" and not path.startswith("/api/dashboard/icon/"):
            assert guest.get(path).status_code == 401, path
        if "POST" in rule.methods:
            assert guest.post(path, json={}, headers=head).status_code == 401, path
    # Le compte rendu d'un import se lit sans compte, puisque l'import les remplace, mais il faut son numéro.
    os.makedirs(app.imports.folder)
    with open(os.path.join(app.imports.folder, "resultat.json"), "w") as f:
        f.write('{"id": "abc", "ok": true}')
    assert [guest.get("/api/import/result" + q).get_json()["result"] for q in ("", "?id=", "?id=ab", "?id=é")] == [None] * 4


def test_pages(board, tmp_path):
    services = [service(n, f"10.0.0.{i}") for i, n in enumerate(("nas", "photo", "proxmox", "vieux"), 5)]
    names = {s["name"] for s in services}

    def look(b):
        """{titre de page: titres des tuiles}, « photo » et « vieux » étant en panne."""
        shown = b.tiles(services)[0]
        for t in shown:
            t["state"] = "down" if t["name"] in ("photo", "vieux") else "up"
        title = {t["id"]: t["title"] for t in shown}
        return {p["title"]: [title[i] for i in p["tiles"]] for p in b.layout(shown)}
    assert look(board) == {"Services": ["nas", "photo", "proxmox", "vieux"], "En panne": ["photo", "vieux"]}
    # Retirée de la page de base : elle n'est plus nulle part, sauf si une autre page l'a choisie.
    board.hide("vieux.maison.lan")
    assert look(board) == {"Services": ["nas", "photo", "proxmox"], "En panne": ["photo"]}
    mine = board.save_page("", {"title": " À  surveiller ", "rule": "pick", "ids": ["vieux.maison.lan", "nas.maison.lan", "parti.maison.lan"], "place": 0})
    board.save_page("", {"title": "Hyperviseurs", "rule": "text", "words": ["PROX", " 10.0.0.6", ""]})
    again = B.Dashboard(str(tmp_path))
    assert look(again) == {"À surveiller": ["vieux", "nas"], "Services": ["nas", "photo", "proxmox"], "En panne": ["photo", "vieux"], "Hyperviseurs": ["photo", "proxmox"]}
    assert [p["id"] for p in again.pages] == [mine, "services", "panne", "page-2"] and again.tiles(services)[1] == []
    again.reorder(["nas.maison.lan", "vieux.maison.lan"], mine)
    again.reorder(["proxmox.maison.lan"])
    assert look(again)["À surveiller"] == ["nas", "vieux"] and look(again)["Services"][0] == "proxmox"
    assert again._page(mine)["ids"][-1] == "parti.maison.lan"          # absente pour l'instant, pas oubliée
    again.pick(mine, "nas.maison.lan", False)
    own = again.edit("", {"title": "Box", "url": "http://10.0.0.1"}, names)
    again.pick(mine, own, True)
    assert look(again)["À surveiller"] == ["vieux", "Box"]
    again.hide(own)                                                    # tuile ajoutée à la main : supprimée partout
    assert look(again)["À surveiller"] == ["vieux"]
    again.save_page("services", {"title": "Tout", "rule": "down"})     # la page de base garde sa règle
    assert again._page("services") == {"id": "services", "title": "Tout", "rule": "all"}
    again.delete_page(mine)
    assert "vieux" not in str(look(again))
    for call in (lambda: again.delete_page("services"), lambda: again.delete_page("rien"), lambda: again.reorder([], "panne"), lambda: again.pick("panne", "x", True),
                 lambda: again.save_page("", {"title": "", "rule": "pick"}), lambda: again.save_page("", {"title": "x", "rule": "all"}), lambda: again.save_page("", {"title": "x", "rule": "text", "words": [" "]})):
        with pytest.raises(ConfError):
            call()


def test_ssh_from_a_tile(tmp_path, monkeypatch):
    """Le terminal s'ouvre sur la machine qui fait tourner le service, et seulement pour un administrateur."""
    (tmp_path / "c").write_text("domain=maison.lan\nhost-record=n8n.ip.maison.lan,10.0.0.5\nhost-record=wol.ip.maison.lan,10.0.0.5\nhost-record=seul.maison.lan,10.0.0.9\n")
    (tmp_path / "hosts").write_text("")
    app = create_app({"dnsmasq_conf": str(tmp_path / "c"), "conf_dir": "", "hosts": str(tmp_path / "hosts"), "state_dir": str(tmp_path / "state")})
    app.dashboard.enable(True)
    monkeypatch.setattr("homenetwork.web.S.build", lambda *a: [{**service(n, ip), "direct_name": f"{n}.ip.maison.lan"} for n, ip in (("n8n", "10.0.0.5"), ("wol", "10.0.0.5"), ("nas", "10.0.0.6"))])
    app.dashboard.search = lambda tiles: None
    head, clients = {"X-Requested-With": "homenetwork"}, {}
    for name, role in (("admin", "admin"), ("invite", "lecture")):
        app.users.create(name, "motdepasse-essai", role)
        clients[name] = app.test_client()
        clients[name].post("/api/login", json={"user": name, "password": "motdepasse-essai"}, headers=head)
    admin = clients["admin"]

    def post(action, **data):
        return admin.post("/api/ssh/" + action, json=data, headers=head)
    assert post("save", hosts=["n8n.ip.maison.lan", "wol.ip.maison.lan"], login="new", user="marie", password="secret").status_code == 200
    page = admin.get("/api/ssh").get_json()
    assert "secret" not in str(page) and [x["ip"] for x in page["machines"]] == ["10.0.0.5"] * 2 and [x["host"] for x in page["free"]] == ["seul.maison.lan"]
    assert {t["name"]: t["ssh"] and t["ssh"]["host"] for t in admin.get("/api/dashboard").get_json()["tiles"]} == {"n8n": "n8n.ip.maison.lan", "wol": "wol.ip.maison.lan", "nas": None}
    for c in (clients["invite"], app.test_client()):
        assert "ssh" not in c.get("/api/dashboard").get_json()["tiles"][0] and c.get("/api/ssh").status_code in (401, 403)
    # Une machine inconnue du DNS est refusée, sans laisser d'identifiant derrière elle.
    assert post("save", hosts=["inconnu"], login="new", user="x").status_code == 400 and post("save", hosts=["seul.maison.lan"], login="new", user="x", port="abc").status_code == 400
    assert len(admin.get("/api/ssh").get_json()["logins"]) == 1


def test_size_of_a_tile(board, tmp_path):
    mine = board.edit("", {"title": "Box", "url": "http://10.0.0.1"}, set())
    page = board.save_page("", {"title": "Choix", "rule": "pick", "ids": [mine]})
    board.resize("services", mine, 3, "2")
    board.resize(page, mine, 1, 2)
    board.save_page(page, {"title": "Mieux", "rule": "pick", "ids": [mine]})              # la taille survit au réglage de la page
    again = B.Dashboard(str(tmp_path))
    assert [p.get("sizes") for p in again.pages if p["id"] in ("services", page)] == [{mine: [3, 2]}, {mine: [1, 2]}]
    again.resize("services", mine, 1, 1)
    assert again.pages[0]["sizes"] == {}
    for bad in (("services", mine, 0, 1), ("services", mine, 1, 99), ("panne", mine, 2, 2), ("rien", mine, 2, 2)):
        with pytest.raises(ConfError):
            again.resize(*bad)


def test_grid_and_switch(board, tmp_path):
    assert not board.enabled and not B.Dashboard(str(tmp_path)).enabled and set(board.grid.values()) == {0}         # une option, à activer
    board.enable(True)
    assert B.Dashboard(str(tmp_path)).enabled
    board.set_grid({"columns": "6", "rows": 3, "width": "", "height": 120})
    board.enable(False)
    again = B.Dashboard(str(tmp_path))
    assert not again.enabled and again.grid == {"columns": 6, "rows": 3, "width": 0, "height": 120}
    for bad in ({"columns": 99}, {"height": 5}, {"width": "large"}):
        with pytest.raises(ConfError):
            again.set_grid(bad)
    assert again.grid["columns"] == 6


def test_home_stays_on_after_the_update(tmp_path):
    """Avant la 2.5.0, l'accueil s'affichait d'office : celui qui s'en servait ne doit pas le perdre."""
    for name, path, content in (("range", "dashboard.json", {"order": ["photo"]}), ("vu", "icons/index.json", {"photo": {"type": "", "tried": 1}})):
        folder = tmp_path / name
        (folder / "icons").mkdir(parents=True)
        (folder / path).write_text(json.dumps(content))
        assert B.Dashboard(str(folder)).enabled, name
        (folder / "icons" / "index.json").unlink(missing_ok=True)
        assert B.Dashboard(str(folder)).enabled, name                     # le choix est écrit, il ne dépend plus de rien
    off = tmp_path / "eteint"
    off.mkdir()
    (off / "dashboard.json").write_text(json.dumps({"enabled": False}))
    assert not B.Dashboard(str(off)).enabled


def test_groups(board, tmp_path):
    services = [service(n) for n in ("nas", "photo", "proxmox", "vieux")]
    full = lambda *names: [f"{n}.maison.lan" for n in names]  # noqa: E731

    def look(b, page=0):
        shown = [{**t, "state": "up"} for t in b.tiles(services)[0]]
        p = b.layout(shown)[page]
        return [i.split(".")[0] for i in p["tiles"]], {i: (g["title"], g["named"], [x.split(".")[0] for x in g["tiles"]]) for i, g in p["groups"].items()}
    with pytest.raises(ConfError):
        board.save_group("services", "", {"title": " ", "named": True})
    a = board.save_group("services", "", {"title": " Mes  images ", "named": True, "ids": full("photo", "parti")})
    b = board.save_group("services", "", {"title": "", "named": False, "ids": ["groupe-1", *full("photo", "nas")]})     # prise à l'autre groupe ; un groupe n'en contient pas un autre
    again = B.Dashboard(str(tmp_path))
    assert (a, b) == ("groupe-1", "groupe-2") and look(again) == (["groupe-2", "groupe-1", "proxmox", "vieux"], {a: ("Mes images", True, []), b: ("Groupe", False, ["photo", "nas"])})
    # Ce que l'interface envoie après un déplacement
    again.reorder([*full("proxmox"), a, b, *full("nas", "vieux")], groups={a: full("photo"), b: [a]})
    assert look(again) == (["proxmox", a, b, "nas", "vieux"], {a: ("Mes images", True, ["photo"]), b: ("Groupe", False, [])})
    assert again.pages[0]["groups"][a]["ids"] == full("photo", "parti")                        # absente pour l'instant, pas oubliée
    again.reorder([a, b, *full("proxmox")])                                                    # une page ouverte avant la mise à jour n'envoie pas les groupes
    assert look(again)[1][a][2] == ["photo"]
    again.resize("services", a, 1, 1)
    assert again.pages[0]["sizes"] == {a: [1, 1]}                                              # pour un groupe, 1 × 1 n'est pas la taille ordinaire
    again.place("services", full("nas")[0], a)
    again.hide(full("photo")[0])
    assert look(again)[1][a][2] == ["nas"]
    again.show(full("photo")[0])
    assert look(again)[1][a][2] == ["photo", "nas"]                                            # remise, elle retrouve sa place
    again.save_page("services", {"title": "Tout"})
    again.delete_group("services", a)
    assert look(again) == (["photo", "nas", b, "proxmox", "vieux"], {b: ("Groupe", False, [])}) and "sizes" in again.pages[0] and not again.pages[0]["sizes"]

    mine = again.save_page("", {"title": "Choix", "rule": "pick", "ids": full("nas", "photo", "proxmox")})
    c = again.save_group(mine, "", {"title": "Deux", "named": True, "ids": full("photo", "vieux", "nas")})             # « vieux » n'est pas sur cette page
    assert c == "groupe-3" and look(again, 2) == ([c, "proxmox"], {c: ("Deux", True, ["photo", "nas"])})
    again.save_page(mine, {"title": "Choix", "rule": "pick", "ids": full("nas", "proxmox", "vieux")})
    assert look(again, 2) == ([c, "proxmox", "vieux"], {c: ("Deux", True, ["nas"])})
    again.pick(mine, full("nas")[0], False)
    own = again.edit("", {"title": "Box", "url": "http://10.0.0.1"}, set())
    again.pick(mine, own, True)
    again.only_there(own)
    again.place(mine, own, c)
    assert look(again, 2)[1][c][2] == ["perso-1"] and "perso-1" not in str(look(again))
    again.hide(own)
    assert look(again, 2)[1][c][2] == [] and own not in again.hidden
    for bad in (lambda: again.save_group("panne", "", {"title": "x"}), lambda: again.save_group(mine, "groupe-9", {"title": "x"}), lambda: again.delete_group(mine, b),
                lambda: again.place(mine, "x", "groupe-9"), lambda: again.save_group("rien", "", {"title": "x"})):
        with pytest.raises(ConfError):
            bad()
    again.save_page(mine, {"title": "Choix", "rule": "down"})
    assert look(again, 2)[1] == {}


def test_clock_and_link(board, tmp_path):
    clock = board.edit("", {"title": "Tokyo", "clock": {"show": "time", "hours": "13", "seconds": 1, "zone": "Asia/Tokyo", "autre": "x"}}, set())
    link = board.edit("", {"url": "https://exemple.fr", "plain": True}, set())
    shown = {t["id"]: t for t in B.Dashboard(str(tmp_path)).tiles([])[0]}
    assert shown[clock]["clock"] == {"show": "time", "hours": "24", "date": "complete", "seconds": True, "week": False, "zone": "Asia/Tokyo"}
    assert not shown[clock]["watched"] and not shown[link]["watched"] and shown[link]["direct"] == "https://exemple.fr"
    looked = []
    board.look = lambda url, name: (looked.append(url), (b"", ""))[1]
    board.search(board.tiles([])[0])
    for _ in range(100):
        if not board.working:
            break
        time.sleep(0.02)
    assert looked == ["https://exemple.fr"]                                                    # pas d'icône à chercher pour une horloge
    for zone in ("../etc/passwd", "Asia/Tokyo x", "<b>", "a" * 40):
        with pytest.raises(ConfError):
            board.edit("", {"clock": {"zone": zone}}, set())
    for ident, data in ((clock, {"url": "http://x"}), (link, {"clock": {}})):                  # une tuile ne change pas de nature
        with pytest.raises(ConfError):
            board.edit(ident, data, set())


def test_labels_and_colours(board, tmp_path):
    services = [service(n) for n in ("photo", "n8n")]
    names = {s["name"] for s in services}
    board.found = {"n8n.maison.lan": {"type": "", "product": "n8n", "tried": 1}}

    def look(b):
        return {t["name"]: (t["title"], t["sub"]) for t in b.tiles(services)[0]}
    assert look(board) == {"photo": ("photo", "photo.maison.lan"), "n8n": ("n8n", "n8n.maison.lan")}          # d'office, la ligne ne répète pas le titre
    board.set_grid({"columns": 5, "sub": "product", "top": "fqdn"})
    assert look(board) == {"photo": ("photo.maison.lan", "photo.maison.lan"), "n8n": ("n8n.maison.lan", "n8n")}    # produit inconnu : le nom complet
    board.set_grid({"columns": 5})                                                                              # une page ouverte avant la mise à jour ne les remet pas à zéro
    assert board.labels == {"top": "fqdn", "sub": "product"}
    board.edit("photo.maison.lan", {"product": " Immich ", "color": "#A1B2C3", "top": "product", "sub": "dns", "subtext": "perdu"}, names)
    again = B.Dashboard(str(tmp_path))
    assert look(again)["photo"] == ("Immich", "photo") and again.custom["photo.maison.lan"]["color"] == "#a1b2c3" and again.custom["photo.maison.lan"]["subtext"] == ""
    again.edit("photo.maison.lan", {"title": "Mes photos", "top": "fqdn", "sub": "text", "subtext": "Au grenier"}, names)
    t = next(t for t in again.tiles(services)[0] if t["name"] == "photo")
    assert (t["title"], t["sub"], t["renamed"], t["look"]["top"], t["color"]) == ("Mes photos", "Au grenier", True, "", "")
    again.edit("photo.maison.lan", {"title": "Mes photos", "sub": "none"}, names)
    assert look(again)["photo"] == ("Mes photos", "")
    again.edit("photo.maison.lan", {"direct": True, "sub": "auto"}, names)
    assert look(again)["photo"][1] == "10.0.0.5"                                                                # ouverte en direct : l'adresse qu'elle ouvre
    own = again.edit("", {"title": "Exemple", "url": "https://user:secret@Exemple.fr:443/x", "sub": "fqdn"}, names)
    assert look(again)["Exemple"] == ("Exemple", "exemple.fr") and own
    again.set_grid({"sub": "dns", "top": "dns"})
    again.edit(own, {"title": "Exemple", "url": "https://exemple.fr:8443"}, names)
    assert look(again)["Exemple"] == ("Exemple", "exemple.fr:8443")
    clock = again.edit("", {"clock": {}, "color": "bleu"}, names)
    assert again.custom[clock]["color"] == "bleu"
    group = again.save_group("services", "", {"title": "x", "color": "rose"})
    assert again.pages[0]["groups"][group]["color"] == "rose"
    for bad in ("red", "#12345", "#1234567", "url(x)", "#gggggg", "bleu;"):
        with pytest.raises(ConfError):
            again.edit("photo.maison.lan", {"color": bad}, names)
        with pytest.raises(ConfError):
            again.save_group("services", group, {"title": "x", "color": bad})


def test_product_from_the_rest_of_the_page(site, monkeypatch):
    """Certaines pages n'écrivent leur titre qu'avec un script."""
    monkeypatch.setattr(B, "from_library", lambda slug: PNG)
    for html, product in ((b"<title></title><noscript><p>To use Immich, you must enable JavaScript</p></noscript>", "Immich"), (b'<meta name="application-name" content="Jellyfin">', "Jellyfin"),
                          (b'<meta property="og:site_name" content="Grafana"><title>Accueil</title>', "Grafana"), (b"<p>Hebergement Proxmox</p>", "")):
        site.pages = {"/": (200, html)}
        assert B.Dashboard.look(site.url, "wol")[1] == product, html


def test_a_failed_icon_leaves_no_tile(tmp_path, monkeypatch):
    (tmp_path / "c").write_text("domain=maison.lan\n")
    (tmp_path / "hosts").write_text("")
    app = create_app({"dnsmasq_conf": str(tmp_path / "c"), "conf_dir": "", "hosts": str(tmp_path / "hosts"), "state_dir": str(tmp_path / "state")})
    app.users.create("admin", "motdepasse-essai", "admin")

    def offline(slug):
        raise OSError
    monkeypatch.setattr(B, "from_library", offline)
    c, head = app.test_client(), {"X-Requested-With": "homenetwork"}
    c.post("/api/login", json={"user": "admin", "password": "motdepasse-essai"}, headers=head)
    tile = {"title": "Box", "url": "http://10.0.0.1"}
    for _ in range(2):
        assert c.post("/api/dashboard/tile", json={**tile, "icon": {"slug": "nexiste-pas"}}, headers=head).status_code == 400
    assert app.dashboard.custom == {}
    ids = [c.post("/api/dashboard/tile", json=tile, headers=head).get_json()["id"] for _ in range(2)]
    c.post("/api/dashboard/hide", json={"id": ids[1]}, headers=head)
    again = B.Dashboard(str(tmp_path / "state"))
    assert again.edit("", tile, set()) not in ids                                              # un numéro ne sert qu'une fois


def test_a_port_that_does_not_speak_http(board, monkeypatch):
    """Une tuile peut viser un port qui n'est pas un site (SSH, base de données) : la recherche d'icône s'arrête là, sans recommencer à chaque affichage."""
    with socket.socket() as srv:
        srv.bind(("127.0.0.1", 0))
        srv.listen()
        calls = []

        def talk():
            while True:
                try:
                    c, _ = srv.accept()
                except OSError:
                    return
                calls.append(1)
                c.sendall(b"SSH-2.0-OpenSSH_9.9\r\n")
                c.close()
        threading.Thread(target=talk, daemon=True).start()
        url = f"http://127.0.0.1:{srv.getsockname()[1]}"
        assert B.Dashboard.look(url, "wol") == (b"", "")
        board.edit("", {"title": "wol", "url": url}, set())
        for full in (False, True):                         # puis avec un disque plein
            if full:
                board.found.clear()
                monkeypatch.setattr(B, "write_private", lambda *a: (_ for _ in ()).throw(OSError(28, "No space left on device")))
            board.search(board.tiles([])[0])
            for _ in range(200):
                if not board.working:
                    break
                time.sleep(0.05)
            assert board.found["perso-1"]["type"] == "" and time.time() - board.found["perso-1"]["tried"] < 30
            calls.clear()
            board.search(board.tiles([])[0])
            assert not board.working and not calls
