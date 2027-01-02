"""L'interface dans un vrai navigateur. Demande playwright et chromium ; sauté sinon."""
import http.server
import json
import os
import re
import shutil
import sys
import threading
import time

import pytest

playwright = pytest.importorskip("playwright.sync_api")
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from waitress.server import BaseWSGIServer, create_server  # noqa: E402

from homenetwork import address, backup, conf, dashboard, look, setup as guided, watch  # noqa: E402
from homenetwork.security import WAITRESS, limited_channel  # noqa: E402
from homenetwork.web import create_app  # noqa: E402
from test_shell import NEW, SECRET, account, real, server, sudoer  # noqa: E402,F401

pytestmark = pytest.mark.skipif(not shutil.which("dnsmasq"), reason="dnsmasq absent")
PAGES = ("accueil", "reseau", "dns", "proxy", "reglages", "fichiers", "service", "connexions", "historique", "comptes")


@pytest.fixture(scope="module")
def browser():
    with playwright.sync_playwright() as p:
        b = p.chromium.launch(args=["--no-sandbox"])
        yield b
        b.close()


@pytest.fixture
def web(tmp_path, browser, monkeypatch):
    """HomeNetwork en marche, avec trois services dont un en panne. web.page() ouvre un onglet ; aucune erreur JavaScript n'est tolérée."""
    class Site(http.server.BaseHTTPRequestHandler):
        got = []

        def do_GET(self):
            self.send_response(200)
            self.end_headers()

        def do_POST(self):
            Site.got.append(self.rfile.read(int(self.headers["Content-Length"])).decode())
            self.do_GET()

        def log_message(self, *a):
            pass

    def offline(*a, **k):
        raise OSError
    monkeypatch.setattr(dashboard, "from_library", offline)
    site = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Site)
    threading.Thread(target=site.serve_forever, daemon=True).start()
    (tmp_path / "c").write_text("domain=maison.lan\ndhcp-range=10.0.0.100,10.0.0.200,255.255.255.0,12h\nhost-record=reverse.maison.lan,10.0.0.80\nhost-record=vm.ip.maison.lan,127.0.0.1\n"
                                "dhcp-host=3c:22:fb:aa:00:20,10.0.0.20,pc-bureau\n" + "".join(f"cname={n}.maison.lan,reverse.maison.lan\n" for n in ("photo", "nas", "wol")))
    (tmp_path / "hosts").write_text("")
    ctl = tmp_path / "systemctl"
    ctl.write_text("#!/bin/sh\necho ActiveState=active\n")
    ctl.chmod(0o755)
    app = create_app({"dnsmasq_conf": str(tmp_path / "c"), "conf_dir": "", "hosts": str(tmp_path / "hosts"), "state_dir": str(tmp_path / "state"), "systemctl": str(ctl)})
    app.users.create("admin", "motdepasse-essai", "admin")
    app.users.create("invite", "motdepasse-essai", "lecture")
    app.dashboard.enable(True)
    app.rivals.search = lambda: []                                                            # pas de vraie demande DHCP à chaque essai
    npm = app.proxies.items[0]
    npm.hosts = [{"id": i, "domains": [f"{n}.maison.lan"], "scheme": "http", "host": "127.0.0.1", "port": port, "certificate_id": 0, "ssl_forced": False, "websocket": False,
                  "block_exploits": False, "enabled": True, "error": "", "access_list_id": 0, "paths": []} for i, (n, port) in enumerate((("photo", site.server_port), ("nas", site.server_port), ("wol", 9)), 1)]
    monkeypatch.setattr("homenetwork.watch.AGAIN", 0)
    monkeypatch.setattr(watch, "WAIT", .4)                                                    # le reverse proxy de l'essai n'existe pas : chez GitHub, douze secondes par test
    app.watch.step()
    monkeypatch.setattr(BaseWSGIServer, "channel_class", limited_channel(app.allowance))
    srv = create_server(app, host="127.0.0.1", port=0, **WAITRESS)
    threading.Thread(target=srv.run, daemon=True).start()

    class Web:
        url, got, errors, contexts = f"http://127.0.0.1:{srv.effective_port}/", Site.got, [], []
        hook = f"http://127.0.0.1:{site.server_port}/webhook/x"

        def listen(self, page):
            page.set_default_timeout(10000)
            page.on("pageerror", lambda e: self.errors.append(f"{e.message} {e.stack}"))

        def page(self, user="", **options):
            c = browser.new_context(viewport={"width": 1300, "height": 850}, **options) if "viewport" not in options else browser.new_context(**options)
            self.contexts.append(c)
            c.on("page", self.listen)
            page = c.new_page()
            page.goto(self.url)
            if user:
                page.click("text=Se connecter")
                self.login(page, user)
            return page

        @staticmethod
        def login(page, user):
            page.fill("input[name=user]", user)
            page.fill("input[name=password]", "motdepasse-essai")
            page.click("button.fort")
            page.wait_for_selector(".bandeau nav")
    w = Web()
    w.app, w.tmp = app, tmp_path
    Site.got.clear()
    yield w
    for c in w.contexts:
        c.close()
    srv.close()
    site.shutdown()
    assert w.errors == []


def titles(page):
    return page.locator(".tuile strong").all_inner_texts()


def champ(page, label, tag="input"):
    return page.locator("dialog").last.locator(f"label.champ:has-text(\"{label}\") {tag}").first


def personnaliser(page):
    page.click("#admin")
    page.click(".menu >> text=Personnaliser l'accueil")
    page.wait_for_selector(".rangement")


def valider(page):
    page.locator("dialog").last.locator("button[type=submit]").click()


def test_home_without_account(web):
    page = web.page()
    page.wait_for_selector(".tuile")
    assert titles(page) == ["nas", "photo", "wol"] and page.locator(".bandeau nav").count() == 0 and not page.locator("text=Personnaliser").is_visible()
    assert page.locator(".tuile .point.up").count() == 2 and page.locator(".tuile .point.down").count() == 1
    before = page.evaluate("document.documentElement.dataset.theme")
    page.locator(".etat button").last.click()
    assert page.evaluate("document.documentElement.dataset.theme") != before
    page.goto(web.url + "#dns")                       # toute autre page demande un compte, puis s'ouvre
    page.wait_for_selector("input[name=user]")
    web.login(page, "admin")
    page.wait_for_selector("#admin.actif[aria-label$='DNS']")


def test_arrange_the_home_page(web):
    page = web.page("admin")
    page.wait_for_selector(".tuile")
    personnaliser(page)
    a, b = page.locator(".tuile .principal").nth(0).bounding_box(), page.locator(".tuile").nth(2).bounding_box()
    page.mouse.move(a["x"] + 60, a["y"] + 30)
    page.mouse.down()
    page.mouse.move(b["x"] + b["width"] - 20, b["y"] + 30, steps=15)
    with page.expect_response("**/api/dashboard/order"):
        page.mouse.up()
    page.locator(".tuile:has-text('wol') .modifier").click()
    champ(page, "Titre de la tuile", "select").select_option(label="Autre texte")
    page.locator("dialog").last.locator("label.champ >> text=/^Titre$/ >> xpath=../input").fill("Réveil")
    page.click("text=M'alerter si ce service tombe en panne")
    valider(page)
    page.wait_for_selector("dialog", state="detached")
    page.click("text=Terminé")
    page.reload()
    page.wait_for_selector(".tuile")
    assert titles(page) == ["photo", "Réveil", "nas"] and web.app.dashboard.custom["wol.maison.lan"]["quiet"]


def test_customise_from_another_page(web):
    page = web.page("admin")
    page.wait_for_selector(".tuile")
    assert not page.locator("button:has-text('Personnaliser')").count() and not page.locator(".rangement").is_visible() and page.locator("main h1").bounding_box()["height"] <= 1
    photo(page, "accueil")
    page.goto(web.url + "#dns")
    page.wait_for_selector("main h1:has-text('maison.lan')")
    personnaliser(page)                                                                      # ramène à l'accueil, outils ouverts
    assert page.locator(".tuile .modifier").count() == 3 and "#accueil" in page.url
    photo(page, "accueil-personnaliser")
    page.click("#admin")
    page.click(".menu >> text=Terminer la personnalisation")
    page.wait_for_selector(".rangement", state="hidden")
    page.goto(web.url + "#reseau")
    page.goto(web.url + "#accueil")
    page.wait_for_selector(".tuile")
    assert not page.locator(".tuile .modifier").count()                                      # on n'y revient pas en mode rangement
    small = web.page("admin", viewport={"width": 390, "height": 844}, has_touch=True, is_mobile=True)
    personnaliser(small)
    photo(small, "accueil-personnaliser-telephone")
    assert small.evaluate("document.documentElement.scrollWidth") <= 390


def test_every_page_opens_and_fits_a_phone(web):
    (web.tmp / "hosts").write_text("10.0.0.70 tv tv.maison.lan\n# --- BEGIN PVE ---\n10.0.0.71 pve.maison.lan pve\n# --- END PVE ---\n")       # écrit par Proxmox : des boutons de plus dans Réglages
    web.app.store.edit(conf.save_record, "TXT", {"name": "essai", "text": "une ligne vraiment longue " * 8}, None)
    web.app.store.apply("admin")
    page = web.page("admin", viewport={"width": 390, "height": 844}, has_touch=True, is_mobile=True)
    for name in PAGES:
        page.goto(web.url + "#" + name)
        page.wait_for_selector("main h1")
        page.evaluate("document.querySelectorAll('main details').forEach((d) => { d.open = true; })")
        page.wait_for_timeout(300)
        assert page.locator("main > div > p.erreur").count() == 0, name
        assert page.evaluate("document.documentElement.scrollWidth") <= 390, name


def test_reader_sees_no_control(web):
    page = web.page("invite")
    page.evaluate("openMenu(9, 9, ['un appareil'], [[false], []])")                          # rien de permis sur cet appareil : pas de menu vide, ni d'erreur
    assert page.locator(".menu").count() == 0
    page.click("#admin")
    assert page.locator(".menu a").all_inner_texts() == ["DNS", "Proxy", "Réglages", "Fichiers", "Service", "Historique"] and page.locator(".menu button").all_inner_texts() == ["À propos"]
    page.keyboard.press("Escape")
    for name in ("accueil", "reseau", "service", "proxy"):
        page.goto(web.url + "#" + name)
        page.wait_for_selector("main h1")
        page.wait_for_timeout(200)
        for text in ("Personnaliser", "Ajouter un bail fixe", "Régler les notifications", "Exporter la configuration", "Redémarrer"):
            assert not page.locator(f"button:has-text('{text}')").first.is_visible(), (name, text)
    page.goto(web.url + "#reseau")
    page.locator(".plan [data-ip='10.0.0.20']").click()
    page.wait_for_selector("dialog h2")
    assert page.locator("text=Connexion SSH").count() == 0


def test_network_filter_is_on_one_line(web):
    page = web.page("admin")
    page.goto(web.url + "#reseau")
    page.wait_for_selector(".choix button")
    boxes = [b.bounding_box() for b in page.locator("main .choix").first.locator("button").all()]
    assert len(boxes) > 2 and len({round(b["y"]) for b in boxes}) == 1


def test_home_pages(web):
    page = web.page("admin")
    page.wait_for_selector(".tuile")
    assert page.locator(".onglets a").all_inner_texts() == ["Services", "En panne\n1"]
    page.click(".onglets >> text=En panne")
    playwright.expect(page.locator(".tuile")).to_have_count(1)
    assert titles(page) == ["wol"] and page.url.endswith("#accueil/panne")
    personnaliser(page)
    page.click("text=Ajouter une page")
    champ(page, "Titre").fill("Favoris")
    page.locator("dialog .cases label:has-text('photo')").click()
    page.locator("dialog .cases label:has-text('nas')").click()
    champ(page, "Place", "select").select_option(label="En premier")
    valider(page)
    page.wait_for_selector("dialog", state="detached")
    page.wait_for_selector(".onglets a[aria-current]:has-text('Favoris')")
    assert titles(page) == ["nas", "photo"]
    page.locator(".tuile:has-text('nas') .retirer").click()
    playwright.expect(page.locator(".tuile")).to_have_count(1)
    guest = web.page()                                # sans compte aussi, et la première page s'ouvre d'office
    guest.wait_for_selector(".tuile")
    assert titles(guest) == ["photo"] and [t.split()[0] for t in guest.locator(".onglets a").all_inner_texts()] == ["Favoris", "Services", "En"]
    guest.click(".onglets >> text=Services")
    playwright.expect(guest.locator(".tuile")).to_have_count(3)
    guest.go_back()
    playwright.expect(guest.locator(".tuile")).to_have_count(1)
    assert guest.locator("text=Personnaliser").count() == 0 or not guest.locator("text=Personnaliser").is_visible()


def test_connections_page(web):
    page = web.page("admin")
    page.goto(web.url + "#connexions")
    page.click("text=Ajouter un identifiant")
    champ(page, "Nom").fill("Tous les LXC")
    champ(page, "Compte").fill("marie")
    champ(page, "Mot de passe").fill("secret")
    valider(page)
    page.wait_for_selector("td:has-text('Tous les LXC')")
    page.click("text=Ajouter des machines")
    page.locator("dialog input[type=search]").fill("10.0.0")
    page.click("text=Tout cocher ou décocher")
    valider(page)
    page.wait_for_selector("td:has-text('2 machines')")
    assert {x["host"] for x in web.app.shells.list()} == {"reverse.maison.lan", "pc-bureau.maison.lan"}
    page.locator("tr:has-text('Tous les LXC') >> text=Supprimer").first.click()
    page.wait_for_selector("text=Identifiant utilisé")
    page.keyboard.press("Escape")
    page.locator("tr:has-text('pc-bureau') >> text=Modifier").click()
    champ(page, "Identifiant", "select").select_option(label="Nouvel identifiant…")
    champ(page, "Compte").fill("root")
    valider(page)
    page.wait_for_selector("dialog", state="detached")
    page.wait_for_selector("tr:has-text('pc-bureau'):has-text('root')")
    assert "secret" not in page.content()
    page.reload()                                     # ouverte directement, avec des données
    page.wait_for_selector("tr:has-text('pc-bureau'):has-text('root')")


@real
@pytest.mark.skipif(not shutil.which("sudo"), reason="il faut sudo")
def test_key_installed_from_the_page(web, server, account, sudoer):  # noqa: F811
    page = web.page("admin", permissions=["clipboard-read", "clipboard-write"])
    web.app.shells.save(["vm.ip.maison.lan"], web.app.shells.save_login("", {"name": "Ancien", "user": account, "password": SECRET}), server.port)
    web.app.shells.save(["pc-bureau.maison.lan"], web.app.shells.save_login("", {"user": "root"}))
    page.goto(web.url + "#connexions")
    page.click("text=Ajouter une clé")
    champ(page, "Origine", "select").select_option(label="Importer une clé que j'ai déjà")
    champ(page, "Clé privée", "textarea").fill("n'importe quoi")
    valider(page)
    page.wait_for_selector("dialog .erreur:has-text('pas une clé privée')")
    champ(page, "Origine", "select").select_option(label="Créer une clé neuve")
    valider(page)
    page.click("text=Copier la clé publique")
    page.wait_for_selector("text=Copié : Clé publique")
    assert page.evaluate("navigator.clipboard.readText()") == web.app.shells.key_list()[0]["public"]
    page.click("text=Installer sur des machines")
    assert page.locator("dialog label:has-text('pc-bureau') input").is_disabled()            # pas de mot de passe enregistré
    page.locator("dialog label:has-text('vm.ip') input").check()
    page.click("dialog button:has-text(\"Voir le script\")")                                                         # sans compte : refusé
    page.wait_for_selector("text=Le compte n'est pas valide")
    page.keyboard.press("Escape")
    champ(page, "Compte").fill(NEW)
    page.click("dialog button:has-text(\"Voir le script\")")
    page.wait_for_selector(f"dialog pre:has-text(\"COMPTE='{NEW}'\")")
    page.locator("dialog").last.locator("button.fort").click()
    page.wait_for_selector("text=Copié : Commande")
    command = page.evaluate("navigator.clipboard.readText()")
    assert command.startswith("cat > /root/preparer-ssh.sh <<'FIN_DU_SCRIPT'\n#!/bin/sh\n") and command.endswith("\nFIN_DU_SCRIPT\nsh /root/preparer-ssh.sh\n")
    page.keyboard.press("Escape")
    # Le serveur d'essai est joint par 127.0.0.1, qui n'est pas dans la liste : refus, et rien ne change.
    valider(page)
    page.wait_for_selector("dialog .erreur:has-text('Son identifiant n')", timeout=60000)
    page.wait_for_selector("dialog label:has-text('la machine la refuse')")
    assert page.locator("tr:has-text('vm.ip')").inner_text().count("Ancien")
    page.locator("dialog label:has-text('depuis ce serveur') input").uncheck()
    valider(page)
    page.wait_for_selector(f"tr:has-text('vm.ip'):has-text('{NEW} (clé)')", timeout=60000)
    page.wait_for_selector("td:has-text('Clé « HomeNetwork »')")
    assert "PRIVATE KEY-----\n" not in page.content() and SECRET not in page.content()


def test_locked_files(web):
    page = web.page("admin")
    page.goto(web.url + "#fichiers")
    page.wait_for_selector("textarea.code")
    locked = lambda: page.locator("textarea.code").evaluate("e => e.readOnly")  # noqa: E731
    assert locked()
    page.click("text=Déverrouiller")
    page.get_by_role("button", name="Verrouiller", exact=True).wait_for()
    assert not locked()
    page.locator("textarea.code").press_sequentially("# essai\n")
    page.click("button:has-text('Enregistrer')")
    page.wait_for_selector("text=modification en attente")
    page.get_by_role("button", name="Déverrouiller", exact=True).wait_for()
    assert locked()


def test_notifications_by_webhook(web):
    page = web.page("admin")
    page.goto(web.url + "#service")
    page.click("text=Régler les notifications")
    page.wait_for_selector("text=Configurez d'abord un canal")
    page.click("[data-canal=webhook] >> text=Configurer")
    champ(page, "Adresse du webhook").fill(web.hook)
    page.click("dialog >> text=Envoyer un essai")
    page.wait_for_selector("text=Message d'essai envoyé")
    assert "Essai de HomeNetwork" in web.got[0]
    valider(page)
    page.wait_for_selector("[data-canal=webhook]:has-text('127.0.0.1, aucun envoi')")
    assert web.app.watch.on == ["webhook"]


def test_notifications_page(web, monkeypatch):
    """Par où, pour quoi, pour quelles machines : chaque clic s'enregistre, et un canal se coupe d'un geste."""
    from homenetwork import notify
    sent = []
    for way in (notify.Ntfy, notify.Mail):
        monkeypatch.setattr(way, "send", classmethod(lambda cls, x, message, ip: sent.append((cls.name, dict(x)))))
    w = web.app.watch
    web.app.ports.set_host("127.0.0.1", [22, 80])
    page = web.page("admin")
    page.goto(web.url + "#notifications")
    page.click("[data-canal=ntfy] >> text=Configurer")
    box = page.locator("dialog")
    box.locator("input[placeholder='https://ntfy.exemple.fr']").fill("https://ntfy.maison.lan")
    box.locator("input[placeholder=homenetwork]").fill("maison")
    assert not box.locator("[data-bwignore]").is_visible()
    box.locator("select").first.select_option("token")
    assert box.locator("[data-bwignore]").get_attribute("type") == "text"                    # visible : on voit ce qu'on a collé, et le navigateur n'y met rien
    box.locator("[data-bwignore]").fill("tk_" + "a" * 29)
    assert not box.locator("text=Nom du compte").is_visible()
    valider(page)
    page.click("[data-canal=mail] >> text=Configurer")
    box.locator("select").first.select_option("Gmail")
    assert box.locator("input[placeholder='smtp.exemple.fr']").input_value() == "smtp.gmail.com" and box.locator("select").nth(1).input_value() == "starttls"
    box.locator("text=Gmail demande un").wait_for()
    champ(page, "Identifiant").fill("moi@gmail.com")
    champ(page, "Identifiant").blur()
    assert champ(page, "Expéditeur").input_value() == champ(page, "Destinataires").input_value() == "moi@gmail.com"
    box.locator("input[type=password]").fill("mot secret")
    box.locator("text=Envoyer un essai").click()
    page.wait_for_selector("text=Message d'essai envoyé")
    assert sent[0][0] == "mail" and sent[0][1]["port"] == 587 and sent[0][1]["secret"] == "mot secret" and w.on == ["ntfy"]
    photo(page, "notif-courriel")
    valider(page)
    page.wait_for_selector("[data-canal=mail]:has-text('smtp.gmail.com')")
    assert w.on == ["ntfy", "mail"]
    page.click("[data-canal=mail] >> text=Modifier")                                         # le secret ne revient pas dans la page
    assert box.locator("input[type=password]").input_value() == "" and box.locator("input[type=password]").get_attribute("placeholder") == "Inchangé"
    page.click("dialog >> text=Annuler")
    # Pour quoi
    page.click("[aria-label='Disque presque plein, E-mail']")
    page.wait_for_function("() => !document.querySelector(\"[aria-label='Disque presque plein, E-mail']\").checked")
    for _ in range(50):
        if "disque" in w.off["mail"]:
            break
        page.wait_for_timeout(50)
    assert w.off["mail"] == ["disque"] and not w.off["ntfy"]
    # Un canal coupé : plus rien ne part, rien n'est perdu
    page.click("[data-canal=ntfy] .levier")
    page.wait_for_selector("[data-canal=ntfy] >> text=Rien ne part par ce canal")
    page.wait_for_selector(".quoi th.coupe:has-text('ntfy')")
    assert w.on == ["mail"] and w.ways["ntfy"]["secret"] == "tk_" + "a" * 29
    # Pour quelles machines
    page.click("[data-ip='127.0.0.1'] td:first-child .cloche")
    page.wait_for_selector("[data-ip='127.0.0.1'] td:first-child .cloche[aria-pressed=true]")
    page.click(".puce:has-text('SSH (22)') .cloche")
    page.wait_for_selector(".puce:has-text('SSH (22)') .cloche[aria-pressed=true]")
    assert w.bells == {"127.0.0.1": {"machine": True, "ports": [22]}}
    page.click(".puce:has-text('wol') .cloche")
    page.wait_for_selector(".puce:has-text('wol') .cloche[aria-pressed=false]")
    assert next(s for s in w.subjects() if s["name"] == "wol")["quiet"]
    web.app.watch.step()
    page.reload()
    page.wait_for_selector("[data-sorte=disque] >> text=En ce moment")
    photo(page, "notif-page")
    small = web.page("admin", viewport={"width": 390, "height": 844}, has_touch=True, is_mobile=True)
    small.goto(web.url + "#notifications")
    small.wait_for_selector(".quoi")
    assert small.evaluate("document.documentElement.scrollWidth <= document.documentElement.clientWidth")
    photo(small, "notif-telephone")


def test_bells_in_the_address_menu(web):
    web.app.ports.set_host("10.0.0.20", [22, 443])
    w = web.app.watch
    page = web.page("admin")
    page.goto(web.url + "#reseau")
    page.wait_for_selector("h1")
    page.evaluate("addressMenu(200, 80, '10.0.0.20')")
    page.wait_for_selector(".menu >> text=Choisir par où être prévenu")                       # aucun canal réglé : on y mène
    page.click(".menu >> text=Me prévenir si elle est hors ligne")
    page.wait_for_selector(".menu .port:has-text('Me prévenir') .cloche[aria-pressed=true]")
    page.click(".menu [data-port='443'] .cloche")
    page.wait_for_selector(".menu [data-port='443'] .cloche[aria-pressed=true]")
    assert w.bells == {"10.0.0.20": {"machine": True, "ports": [443]}}
    photo(page, "notif-menu")
    page.click(".menu [data-port='443'] .tester")                                            # un test redessine la ligne : la cloche reste allumée
    page.wait_for_selector(".menu [data-port='443'] .resultat:not(:has-text('test…'))")
    assert page.locator(".menu [data-port='443'] .cloche").get_attribute("aria-pressed") == "true"
    page.click(".menu [data-port='443'] .oter")
    page.locator(".menu [data-port='443']").wait_for(state="detached")
    assert w.bells == {"10.0.0.20": {"machine": True, "ports": []}}                           # plus surveillé, plus de cloche
    page.keyboard.press("Escape")
    guest = web.page("invite")
    guest.goto(web.url + "#reseau")
    guest.evaluate("addressMenu(200, 80, '10.0.0.20')")
    guest.wait_for_selector(".menu [data-port='22']")
    assert not guest.locator(".menu .cloche").count()


def delai(page, where, minutes):
    """Choisit un délai sur l'horloge de cet endroit, et attend qu'il soit enregistré."""
    with page.expect_response("**/api/alerts/wait"):
        page.locator(f"{where} .delai select").select_option(minutes)


def test_delays_on_the_page_and_the_sheet(web):
    """Le délai commun, puis une exception pour une machine, un port et un service ; les mêmes réglages dans la fiche et au clic droit."""
    web.app.ports.set_host("10.0.0.20", [22, 443])
    web.app.ports.set_host("127.0.0.1", [8123])                                               # sans port surveillé sur sa machine, un service n'a ni cloche ni délai
    w = web.app.watch
    w.ring("10.0.0.20", 22, True)
    page = web.page("admin")
    page.goto(web.url + "#notifications")
    with page.expect_response("**/api/alerts/wait"):
        page.locator(".delai-commun select").select_option("10")
    port = ".puce:has-text('SSH (22)')"
    page.locator(f"{port} .delai option:has-text('Réglage commun (après 10\u00a0min)')").wait_for(state="attached")
    assert not page.locator(".puce:has-text('HTTPS (443)') .delai").is_visible()              # pas de cloche, pas d'horloge
    delai(page, "[data-ip='10.0.0.20'] td:first-child", "30")
    page.locator(f"{port} .delai option:has-text('Comme la machine (après 30\u00a0min)')").wait_for(state="attached")
    delai(page, port, "0")
    page.wait_for_selector(f"{port} .delai.propre:has-text('0')")
    delai(page, ".puce:has-text('wol')", "60")
    assert w.waits["port:10.0.0.20:22"] == 0 and w.waits["machine:10.0.0.20"] == 30 and w.waits[""] == 10 and 60 in w.waits.values()
    photo(page, "delai-page")
    assert not page.locator("main").get_by_text("false", exact=True).count() and "false" not in page.locator("main").inner_text()
    # La fiche
    page.goto(web.url + "#reseau")
    page.wait_for_selector("h1")
    page.evaluate("openSheet('10.0.0.20')")
    line = ".fiche li:has-text('HTTPS (443)')"
    page.click(f"{line} .cloche")
    page.wait_for_selector(f"{line} .cloche[aria-pressed=true]")
    delai(page, line, "15")
    page.click(".fiche li:has-text('Me prévenir') .cloche")
    page.wait_for_selector(".fiche li:has-text('Me prévenir') .cloche[aria-pressed=true]")
    assert w.bells == {"10.0.0.20": {"machine": True, "ports": [22, 443]}} and w.waits["port:10.0.0.20:443"] == 15
    photo(page, "delai-fiche")
    page.click(".fiche >> text=Fermer")
    # Le clic droit
    page.evaluate("addressMenu(200, 80, '10.0.0.20')")
    page.wait_for_selector(".menu [data-port='443'] .delai:has-text('15')")
    delai(page, ".menu [data-port='443']", "")
    assert "port:10.0.0.20:443" not in w.waits and page.locator(".menu").count() == 1
    photo(page, "delai-menu")
    small = web.page("admin", viewport={"width": 390, "height": 844}, has_touch=True, is_mobile=True)
    small.goto(web.url + "#notifications")
    small.wait_for_selector(".delai-commun")
    assert small.evaluate("document.documentElement.scrollWidth <= document.documentElement.clientWidth")
    photo(small, "delai-telephone")
    small.evaluate("openSheet('10.0.0.20')")
    small.wait_for_selector(".fiche .delai")
    assert small.evaluate("document.querySelector('.fiche').scrollWidth <= document.documentElement.clientWidth")
    photo(small, "fiche-telephone")
    guest = web.page("invite")
    guest.goto(web.url + "#reseau")
    guest.evaluate("openSheet('10.0.0.20')")
    guest.wait_for_selector(".fiche >> text=HTTPS (443)")
    assert not guest.locator(".fiche .cloche, .fiche .delai").count()


@pytest.fixture
def maison(web, monkeypatch):
    """Une machine dont on choisit l'état, et la surveillance qui passe quand on le demande."""
    class Home:
        ports, on, sent = {22: "open", 443: "open"}, True, []

        def passes(self):
            """Un passage de la surveillance, comme chaque minute : rien d'autre ne mesure, et la page n'est pas touchée."""
            for table in (web.app.ports.results, web.app.presence.hosts):
                for x in table.values():
                    x["at"] = 0
            web.app.watch.step()
    home = Home()
    monkeypatch.setattr("homenetwork.ports.probe", lambda ip, port: (home.ports[port], 1.2 if home.ports[port] == "open" else None))
    monkeypatch.setattr("homenetwork.web.ping_all", lambda ips: {ip: 1.0 for ip in ips} if home.on else {})
    monkeypatch.setattr("homenetwork.web.neighbours", lambda ips: ({}, set()))
    web.app.presence.set_interval(0)                                                         # vérification du plan « à la demande » : ce qui est surveillé ne doit pas en dépendre
    web.app.presence.record(["10.0.0.20"], {"10.0.0.20": 1.0}, 1.0)
    web.app.ports.set_host("10.0.0.20", [22, 443])
    w = web.app.watch
    w.ways, w.on = {"webhook": {}, "ntfy": {"url": "http://y", "topic": "x"}, "mail": {}}, ["ntfy"]
    w.off = {**w.off, "ntfy": [k for k in watch.KINDS if k not in ("machine", "port")]}        # un service de l'essai et son reverse proxy sont en panne exprès
    monkeypatch.setattr(w, "post", lambda channel, settings, message: home.sent.append(message["title"]))
    w.ring("10.0.0.20", 22, True)
    w.ring("10.0.0.20", 443, True)
    home.passes()
    return home


def test_everything_changes_with_the_alert(web, maison):
    """Le défaut signalé : l'alerte arrivait, mais l'état affiché et le bandeau attendaient un passage de présence. Aucune page n'est rechargée ici."""
    plan, notes, sheet, menu = (web.page("admin") for _ in range(4))
    plan.goto(web.url + "#reseau")
    plan.wait_for_selector(".plan .case[data-ip='10.0.0.20'] .point.up")
    notes.goto(web.url + "#notifications")
    notes.wait_for_selector(".puce:has-text('HTTPS (443)') .point.up")
    for page, call in ((sheet, "openSheet('10.0.0.20')"), (menu, "addressMenu(200, 80, '10.0.0.20')")):
        page.goto(web.url + "#dns")
        page.wait_for_selector("h1")
        page.evaluate(call)
    line = sheet.locator(".fiche li:has-text('HTTPS (443)')")
    line.locator(".sous:has-text('ouvert depuis')").wait_for()
    menu.wait_for_selector(".menu [data-port='443'] .resultat:has-text('ouvert, 1.2 ms')")
    maison.ports[443] = "closed"
    maison.passes()
    assert maison.sent == ["Le port 443 (HTTPS) de pc-bureau (10.0.0.20) ne répond plus"]
    for page in (plan, notes, sheet, menu):
        page.wait_for_selector(".alerte.panne:has-text('1 panne en cours') >> text=HTTPS (443) de pc-bureau (10.0.0.20), fermé depuis")
        assert page.title().startswith("(1) ")
    plan.wait_for_selector(".plan .case.port-ferme[data-ip='10.0.0.20'] .point.up")
    plan.wait_for_selector("td .panne:has-text('HTTPS (443) fermé')")
    notes.wait_for_selector(".puce:has-text('HTTPS (443)') .point.ferme")
    notes.wait_for_selector(".puce:has-text('SSH (22)') .point.up")
    line.locator(".sous:has-text('La machine est en ligne, mais refuse la connexion')").wait_for()
    menu.wait_for_selector(".menu [data-port='443'] .resultat:has-text('fermé depuis')")
    photo(sheet, "panne-fiche")
    photo(menu, "panne-menu")
    photo(notes, "panne-notifications")
    maison.on, maison.ports = False, {22: "silent", 443: "silent"}                           # puis toute la machine s'éteint
    maison.passes()
    assert maison.sent[1:] == ["pc-bureau (10.0.0.20) est hors ligne"]
    plan.wait_for_selector(".alerte.panne:has-text('1 panne en cours') >> text=pc-bureau (10.0.0.20), hors ligne depuis")
    plan.wait_for_selector(".plan .case.hors-ligne[data-ip='10.0.0.20'] .point.lost", state="attached")
    plan.wait_for_selector("td .panne:has-text('hors ligne depuis')")
    assert not plan.locator(".toast.bon").count()                                            # le port n'est pas « rétabli » : c'est la machine qui manque
    notes.wait_for_selector("[data-ip='10.0.0.20'] td:first-child .point.lost")
    sheet.wait_for_selector(".fiche h2 + p:has-text('hors ligne depuis')")
    maison.on, maison.ports = True, {22: "open", 443: "open"}
    maison.passes()
    assert maison.sent[2:] == ["pc-bureau (10.0.0.20) est de nouveau en ligne"]
    for page in (plan, notes, sheet, menu):
        page.locator(".alerte.panne").wait_for(state="detached")
        assert not page.title().startswith("(")
    plan.locator(".plan .hors-ligne").wait_for(state="detached")
    line.locator(".sous:has-text('ouvert depuis')").wait_for()


def test_coming_back_to_the_tab(web, maison):
    """On ouvre HomeNetwork parce qu'une alerte vient d'arriver : l'état se relit tout de suite, sans attendre le prochain tour."""
    page = web.page("admin")
    page.goto(web.url + "#notifications")
    page.wait_for_selector(".puce:has-text('HTTPS (443)') .point.up")
    hide = lambda on: page.evaluate("on => { Object.defineProperty(document, 'hidden', { value: on, configurable: true }); document.dispatchEvent(new Event('visibilitychange')); }", on)  # noqa: E731
    hide(True)
    maison.ports[443] = "silent"
    maison.passes()
    page.wait_for_timeout(3500)
    assert not page.locator(".alerte.panne").count()                                         # cachée, la page n'interroge plus le serveur
    with page.expect_response("**/api/presence*", timeout=900):
        hide(False)
    page.wait_for_selector(".alerte.panne:has-text('HTTPS (443) de pc-bureau (10.0.0.20), sans réponse depuis')", timeout=900)


def test_a_manual_check_wakes_the_watch(web, maison):
    """Un test à la main voit la panne avant la surveillance : celle-ci la confirme aussitôt, sans attendre la minute suivante."""
    page = web.page("admin")
    page.goto(web.url + "#reseau")
    page.wait_for_selector("h1")
    page.evaluate("addressMenu(200, 80, '10.0.0.20')")
    web.app.watch.wake.clear()
    page.click(".menu [data-port='443'] .tester")
    page.wait_for_selector(".menu [data-port='443'] .resultat:has-text('ouvert')")
    assert not web.app.watch.wake.is_set()
    maison.ports[443] = "closed"
    page.click(".menu [data-port='443'] .tester")
    page.wait_for_selector(".menu [data-port='443'] .resultat:has-text('fermé')")
    page.wait_for_selector(".plan .case.port-ferme[data-ip='10.0.0.20']")                      # la case suit tout de suite ; le bandeau, une fois la panne confirmée
    assert web.app.watch.wake.is_set() and not page.locator(".alerte.panne").count()


def test_outage_is_hard_to_miss(web, maison):
    """Un port surveillé tombe : message, bandeau sur toutes les pages, case rouge sur le plan. Masqué, il revient à la panne suivante."""
    page = web.page("admin")
    page.goto(web.url + "#reseau")
    page.wait_for_selector(".plan .case[data-ip='10.0.0.20']")
    assert not page.locator(".alerte.panne, .plan .port-ferme").count()
    assert [page.locator(".legende").nth(i).locator("span").all_inner_texts() for i in range(3)] == [
        ["bail fixe, utilisé", "bail fixe, pas utilisé", "bail dynamique", "libre, dans la plage automatique", "connue, sans bail DHCP"],
        ["en ligne", "hors ligne (-10 min)", "hors ligne (+10 min)"], ["Fermeture de port détectée", "Machine hors ligne"]] and page.locator(".legendes strong").count() == 0
    page.evaluate("document.body.style.minHeight = '3000px'; scrollTo(0, 400)")
    maison.ports[443] = "silent"
    maison.passes()
    page.wait_for_selector(".toast.panne:has-text('HTTPS (443) de pc-bureau (10.0.0.20) : sans réponse')")      # bandeau hors de vue : un message le double
    page.evaluate("document.body.style.minHeight = ''; scrollTo(0, 0); document.querySelector('.toast').remove()")
    web.app.watch.standing["port:10.0.0.20:443"]["since"] -= 240
    web.app.ports.results["10.0.0.20", 443]["down"] -= 240
    page.wait_for_selector(".alerte.panne >> text=sans réponse depuis 4")
    page.wait_for_selector(".plan .case.port-ferme[data-ip='10.0.0.20']:not(.vue)")
    assert page.locator(".plan .case.port-ferme .point.up").is_visible()                       # en ligne : sa barrette verte reste
    photo(page, "panne-plan")
    page.evaluate("document.documentElement.dataset.theme = 'light'")
    photo(page, "panne-plan-clair")
    page.goto(web.url + "#dns")
    page.click(".alerte.panne .puces button")
    page.wait_for_selector(".fiche >> text=HTTPS (443)")
    page.click(".fiche >> text=Fermer")
    page.click(".alerte.panne >> text=Voir sur le plan")
    page.wait_for_selector(".plan")
    page.click(".alerte.panne >> text=Masquer")
    page.locator(".alerte.panne").wait_for(state="detached")
    page.wait_for_selector(".plan .case.port-ferme.vue")                                       # toujours rouge, mais ne bat plus
    maison.ports[22] = "silent"                                                                # une autre panne se voit de nouveau
    maison.passes()
    page.wait_for_selector(".alerte.panne:has-text('1 panne en cours'):has-text('SSH (22)')")
    assert "443" not in page.locator(".alerte.panne").inner_text()
    maison.ports = {22: "open", 443: "open"}
    maison.passes()
    page.wait_for_selector(".toast.bon:has-text('HTTPS (443) de pc-bureau (10.0.0.20) répond de nouveau')")
    page.locator(".alerte.panne").wait_for(state="detached")
    page.locator(".plan .port-ferme").wait_for(state="detached")
    maison.ports[443] = "closed"
    maison.passes()
    page.wait_for_selector(".alerte.panne:has-text('HTTPS (443)')")                            # masquée la dernière fois, pas celle-ci
    page.evaluate("savePorts('10.0.0.20', [22])")                                              # ne plus surveiller ce port n'est pas le rétablir
    page.locator(".alerte.panne").wait_for(state="detached")
    page.wait_for_function("() => !document.querySelector('.toast.bon')")
    web.app.ports.set_host("10.0.0.20", [22, 443])
    maison.on, maison.ports = False, {22: "silent", 443: "silent"}
    maison.passes()
    small = web.page("invite", viewport={"width": 390, "height": 844}, has_touch=True, is_mobile=True)
    small.goto(web.url + "#reseau")
    small.wait_for_selector(".alerte.panne:has-text('hors ligne')")
    small.wait_for_selector(".plan .case.hors-ligne")
    assert not small.locator(".plan .case.hors-ligne .point").is_visible()                     # la case rouge le dit déjà
    photo(small, "panne-telephone")
    assert small.evaluate("document.documentElement.scrollWidth <= document.documentElement.clientWidth"), small.evaluate("[...document.querySelectorAll('main *, #pannes *')].filter((x) => x.getBoundingClientRect().right > document.documentElement.clientWidth).map((x) => x.tagName + '.' + x.className).slice(0, 12)")


def test_the_banner_shows_what_is_announced(web, maison, monkeypatch):
    """Services, reverse proxy, mesures : ce qui part en alerte et dure encore est aussi à l'écran, accueil compris. Ce qu'on a coupé n'y est pas."""
    w, proxy = web.app.watch, [(False, 0, "rien ne répond")]
    w.off = {**w.off, "ntfy": ["dnsmasq"]}                                                     # il n'y a pas de dnsmasq dans cet essai
    monkeypatch.setattr("homenetwork.web.touch", lambda ip, *a: proxy[0])                      # ni de reverse proxy, ni forcément d'Internet
    monkeypatch.setattr("homenetwork.web.H.internet_dns", lambda *a, **k: (True, 1, "9.9.9.9 répond"))
    maison.passes()
    page = web.page("admin")
    page.goto(web.url + "#reseau")
    page.wait_for_selector(".alerte.panne:has-text('1 panne en cours'):has-text('NPM, en panne depuis')")       # wol non plus n'écoute pas, mais aucun port de sa machine n'est surveillé
    page.goto(web.url + "#notifications")
    page.wait_for_selector("text=Pas suivis, car aucun port de leur machine n'est surveillé : nas, photo, wol.")
    photo(page, "notif-pas-suivis")
    web.app.ports.set_host("127.0.0.1", [443])
    maison.passes()
    page.goto(web.url + "#accueil")
    page.wait_for_selector(".alerte.panne:has-text('2 pannes en cours'):has-text('wol, en panne depuis'):has-text('NPM, en panne depuis')")
    assert page.locator(".tuile").count() == 3
    photo(page, "panne-accueil")
    page.goto(web.url + "#dns")
    page.wait_for_selector(".alerte.panne:has-text('wol, en panne depuis')")
    web.app.dashboard.silence("wol.maison.lan", True)
    proxy[0] = (True, 1, "")
    monkeypatch.setattr("homenetwork.web.H.disk", lambda paths, bad: (False, 0, "93 % utilisés, 0.8 Go libres"))
    maison.passes()
    page.wait_for_selector(".alerte.jaune:has-text('Disque presque plein : 93 % utilisés, 0.8 Go libres.')")
    page.locator(".alerte.panne").wait_for(state="detached")
    photo(page, "bandeaux")
    page.click(".alerte.jaune >> text=Masquer")
    page.locator(".alerte.jaune").wait_for(state="detached")
    w.on, maison.ports[22] = [], "closed"                                                     # plus personne à prévenir : restent les ports et les machines, choisis à la main
    maison.passes()
    page.wait_for_selector(".alerte.panne:has-text('1 panne en cours'):has-text('SSH (22)')")


def test_export_then_import(web, monkeypatch):
    page = web.page("admin")
    page.goto(web.url + "#service")
    page.click("text=Exporter la configuration")
    page.locator("dialog input").nth(0).fill("une phrase de passe")
    page.locator("dialog input").nth(1).fill("une autre phrase")
    page.locator("dialog button.fort").click()
    page.wait_for_selector("text=Les deux phrases de passe sont différentes.")
    page.locator("dialog input").nth(1).fill("une phrase de passe")
    with page.expect_download() as got:
        page.locator("dialog button.fort").click()
    path = web.tmp / got.value.suggested_filename
    got.value.save_as(path)
    assert path.name.startswith("homenetwork-") and path.suffix == ".json" and json.loads(path.read_text())["version"]

    # L'import lui-même se fait dans un processus à part : ici, on ne garde que son compte rendu.
    asked = []

    def run(ident, keep, cards):
        asked.append((keep, cards))
        os.makedirs(web.app.imports.folder, exist_ok=True)
        with open(os.path.join(web.app.imports.folder, "resultat.json"), "w") as f:
            json.dump({"id": ident, "ok": True, "done": ["Configuration de vieux importée."], "warn": [], "todo": ["Éteignez l'ancien serveur."], "log": ""}, f)
    monkeypatch.setattr(web.app.imports, "run", run)
    monkeypatch.setattr("homenetwork.backup._machine", lambda: {"cards": [{"name": "eth0", "addresses": ["10.0.0.250/24"]}]})
    monkeypatch.setattr("homenetwork.backup._wants", lambda texts: ({"vieille0"}, {"10.0.0.2"}))
    monkeypatch.setattr("homenetwork.presence.ping_all", lambda ips: ["10.0.0.2"])
    real = backup.Import._read

    def read(self):
        real(self)
        self.known, self.new, self.far = ["10.0.0.2/24"], "10.0.0.250", False
    monkeypatch.setattr(backup.Import, "_read", read)
    page.click("text=Importer une configuration")
    page.locator("dialog button.fort").click()
    page.wait_for_selector("text=Choisissez le fichier d'export.")
    page.set_input_files("dialog input[type=file]", path)
    page.fill("dialog input[type=password]", "autre chose")
    page.locator("dialog button.fort").click()
    page.wait_for_selector("text=Phrase de passe incorrecte")
    page.fill("dialog input[type=password]", "une phrase de passe")
    page.locator("dialog button.fort").click()
    page.wait_for_selector("text=Reprendre 10.0.0.2 (conseillé)")
    shown = page.locator("dialog").last.inner_text()
    assert "répond encore" in shown and "vieille0 s'appelle eth0" in shown and "2 comptes" in shown
    if photo := os.environ.get("PHOTO"):
        page.screenshot(path=photo)
    page.click("text=Garder 10.0.0.250")
    page.locator("dialog").last.locator("button.fort").click()
    page.wait_for_selector("text=Configuration de vieux importée.")
    assert asked == [(True, True)] and "Éteignez l'ancien serveur." in page.locator("dialog").last.inner_text()
    with page.expect_navigation():
        page.click("text=Continuer")


def test_server_address_changed(web, monkeypatch):
    own = ["10.0.0.2/24"]
    monkeypatch.setattr(address, "cards", lambda: [{"name": "eth0", "addresses": own}])
    monkeypatch.setattr(address.Address, "CACHE", -1)
    conf = web.tmp / "c"
    conf.write_text(conf.read_text() + "dhcp-option=option:dns-server,10.0.0.2\nhost-record=dns.maison.lan,10.0.0.2\n")
    web.app.address.known = ["10.0.0.2/24"]
    page, reader = web.page("admin"), web.page("invite")
    assert page.locator("text=L'adresse de ce serveur a changé").count() == 0
    own[:] = ["10.0.0.5/24"]
    for p in (page, reader):
        p.reload()
        p.wait_for_selector("text=10.0.0.2 est devenue 10.0.0.5")
    assert not reader.locator("text=Adapter la configuration").is_visible()

    page.click("text=Adapter la configuration")
    assert "2 lignes passeront de 10.0.0.2 à 10.0.0.5" in page.locator("dialog").inner_text()
    page.locator("dialog button.fort").click()
    page.wait_for_selector("text=1 modification en attente")
    assert page.locator("text=L'adresse de ce serveur a changé").count() == 0
    page.click(".attentes button:has-text('Voir')")
    assert "+host-record=dns.maison.lan,10.0.0.5" in page.locator("dialog").inner_text().replace("+ ", "+")
    page.locator("dialog button.fort").click()
    page.wait_for_selector("text=1 modification en attente", state="detached")
    assert "dns-server,10.0.0.5" in conf.read_text() and web.app.address.status() is None

    own[:] = ["10.0.0.7/24"]
    page.reload()
    page.click(".alerte button:has-text('Ignorer')")
    page.locator("dialog button.fort").click()
    page.wait_for_selector("text=L'adresse de ce serveur a changé", state="detached")
    assert "dns-server,10.0.0.5" in conf.read_text()


@real
def test_ssh_terminal(web, server, account):  # noqa: F811
    page = web.page("admin", permissions=["clipboard-read", "clipboard-write"])
    web.app.shells.save(["vm.ip.maison.lan"], web.app.shells.save_login("", {"user": account, "password": SECRET}), server.port)

    def shown(tab, text):
        tab.wait_for_function("t => document.querySelector('.xterm-rows').innerText.includes(t)", arg=text)
    c = page.context
    page.goto(web.url + "#accueil")                   # depuis la tuile du service qui tourne sur cette machine
    page.reload()
    page.wait_for_selector(".tuile .ssh")
    with c.expect_page() as opened:
        page.locator(".tuile:has-text('photo') .ssh").click()
    tab = opened.value
    tab.on("dialog", lambda d: d.accept())
    tab.wait_for_selector("#etat:has-text('Connecté')")
    shown(tab, "$")
    tab.keyboard.type("echo $((6*7))-vu")
    tab.keyboard.press("Enter")
    shown(tab, "42-vu")
    photo(tab, "terminal")
    # Sélectionner copie, le clic droit colle.
    row = tab.locator(".xterm-rows > div:has-text('42-vu')").last.bounding_box()
    tab.mouse.move(row["x"] + 2, row["y"] + row["height"] / 2)
    tab.mouse.down()
    tab.mouse.move(row["x"] + 50, row["y"] + row["height"] / 2, steps=5)
    tab.mouse.up()
    tab.wait_for_selector("#etat:has-text('Copié')")
    copied = tab.evaluate("navigator.clipboard.readText()")
    assert copied and "42-vu".startswith(copied)
    tab.evaluate("navigator.clipboard.writeText('echo colle-$((40+2))')")
    tab.mouse.click(row["x"] + 200, row["y"] + 60, button="right")
    tab.wait_for_timeout(300)
    tab.keyboard.press("Enter")
    shown(tab, "colle-42")
    tab.keyboard.type("sleep 60")
    tab.keyboard.press("Enter")
    tab.wait_for_timeout(300)
    tab.keyboard.press("Control+c")
    shown(tab, "^C")
    tab.keyboard.type("exit")
    tab.keyboard.press("Enter")
    tab.wait_for_selector("text=Connexion terminée")
    server.renew()                                    # la machine a été recréée
    tab.click("text=Se reconnecter")
    tab.wait_for_selector("text=n'a plus la même identité")
    for x in web.app.sessions.open.values():          # connecté depuis plus de dix minutes : son mot de passe partirait à une machine inconnue
        x["sure"] = 0
    tab.click("text=Je l'ai recréée")
    tab.fill("#fin input", "pas le bon")
    photo(tab, "terminal-confirmer")
    tab.click("text=Continuer")
    tab.wait_for_selector("text=Mot de passe incorrect.")
    tab.fill("#fin input", "motdepasse-essai")
    tab.keyboard.press("Enter")
    tab.wait_for_selector("#etat:has-text('Connecté')")
    shown(tab, "$")
    tab.close(run_before_unload=True)
    for _ in range(50):
        if all(s.ended for s in web.app.shells.open_ones.values()):
            break
        page.wait_for_timeout(100)
    assert all(s.ended for s in web.app.shells.open_ones.values())       # l'onglet fermé ferme la connexion


def photo(page, name):
    if folder := os.environ.get("PHOTOS"):
        page.screenshot(path=os.path.join(folder, name + ".png"), full_page=not page.locator(".menu").count())      # la page entière change la taille de la fenêtre, ce qui ferme un menu


def test_home_page_off_then_on(web):
    page, guest = web.page("admin"), web.page()
    guest.wait_for_selector(".tuile")
    page.wait_for_selector("#marque[aria-current]")
    page.click("#admin")
    page.click(".menu >> text=Désactiver l'accueil")
    page.wait_for_selector("text=Accueil désactivé.")
    page.wait_for_selector(".bandeau nav a[aria-current]:has-text('Réseau')")               # on ne reste pas sur une page qui n'existe plus
    page.goto(web.url)
    page.wait_for_selector(".bandeau nav a[aria-current]:has-text('Réseau')")
    page.click("#admin")
    assert not page.locator(".menu >> text=Personnaliser").count()
    page.click(".menu >> text=DNS")
    page.wait_for_selector("#admin.actif")
    page.click("#marque")                                                                    # sans accueil, le nom ramène à Réseau
    page.wait_for_selector(".bandeau nav a[aria-current]:has-text('Réseau')")
    guest.reload()
    guest.wait_for_selector("input[name=user]")
    assert guest.locator("text=Retour à l'accueil").count() == 0
    assert guest.evaluate("fetch('/api/dashboard').then(r => r.status)") == 401
    web.login(guest, "invite")
    guest.wait_for_selector(".bandeau nav a[aria-current]:has-text('Réseau')")
    page.click("#admin")
    page.click(".menu >> text=Activer l'accueil")
    page.wait_for_selector("dialog >> text=sans compte")                                     # on sait ce qu'on montre avant de le montrer
    page.click("dialog button.fort")
    page.wait_for_selector(".tuile")
    page.click(".bandeau nav >> text=Réseau")
    page.wait_for_selector(".plan")
    page.click("#marque")
    page.wait_for_selector(".tuile")


def ajouter(page, what):
    page.click(".rangement >> text=Ajouter")
    page.click(f".menu >> text={what}")


def glisser(page, start, to, steps=14):
    """Du milieu de « start » jusqu'au point « to »."""
    b = start.bounding_box()
    page.mouse.move(b["x"] + min(60, b["width"] / 2), b["y"] + b["height"] / 2)
    page.mouse.down()
    page.mouse.move(*to, steps=steps)
    page.wait_for_timeout(250)
    page.mouse.move(to[0] + 14, to[1] + 3, steps=3)
    with page.expect_response("**/api/dashboard/order"):
        page.mouse.up()


def test_group_of_tiles(web):
    page = web.page("admin")
    page.wait_for_selector(".tuile")
    personnaliser(page)
    ajouter(page, "Un groupe de tuiles")
    page.click("dialog >> text=nas")
    valider(page)
    page.wait_for_selector("dialog .erreur:has-text('titre')")                               # affiché, il lui faut un titre
    champ(page, "Titre").fill("Images")
    valider(page)
    page.wait_for_selector("dialog", state="detached")
    group, inside = page.locator(".groupe"), page.locator(".groupe .tuile strong")
    assert inside.all_inner_texts() == ["nas"] and page.locator(".grille > .tuile strong").all_inner_texts() == ["photo", "wol"]
    board = web.app.dashboard
    # Y faire entrer une tuile, puis l'en sortir
    b = group.bounding_box()
    glisser(page, page.locator(".grille > .tuile:has-text('photo')"), (b["x"] + b["width"] - 60, b["y"] + b["height"] - 40))
    assert sorted(inside.all_inner_texts()) == ["nas", "photo"] and set(board.pages[0]["groups"]["groupe-1"]["ids"]) == {"nas.maison.lan", "photo.maison.lan"}
    b = group.bounding_box()
    assert all(b["y"] < (t := x.bounding_box())["y"] and t["y"] + t["height"] < b["y"] + b["height"] and b["x"] < t["x"] and t["x"] + t["width"] < b["x"] + b["width"] for x in page.locator(".groupe .tuile").all())
    photo(page, "groupe-edition")
    glisser(page, page.locator(".groupe .tuile:has-text('nas')"), (b["x"] + 100, b["y"] + b["height"] + 190))
    assert inside.all_inner_texts() == ["photo"] and "nas" in page.locator(".grille > .tuile strong").all_inner_texts()
    # Le déplacer par son titre : après les tuiles
    last = page.locator(".grille > .tuile").last.bounding_box()
    glisser(page, page.locator(".groupe .tete"), (last["x"] + last["width"] - 30, last["y"] + 60))
    assert page.locator(".grille > *").last.get_attribute("class") == "groupe" and board.order.index("groupe-1") > board.order.index("wol.maison.lan")
    # Une tuile agrandie dans un groupe garde sa taille une fois le rangement terminé
    web.app.dashboard.resize("services", "photo.maison.lan", 2, 1)
    page.reload()
    page.wait_for_selector(".groupe .tuile")
    assert page.locator(".groupe .tuile").first.bounding_box()["width"] > group.bounding_box()["width"] * .9
    web.app.dashboard.resize("services", "photo.maison.lan", 1, 1)
    page.reload()
    page.wait_for_selector(".groupe .tuile")
    personnaliser(page)
    # L'agrandir par son coin
    wide = group.bounding_box()["width"]
    corner = page.locator(".groupe > .coin")
    corner.focus()
    with page.expect_response("**/api/dashboard/resize"):
        page.keyboard.press("ArrowRight")
    page.wait_for_timeout(250)
    assert group.bounding_box()["width"] > wide * 1.3 and board.pages[0]["sizes"]["groupe-1"][0] == 3
    with page.expect_response("**/api/dashboard/resize"):
        page.keyboard.press("ArrowDown")
    # Titre masqué
    page.click(".groupe > .gestes .modifier")
    page.click("dialog >> text=Afficher le titre")
    valider(page)
    page.wait_for_selector("dialog", state="detached")
    page.click(".rangement >> text=Terminé")
    assert page.locator(".groupe").count() == 1 and page.locator(".groupe .tete").count() == 0
    page.reload()
    page.wait_for_selector(".groupe .tuile")
    photo(page, "groupe")
    guest = web.page()
    guest.wait_for_selector(".groupe .tuile")
    assert "Images" not in guest.evaluate("fetch('/api/dashboard').then(r => r.text())")     # un titre masqué ne se lit pas sans compte
    small = web.page("invite", viewport={"width": 390, "height": 844}, has_touch=True, is_mobile=True)
    small.wait_for_selector(".groupe .tuile")
    assert small.evaluate("document.documentElement.scrollWidth") <= 390
    # Choisir le groupe dans la tuile, puis le défaire : les tuiles restent
    personnaliser(page)
    page.locator(".tuile:has-text('wol') .modifier").click()
    champ(page, "Groupe", "select").select_option(label="Images")
    valider(page)
    page.wait_for_selector(".groupe .tuile:has-text('wol')")
    page.click(".groupe > .gestes .retirer")
    page.wait_for_selector(".groupe", state="detached")
    assert sorted(titles(page)) == ["nas", "photo", "wol"] and not board.pages[0]["groups"]


HOLDS = """() => { const bad = [], r = (x) => x.getBoundingClientRect(), hit = (a, b) => Math.min(a.right, b.right) - Math.max(a.left, b.left) > 1 && Math.min(a.bottom, b.bottom) - Math.max(a.top, b.top) > 1;
  const grid = document.querySelector('.grille:not(.sonde)'), homes = [[grid, [...grid.children]], ...[...grid.querySelectorAll('.groupe')].map((g) => [g, [...g.querySelectorAll('.tuile')]])];
  for (const [home, list] of homes) list.forEach((a, i) => { for (const b of list.slice(i + 1)) if (hit(r(a), r(b))) bad.push(['se chevauchent', a.tileId, b.tileId]);
    const h = r(home), q = r(a); if (q.right > h.right + 1 || home !== grid && !home.querySelector('.deborde') && q.bottom > h.bottom + 1) bad.push(['sort de', home.tileId, a.tileId]); });
  for (const t of grid.querySelectorAll('.tuile')) for (const x of t.querySelectorAll('strong, .sous, .icone, .horloge > *')) if (r(x).bottom > r(t).bottom + 1 || r(x).right > r(t).right + 1) bad.push(['coupé', t.tileId, x.className]);
  for (const x of grid.querySelectorAll('.sous')) if (x.textContent.endsWith('.lan') && r(x).width > 150 && x.scrollHeight > x.clientHeight + 2) bad.push(['abrégé', x.textContent]);
  if (document.documentElement.scrollWidth > document.documentElement.clientWidth) bad.push(['déborde de la page']);
  return bad; }"""


def test_every_layout_holds(web):
    """Toutes les dispositions, avec des groupes : rien ne se chevauche, ne sort de son cadre ni n'est coupé en deux."""
    board, names = web.app.dashboard, {f"{n}.maison.lan" for n in ("photo", "nas", "wol")}
    extra = [board.edit("", {"title": f"Un lien numéro {i}", "url": f"http://machine-numero-{i}.maison.lan", "plain": True}, names) for i in range(6)]
    clock = board.edit("", {"clock": {"week": True, "seconds": True}}, names)
    board.save_group("services", "", {"title": "Un groupe au titre bien trop long pour sa largeur", "named": True, "ids": [*extra[:4], "nas.maison.lan"]})
    board.save_group("services", "", {"title": "", "named": False, "ids": [clock, "wol.maison.lan"]})
    board.resize("services", extra[0], 2, 1)
    board.resize("services", "photo.maison.lan", 2, 2)
    for size in ((1500, 900), (1000, 800), (390, 844)):
        page = web.page("admin", viewport=dict(zip(("width", "height"), size)))
        page.wait_for_selector(".groupe .tuile")
        for grid in ({}, {"columns": 5}, {"columns": 8, "height": 70}, {"rows": 2}, {"columns": 3, "rows": 2, "height": 70}, {"width": 180, "height": 70}, {"width": 300, "height": 200}, {"columns": 4, "height": 140}):
            board.set_grid(grid)
            page.evaluate("current.refresh()")
            page.wait_for_timeout(80)
            for _ in range(2):                                                               # affichage, puis rangement
                assert page.evaluate(HOLDS) == [], (size, grid)
                page.evaluate("current.arrange()")


def test_clocks(web):
    page = web.page("admin", timezone_id="Europe/Paris")
    page.wait_for_selector(".tuile")
    personnaliser(page)
    ajouter(page, "L'heure et la date")
    page.wait_for_selector("dialog .apercu .heure")
    champ(page, "Afficher", "select").select_option(label="L'heure")
    assert not page.locator("dialog >> text=Format de la date").is_visible() and not page.locator("dialog .apercu .jour").count()
    page.click("dialog >> text=Afficher les secondes")
    champ(page, "Fuseau horaire", "select").select_option(label="Tokyo")
    champ(page, "Titre").fill("Tokyo")
    page.locator("dialog").evaluate("d => d.querySelector('.contenu, form').scrollTo(0, 0)")
    photo(page, "heure-reglages")
    valider(page)
    page.wait_for_selector("dialog", state="detached")
    ajouter(page, "L'heure et la date")
    champ(page, "Format de la date", "select").select_option(value="iso")
    valider(page)
    page.wait_for_selector("dialog", state="detached")
    page.click(".rangement >> text=Terminé")
    shown = page.locator(".tuile .horloge")
    assert shown.count() == 2
    here = page.evaluate("[0, 1].map(m => new Date(Date.now() + m * 9 * 3600000).toISOString())")      # le Japon a toujours neuf heures d'avance
    tokyo = page.locator(".tuile:has(.lieu) .heure").inner_text()
    assert re.fullmatch(r"\d\d:\d\d:\d\d", tokyo) and tokyo[:2] == here[1][11:13]
    assert page.locator(".tuile:not(:has(.lieu)) .jour").inner_text() == page.evaluate("new Date().toLocaleDateString('sv-SE')")
    page.wait_for_function("t => document.querySelector('.lieu').parentNode.querySelector('.heure').textContent !== t", arg=tokyo)      # elle avance
    assert page.evaluate("[...document.querySelectorAll('.horloge > *')].every(x => x.scrollWidth <= x.parentNode.clientWidth + 1)")
    web.app.watch.step()
    assert not [x for x in web.app.watch.state if "perso" in x]                              # rien à surveiller
    photo(page, "heure")
    assert page.evaluate("""() => { const d = (x) => dateText(new Date(x + 'T12:00:00Z'), 'complete', 'UTC'), w = (x) => weekNumber(new Date(x + 'T12:00:00Z'), 'UTC');
        return [d('2027-01-01'), d('2026-12-31'), w('2026-12-31'), w('2027-01-03'), w('2027-01-04'), w('2024-12-30')]; }""") == ["vendredi 1er janvier 2027", "jeudi 31 décembre 2026", 53, 53, 1, 1]


def test_simple_link(web):
    page = web.page("admin")
    page.wait_for_selector(".tuile")
    personnaliser(page)
    ajouter(page, "Un lien vers un site")
    champ(page, "Titre").fill("Exemple")
    champ(page, "Adresse").fill("exemple.invalid/page")
    assert not page.locator("text=M'alerter si ce service tombe en panne").is_visible()
    valider(page)
    page.wait_for_selector("dialog", state="detached")
    web.app.watch.step()
    page.reload()
    link = page.locator(".tuile:has-text('Exemple')")
    link.wait_for()
    assert link.locator("a").get_attribute("href") == "https://exemple.invalid/page" and link.locator(".point").count() == 0
    assert "tile:perso-1" not in web.app.watch.state


def test_about_is_everywhere(web):
    from homenetwork import VERSION
    page = web.page("admin")
    for name in PAGES:
        page.goto(web.url + "#" + name)
        page.wait_for_selector("main h1")
        page.wait_for_timeout(150)
        foot = page.locator(".pied")
        assert foot.inner_text().split("\n")[0].startswith(f"HomeNetwork {VERSION}") and foot.locator("a").get_attribute("href") == "https://github.com/nipoutch/HomeNetwork", name
        b, m = foot.bounding_box(), page.locator("main").bounding_box()
        end = page.evaluate("[document.documentElement.scrollHeight, innerHeight, scrollY]")
        assert abs(b["y"] + b["height"] + end[2] - end[0]) <= 1 and b["y"] >= m["y"] + m["height"] - 1, name                # au bas de la page, et de la fenêtre si elle est courte
    page.click("#admin")
    page.click(".menu >> text=À propos")
    about = page.locator("dialog.apropos, dialog:has(.apropos)")
    assert VERSION in about.locator("dl").inner_text()
    assert [a.get_attribute("href") for a in about.locator("a").all()] == [f"https://github.com/nipoutch/HomeNetwork{x}" for x in ("", f"/releases/tag/v{VERSION}", "/blob/main/README.fr.md", "/blob/main/LICENSE")]
    page.click("dialog >> text=Dépendances et licences")
    page.wait_for_selector("dialog tr:has-text('Waitress'):has-text('ZPL-2.1')")
    assert about.locator("table").count() == 2 and about.locator("tr:has-text('dnsmasq')").inner_text().count("GPL") == 2
    texts = page.evaluate("async (u) => (await fetch(u)).text()", about.locator("a:has-text('Textes de ces licences')").get_attribute("href"))
    assert "Cole Bemis" in texts and "Hyperlegible Mono Project Authors" in texts
    photo(page, "a-propos")
    page.click("dialog >> text=Fermer")
    page.click(".pied >> text=À propos")
    page.wait_for_selector("dialog >> text=Nouveautés")
    guest = web.page()
    guest.wait_for_selector(".tuile")
    assert not guest.locator(".pied").count() and VERSION not in guest.content()                                             # la version ne se lit pas sans compte
    small = web.page("invite", viewport={"width": 390, "height": 844}, has_touch=True, is_mobile=True)
    small.wait_for_selector(".pied >> text=À propos")
    small.click(".pied >> text=À propos")
    small.click("dialog >> text=Dépendances et licences")                                                                     # un compte en lecture aussi
    small.wait_for_selector("dialog tr:has-text('xterm.js')")
    assert small.evaluate("(d => d.scrollWidth <= d.clientWidth)(document.querySelector('dialog'))")
    photo(small, "a-propos-telephone")
    small.wait_for_selector("dialog >> text=Code sur GitHub")


def test_pages_left_open_reload_after_an_update(web, monkeypatch):
    page = web.page("admin")
    page.wait_for_selector(".tuile")
    marked = lambda: page.evaluate("window.ancienne === true")  # noqa: E731
    page.evaluate("window.ancienne = true; refreshState()")
    page.wait_for_timeout(300)
    assert marked()                                                                          # même version : rien ne bouge
    personnaliser(page)
    monkeypatch.setattr("homenetwork.web.VERSION", "99.0.0")
    page.evaluate("refreshState()")
    page.wait_for_timeout(500)
    assert marked()                                                                          # on ne coupe pas un rangement en cours
    page.click(".rangement >> text=Terminé")
    page.evaluate("refreshState()")
    page.wait_for_selector(".pied:has-text('HomeNetwork 99.0.0')")
    page.wait_for_selector(".tuile")
    assert not marked()
    page.evaluate("window.ancienne = true; refreshState()")
    page.wait_for_timeout(500)
    assert marked()                                                                          # une seule fois


RGB = """(css) => { const c = document.createElement('canvas'); c.width = c.height = 1; const x = c.getContext('2d', { willReadFrequently: true }); x.fillStyle = css; x.fillRect(0, 0, 1, 1); return [...x.getImageData(0, 0, 1, 1).data]; }"""


def contrast(page, text, under):
    """Contraste entre la couleur de « text » et le fond de « under »."""
    def light(css):
        r, g, b, a = page.evaluate(RGB, css)
        assert a == 255, css
        return sum(k * (v / 255 / 12.92 if v / 255 <= .04045 else ((v / 255 + .055) / 1.055) ** 2.4) for k, v in ((.2126, r), (.7152, g), (.0722, b)))
    a, b = light(text.evaluate("e => getComputedStyle(e).color")), light(under.evaluate("e => getComputedStyle(e).backgroundColor"))
    return (max(a, b) + .05) / (min(a, b) + .05)


def test_colours(web):
    page = web.page("admin")
    page.wait_for_selector(".tuile")
    personnaliser(page)
    page.locator(".tuile:has-text('photo') .modifier").click()
    page.click("dialog [title='Bleu']")
    photo(page, "couleurs")
    valider(page)
    page.wait_for_selector("dialog", state="detached")
    page.locator(".tuile:has-text('nas') .modifier").click()
    page.locator("dialog input[type=color]").fill("#ffd60a")                                 # une couleur libre se choisit d'elle-même
    valider(page)
    page.wait_for_selector("dialog", state="detached")
    ajouter(page, "Un groupe de tuiles")
    champ(page, "Titre").fill("Images")
    page.click("dialog >> text=photo")
    page.click("dialog >> text=wol")
    page.click("dialog [title='Vert']")
    valider(page)
    page.wait_for_selector("dialog", state="detached")
    board = web.app.dashboard
    assert (board.custom["photo.maison.lan"]["color"], board.custom["nas.maison.lan"]["color"], board.pages[0]["groups"]["groupe-1"]["color"]) == ("bleu", "#ffd60a", "vert")
    page.locator(".tuile:has-text('nas') .modifier").click()
    assert page.locator("dialog input[type=radio]:checked").get_attribute("value") == "#" and page.locator("dialog input[type=color]").input_value() == "#ffd60a"
    page.keyboard.press("Escape")
    page.click(".rangement >> text=Terminé")
    guest = web.page()
    guest.wait_for_selector(".groupe .tuile")
    back = lambda p, s: p.evaluate(RGB, p.locator(s).first.evaluate("e => getComputedStyle(e).backgroundColor"))[:3]  # noqa: E731
    for p in (page, guest):
        assert back(p, ".tuile:has-text('nas')") == [255, 214, 10]                           # exactement celle qu'on a choisie
        assert len({tuple(back(p, s)) for s in (".groupe", ".tuile:has-text('photo')", ".tuile:has-text('wol')")}) == 3
    # Lisible avec chaque teinte, des couleurs libres claires, sombres et moyennes, dans les deux thèmes ; une tuile sans couleur garde les siennes dans un groupe coloré
    names = {f"{n}.maison.lan" for n in ("photo", "nas", "wol")}
    for color in (*dashboard.COLORS, "#ffffff", "#000000", "#777777", "#ff0000", "#00a000", "#0000ff", "#767676", "#ff9447"):
        board.edit("nas.maison.lan", {"color": color}, names)
        board.edit("wol.maison.lan", {}, names)
        board.edit("photo.maison.lan", {"color": color}, names)
        board.save_group("services", "groupe-1", {"title": "Images", "named": True, "color": color, "ids": ["photo.maison.lan", "wol.maison.lan"]})
        for theme in ("dark", "light"):
            page.evaluate(f"localStorage.setItem('theme', '{theme}')")
            page.reload()
            page.wait_for_selector(".groupe .tuile")
            nas, wol, group = page.locator(".tuile:has-text('nas')"), page.locator(".tuile:has-text('wol')"), page.locator(".groupe")
            got = {"titre": contrast(page, nas.locator("strong"), nas), "adresse": contrast(page, nas.locator(".sous"), nas), "groupe": contrast(page, group.locator(".tete"), group),
                   "voisine": contrast(page, wol.locator("strong"), wol), "panne": contrast(page, wol.locator(".panne"), wol)}
            assert min(got.values()) >= 4.5, (color, theme, got)
    board.edit("wol.maison.lan", {"color": "rouge"}, names)                                  # l'erreur, en rouge sur fond rouge
    for theme in ("dark", "light"):
        page.evaluate(f"localStorage.setItem('theme', '{theme}')")
        page.reload()
        page.wait_for_selector(".groupe .tuile")
        assert contrast(page, page.locator(".panne"), page.locator(".tuile:has-text('wol')")) >= 4.5
    photo(page, "couleurs-accueil")


def test_what_a_tile_says(web):
    """Nom DNS, nom complet ou produit : pour toutes les tuiles, et pour une seule."""
    page = web.page("admin")
    page.wait_for_selector(".tuile")
    both = lambda: {" / ".join(t.locator(".nom > *").all_inner_texts()) for t in page.locator(".tuile").all()}  # noqa: E731
    down = "La machine est en ligne, mais rien n'écoute sur le port 9"
    assert both() == {"nas / nas.maison.lan", "photo / photo.maison.lan", "wol / " + down}
    personnaliser(page)
    page.locator(".tuile:has-text('photo') .modifier").click()
    assert not champ(page, "Nom du produit").is_visible()
    sub = champ(page, "Sous le titre", "select")
    assert [o.inner_text() for o in sub.locator("option").all()][2:5] == ["Nom DNS : photo", "Nom complet (FQDN) : photo.maison.lan", "Produit : non reconnu, à préciser"]
    sub.select_option(value="product")
    champ(page, "Nom du produit").fill("Immich")
    photo(page, "texte-tuile")
    valider(page)
    page.wait_for_selector("dialog", state="detached")
    assert both() == {"nas / nas.maison.lan", "photo / Immich", "wol / " + down}
    page.click(".rangement >> text=Disposition")
    champ(page, "Sous le titre", "select").select_option(value="none")
    champ(page, "Titre", "select").select_option(value="fqdn")
    photo(page, "texte-toutes")
    valider(page)
    page.wait_for_selector("dialog", state="detached")
    assert both() == {"nas.maison.lan", "photo.maison.lan / Immich", "wol.maison.lan / " + down}        # une panne se dit toujours
    page.locator(".tuile:has-text('nas') .modifier").click()
    champ(page, "Titre de la tuile", "select").select_option(value="text")
    valider(page)
    page.wait_for_selector("dialog .erreur:has-text('titre')")
    champ(page, "Titre de la tuile", "select").select_option(value="dns")
    champ(page, "Sous le titre", "select").select_option(value="text")
    champ(page, "Texte sous le titre").fill("Au grenier")
    valider(page)
    page.wait_for_selector("dialog", state="detached")
    page.click(".rangement >> text=Terminé")
    page.reload()
    page.wait_for_selector(".tuile")
    assert both() == {"nas / Au grenier", "photo.maison.lan / Immich", "wol.maison.lan / " + down}
    guest = web.page()
    guest.wait_for_selector(".tuile:has-text('Au grenier')")
    assert '"look"' not in guest.evaluate("fetch('/api/dashboard').then(r => r.text())")


def test_forget_a_dead_address(web, monkeypatch):
    """Hors DHCP et plus de réponse : l'entrée se supprime du tableau, du plan et de la fiche."""
    app, now, npm = web.app, time.time(), web.app.proxies.items[0]
    old, four = "aa:bb:cc:00:00:41", [f"10.0.0.{n}" for n in (41, 42, 43, 45)]
    app.presence.book.observe({ip: [f"aa:bb:cc:00:00:{ip[-2:]}"] for ip in four}, [], [], now - 7200)
    app.presence.record(four, {ip: 1.0 for ip in four}, now - 7200)
    app.presence.record(four, {"10.0.0.42": 1.0}, now - 3600)
    npm.hosts.append({**npm.hosts[0], "id": 9, "domains": ["drive.maison.lan"], "host": "10.0.0.45", "port": 80})
    removed = []
    monkeypatch.setattr(npm, "remove", lambda ident, name: (removed.append((ident, name)), npm.hosts.pop()))
    app.presence.scan = lambda: None                                                         # la vraie vérification ne passe pas pendant l'essai
    app.ports.set_host("10.0.0.41", [22, 80])
    with (web.tmp / "c").open("a") as f:
        f.write("host-record=vieux.maison.lan,10.0.0.41\ncname=ancien.maison.lan,vieux.maison.lan\nhost-record=seul.maison.lan,10.0.0.44\n"
                "cname=drive.maison.lan,reverse.maison.lan\nhost-record=drive.ip.maison.lan,10.0.0.45\n")
    page = web.page("admin")
    page.goto(web.url + "#reseau")
    page.wait_for_selector("tr[data-ip='10.0.0.41'] >> text=Supprimer")
    assert not page.locator("tr[data-ip='10.0.0.42'] >> text=Supprimer").count() and not page.locator("tr[data-ip='10.0.0.20'] >> text=Supprimer").count()       # elle répond ; elle a un bail fixe
    photo(page, "hors-dhcp")
    page.locator(".plan [data-ip='10.0.0.42']").click(button="right")
    page.wait_for_selector(".menu")
    assert not page.locator(".menu >> text=Supprimer cette entrée").count()
    page.keyboard.press("Escape")
    page.locator("tr[data-ip='10.0.0.41'] >> text=Supprimer").click()
    page.wait_for_selector("dialog >> text=Retirer aussi du DNS : vieux, ancien")
    page.wait_for_selector("dialog >> text=Ne plus surveiller ses ports : 22, 80")
    photo(page, "hors-dhcp-supprimer")
    page.click("dialog button.danger")
    page.wait_for_selector("tr[data-ip='10.0.0.41']", state="detached")
    assert old not in app.presence.book.all() and "10.0.0.41" not in app.presence.hosts and not app.ports.hosts
    assert page.locator(".plan [data-ip='10.0.0.41']").get_attribute("class").strip() == "case"      # redevenue libre
    page.wait_for_selector("text=1 modification en attente")
    assert "vieux.maison.lan" not in app.store.config().text(str(web.tmp / "c")) and "vieux" in (web.tmp / "c").read_text()                                  # le DNS attend « Appliquer »
    # Depuis la fiche
    page.locator(".plan [data-ip='10.0.0.43']").click()
    page.click(".fiche >> text=Supprimer cette entrée")
    page.wait_for_selector("dialog h2:has-text('Supprimer 10.0.0.43 ?')")
    page.locator("dialog").last.locator("button.danger").click()
    page.wait_for_selector("tr[data-ip='10.0.0.43']", state="detached")
    page.click(".fiche >> text=Fermer")
    # Un nom DNS vers une adresse vide, depuis le plan
    page.locator(".plan [data-ip='10.0.0.44']").click(button="right")
    page.click(".menu >> text=Supprimer cette entrée")
    page.wait_for_selector("dialog >> text=Elle est connue par le DNS : seul.")
    page.click("dialog button.danger")
    page.wait_for_selector(".plan [data-ip='10.0.0.44']:not(.connu)")
    # Un service publié y mène encore : il ne part que si on le demande, et sa case propose alors de finir
    page.locator("tr[data-ip='10.0.0.45'] >> text=Supprimer").click()
    page.wait_for_selector("dialog >> text=Sinon, l'adresse reste affichée.")
    assert not page.locator("dialog label:has-text('Retirer aussi le service drive') input").is_checked()
    photo(page, "hors-dhcp-service")
    page.click("dialog button.danger")
    page.wait_for_selector("tr[data-ip='10.0.0.45']", state="detached")
    assert not removed and "connu" in page.locator(".plan [data-ip='10.0.0.45']").get_attribute("class")
    page.locator(".plan [data-ip='10.0.0.45']").click()
    page.click(".fiche >> text=Supprimer cette entrée")
    page.wait_for_selector("dialog >> text=Le service drive, qui y mène, part avec elle.")
    page.locator("dialog").last.locator("button.danger").click()
    page.wait_for_selector(".plan [data-ip='10.0.0.45']:not(.connu)")
    assert removed == [(9, "drive.maison.lan")] and "drive" not in app.store.config().text(str(web.tmp / "c"))
    page.click(".fiche >> text=Fermer")
    # Le reverse proxy, même muet, ne se supprime pas d'ici
    page.locator(".plan [data-ip='10.0.0.80']").click(button="right")
    page.wait_for_selector(".menu >> text=Paramètres du reverse proxy")
    assert not page.locator(".menu >> text=Supprimer cette entrée").count()
    page.keyboard.press("Escape")
    reader = web.page("invite")
    reader.goto(web.url + "#reseau")
    reader.wait_for_selector("tr[data-ip='10.0.0.42']")
    assert not reader.locator("text=Supprimer").count()
    assert reader.evaluate("fetch('/api/address/forget', {method: 'POST', headers: {'X-Requested-With': 'homenetwork', 'Content-Type': 'application/json'}, body: '{\"ip\": \"10.0.0.42\"}'}).then(r => r.status)") == 403


def test_tables_fit_between_phone_and_large_screen(web):
    """Une ligne à quatre boutons sortait du cadre sous 1200 px de large."""
    app, now, ips = web.app, time.time(), ["10.0.0.41", "10.0.0.42"]
    with (web.tmp / "c").open("a") as f:
        f.write("host-record=imprimante-du-bureau-du-premier.maison.lan,10.0.0.41\n")
    app.presence.book.observe({"10.0.0.20": ["3c:22:fb:aa:00:20"]}, [], [], now - 9000)
    app.presence.book.observe({ip: [f"aa:bb:cc:00:00:{ip[-2:]}"] for ip in ips}, [], [], now - 7200)
    app.presence.record(ips, {ip: 1.0 for ip in ips}, now - 7200)
    app.presence.record(ips, {"10.0.0.42": 1.0}, now - 3600)
    app.presence.scan = lambda: None
    page = web.page("admin")
    for name, there in (("reseau", "tr[data-ip='10.0.0.41']"), ("dns", "tbody tr"), ("proxy", "main h1")):
        page.goto(web.url + "#" + name)
        page.wait_for_selector(there)
        for width in (820, 1024, 1180, 1440):
            page.set_viewport_size({"width": width, "height": 800})
            page.wait_for_timeout(60)
            assert page.evaluate("[...document.querySelectorAll('.cadre, main')].every(e => e.scrollWidth <= e.clientWidth)"), (name, width)
    page.goto(web.url + "#reseau")
    page.wait_for_selector("tr[data-ip='10.0.0.41']")
    assert page.locator("tr[data-ip='10.0.0.41'] .actions button").all_inner_texts() == ["Je le connais", "Fixer l'adresse", "Supprimer", "⋯"]
    assert page.locator(".marque.nouveau").first.bounding_box()["width"] < 90                 # l'étiquette s'étirait sur toute la colonne


def test_ssh_button_leaves_the_name_alone(web):
    """Signalé sur « homenetwork.exemple.lan » : le bouton « >_ » coupait l'adresse."""
    page = web.page("admin", viewport={"width": 1513, "height": 850})

    def change(route):
        out = route.fetch().json()
        out["tiles"][0] |= {"title": "homenetwork", "sub": "homenetwork.exemple.lan", "proxy": "https://homenetwork.exemple.lan", "ssh": {"host": "homenetwork", "user": "root"}}
        route.fulfill(json=out)
    page.route("**/api/dashboard", change)
    page.reload()
    page.wait_for_selector(".tuile .ssh")
    page.wait_for_timeout(200)
    line, button, title = (page.evaluate("""s => { const r = document.createRange(); r.selectNodeContents(document.querySelector(s)); const b = r.getBoundingClientRect(); return [b.left, b.top, b.right, b.bottom]; }""", s)
                           for s in (".tuile .sous", ".tuile .ssh", ".tuile strong"))
    assert line[3] - line[1] < 26 and page.locator(".tuile .sous").first.inner_text() == "homenetwork.exemple.lan"             # sur une ligne
    b = page.locator(".tuile .ssh").bounding_box()
    for text in (line, title):
        assert text[2] <= b["x"] or text[1] >= b["y"] + b["height"], (text, b)
    dot = page.locator(".tuile .point").first.bounding_box()
    assert b["x"] + b["width"] <= dot["x"]
    photo(page, "ssh")


def test_size_of_the_grid(web):
    for i in range(9):
        web.app.dashboard.edit("", {"title": f"Lien {i}", "url": "http://127.0.0.1"}, set())
    page = web.page("admin")
    page.wait_for_selector(".tuile")
    personnaliser(page)
    page.click("text=Disposition")
    for label, value in (("Colonnes", "4"), ("Lignes", "2"), ("Largeur", "220"), ("Hauteur", "160")):
        champ(page, label).fill(value)
    playwright.expect(page.locator(".tuile")).to_have_count(8)          # on voit le résultat pendant la saisie
    valider(page)
    page.wait_for_selector("dialog", state="detached")
    playwright.expect(page.locator(".tuile")).to_have_count(12)         # pour ranger, toutes les tuiles sont là
    page.click("text=Terminé")
    playwright.expect(page.locator(".tuile")).to_have_count(8)
    boxes = [t.bounding_box() for t in page.locator(".tuile").all()]
    assert {(round(b["width"]), round(b["height"])) for b in boxes} == {(220, 160)} and len({b["x"] for b in boxes}) == 4 and len({b["y"] for b in boxes}) == 2
    photo(page, "grille-fixe")
    page.click(".feuilles button:has-text('2')")
    playwright.expect(page.locator(".tuile")).to_have_count(4)
    page.set_viewport_size({"width": 390, "height": 844})
    playwright.expect(page.locator(".tuile")).to_have_count(12)
    assert page.evaluate("document.documentElement.scrollWidth") <= 390
    page.set_viewport_size({"width": 1300, "height": 850})
    for i, grid in enumerate(({"columns": 8}, {"columns": 3, "height": 70}, {"width": 110, "height": 70}, {"columns": 10, "width": 200, "height": 260})):
        web.app.dashboard.set_grid(grid)
        page.reload()
        page.wait_for_selector(".tuile")
        assert page.evaluate("document.documentElement.scrollWidth") <= 1300
        if grid.get("columns", 9) <= 8:
            assert len({round(t.bounding_box()["x"]) for t in page.locator(".tuile").all()}) == grid["columns"]
        photo(page, f"grille-{i}")


def test_choose_the_addresses(web):
    page = web.page("admin")
    page.goto(web.url + "#reseau")
    page.wait_for_selector(".plan")
    cells = page.locator(".plan .case")
    assert cells.count() == 254
    a, b, grid = cells.nth(0).bounding_box(), cells.nth(32).bounding_box(), page.locator(".plan").bounding_box()
    assert cells.nth(0).inner_text() == "1" and a["x"] - grid["x"] == a["y"] - grid["y"] < a["width"] and b["x"] == a["x"] and cells.nth(32).inner_text() == "33"
    page.click("#admin")
    page.click(".menu >> text=Adresses du plan")
    row = page.locator("dialog .ligne input")
    row.first.wait_for()
    assert [x.input_value() for x in row.all()] == ["10.0.0.1", "10.0.0.254"]            # tout le réseau, pas la plage DHCP
    photo(page, "adresses")
    page.click("dialog >> text=Seulement la plage DHCP")
    assert [x.input_value() for x in row.all()] == ["10.0.0.100", "10.0.0.200"]
    page.click("dialog >> text=Tout le réseau 10.0.0.0/24")
    row.nth(0).fill("10.0.0.40")
    row.nth(1).fill("200")
    row.nth(1).blur()
    assert row.nth(1).input_value() == "10.0.0.200"
    page.click("dialog >> text=Ajouter une autre plage")
    row.nth(2).fill("192.168.5.1")
    row.nth(3).fill("254")
    valider(page)
    page.wait_for_selector("dialog", state="detached")
    assert web.app.presence.scope == ["10.0.0.40-10.0.0.200", "192.168.5.0/24"]
    assert page.locator(".plan .case").count() == 161 and page.locator(".plan .case").first.inner_text() == "40" and page.locator(".blocs button").count() == 2
    photo(page, "plan")
    page.click(".blocs >> text=192.168.5.0/24")
    page.wait_for_selector(".plan [data-ip='192.168.5.20']")
    assert "dhcp-range=10.0.0.100,10.0.0.200" in web.app.store.config().text(str(web.tmp / "c"))


def test_under_the_map(web, monkeypatch):
    """Sous les cases : les deux légendes à gauche, la fréquence et la flèche à droite. Rien au-dessus."""
    gate = threading.Event()
    monkeypatch.setattr("homenetwork.presence.neighbours", lambda targets: ({}, set()))
    monkeypatch.setattr("homenetwork.presence.ping_all", lambda ips: (gate.wait(20), {"10.0.0.20": 1.0})[1])
    page = web.page("admin")
    page.goto(web.url + "#reseau")
    page.wait_for_selector(".plan")
    box = lambda s, i=0: page.locator(s).nth(i).bounding_box()  # noqa: E731
    plan, first, last = box(".plan"), box(".plan .case"), box(".plan .case", 31)
    keys = [box(".legende", i) for i in range(3)]
    assert page.locator("main h1").bounding_box()["height"] <= 1 and not page.locator("main >> text=baux en cours,").count()
    assert keys[0]["y"] > plan["y"] + plan["height"] and keys[2]["y"] > keys[1]["y"] > keys[0]["y"] and abs(keys[0]["x"] - first["x"]) < 1 and keys[0]["x"] == keys[1]["x"] == keys[2]["x"]
    choice, arrow = box(".presence select"), box(".presence button")
    assert abs(choice["y"] + choice["height"] / 2 - arrow["y"] - arrow["height"] / 2) < 1 and abs(arrow["x"] + arrow["width"] - last["x"] - last["width"]) < 1 and choice["y"] > plan["y"] + plan["height"]
    button = page.locator("[aria-label='Vérifier maintenant']")
    assert button.inner_text() == "" and button.get_attribute("aria-busy") == "false"
    offset = "parseFloat(getComputedStyle(document.querySelector('.anneau circle')).strokeDashoffset)"
    assert page.locator(".anneau").evaluate("x => getComputedStyle(x).opacity") == "0"
    button.click()
    page.wait_for_selector(".tourne[aria-busy=true]")
    page.wait_for_timeout(400)
    first = page.evaluate(offset)
    page.wait_for_timeout(700)
    assert 100 > first > page.evaluate(offset) >= 6 and page.locator(".anneau.court:not(.fini)").count() == 1                 # il avance, sans se fermer
    if folder := os.environ.get("PHOTOS"):
        b = button.bounding_box()
        page.screenshot(path=os.path.join(folder, "anneau.png"), clip={"x": b["x"] - 330, "y": b["y"] - 20, "width": 400, "height": 80})
    other = web.page("invite")                                                              # un autre écran voit tourner le même passage
    other.goto(web.url + "#reseau")
    other.wait_for_selector(".tourne[aria-busy=true]")
    photo(page, "reseau")
    gate.set()
    page.wait_for_selector(".presence button:not(.tourne)[aria-busy=false]")
    page.wait_for_selector(".anneau:not(.court)", state="attached")
    assert page.evaluate(offset) == 0
    other.wait_for_selector(".presence button:not(.tourne)[aria-busy=false]")
    page.wait_for_selector(".plan [data-ip='10.0.0.20'] .point.up")


def test_hint_at_the_cursor(web):
    web.app.presence.record(["10.0.0.20"], {"10.0.0.20": 1.0}, 1.0)
    page = web.page("admin")
    page.goto(web.url + "#reseau")
    page.wait_for_selector(".plan")
    hint = page.locator(".bulle")

    def on(ip):
        b = page.locator(f".plan [data-ip='{ip}']").bounding_box()
        page.mouse.move(b["x"] + 10, b["y"] + 10)
        return b["x"] + 10, b["y"] + 10
    on("10.0.0.20")
    page.wait_for_timeout(200)
    assert not hint.is_visible()                                                             # traverser le plan n'affiche rien
    on("10.0.0.21")
    page.wait_for_timeout(200)
    x, y = on("10.0.0.20")
    hint.wait_for()
    assert "10.0.0.20" in hint.inner_text() and "pc-bureau" in hint.inner_text() and "bail fixe" in hint.inner_text() and "en ligne, répond en 1 ms" in hint.inner_text()
    b = hint.bounding_box()
    assert 0 < b["x"] - x < 30 and 0 < b["y"] - y < 40
    assert page.locator(".plan .point[title]").count() == 0                                  # pas une seconde bulle, celle du navigateur
    photo(page, "bulle")
    page.evaluate("document.querySelector('.bandeau nav a').click()")
    x, y = on("10.0.0.254")                                                                  # au bord, elle reste dans la fenêtre
    page.wait_for_selector(".bulle:has-text('10.0.0.254')")
    b = hint.bounding_box()
    assert b["x"] + b["width"] <= 1300 and b["y"] + b["height"] <= 850
    page.mouse.move(5, 5)
    hint.wait_for(state="hidden")
    on("10.0.0.20")
    hint.wait_for()
    page.mouse.down()
    page.mouse.up()
    page.wait_for_selector(".fiche")
    assert not hint.is_visible()
    page.keyboard.press("Escape")
    page.mouse.move(5, 5)
    page.locator(".plan .case").first.focus()
    page.keyboard.press("ArrowRight")                                                        # au clavier, elle suit la case
    page.wait_for_selector(".bulle:has-text('10.0.0.2')")
    page.goto(web.url + "#dns")
    page.wait_for_selector("#admin.actif")
    assert hint.count() == 0


def test_move_and_resize_with_the_mouse(web):
    for i in range(9):
        web.app.dashboard.edit("", {"title": f"Lien {i}", "url": "http://127.0.0.1"}, set())
    web.app.dashboard.set_grid({"columns": 4})
    page = web.page("admin")
    page.wait_for_selector(".tuile")
    usual = page.locator(".tuile").first.bounding_box()
    personnaliser(page)
    tile = page.locator(".tuile:has-text('Lien 1')")
    assert page.locator(".tuile").first.bounding_box()["height"] == usual["height"]       # ranger ne change pas la taille des tuiles

    def pull(dx, dy):
        c = tile.locator(".coin").bounding_box()
        x, y = c["x"] + 14, c["y"] + 14
        page.mouse.move(x, y)
        page.mouse.down()
        page.mouse.move(x + dx, y + dy, steps=12)
        photo(page, "etirer")
        with page.expect_response("**/api/dashboard/resize"):
            page.mouse.up()
    pull(usual["width"], usual["height"])
    assert web.app.dashboard.pages[0]["sizes"] == {"perso-2": [2, 2]}
    big = tile.bounding_box()
    assert abs(big["width"] - 2 * usual["width"] - 14.4) < 1 and abs(big["height"] - 2 * usual["height"] - 14.4) < 2
    tile.locator(".principal").focus()
    page.keyboard.press("ArrowRight")
    page.keyboard.press("ArrowLeft")
    outline = tile.evaluate("e => [getComputedStyle(e).outlineStyle, getComputedStyle(e.firstChild).outlineStyle]")
    assert outline == ["solid", "none"]                                                    # le cadre entoure toute la tuile
    photo(page, "selection")

    a, b = tile.bounding_box(), page.locator(".tuile:has-text('photo')").bounding_box()
    page.mouse.move(a["x"] + 60, a["y"] + 60)
    page.mouse.down()
    page.mouse.move(b["x"] + 40, b["y"] + 40, steps=25)
    page.wait_for_timeout(250)
    page.mouse.move(b["x"] + 60, b["y"] + 50, steps=5)
    flying = page.locator(".volante").bounding_box()
    assert abs(flying["x"] - (b["x"] + 60 - 60 + 0)) < 3 and page.locator(".saisie").count() == 1                 # elle suit le pointeur
    photo(page, "deplacer")
    with page.expect_response("**/api/dashboard/order"):
        page.mouse.up()
    assert page.locator(".volante").count() == 0
    order = web.app.dashboard.order
    assert order.index("perso-2") > order.index("perso-9") and len(order) == 12
    # Au repos, un clic sans bouger ne change rien.
    before = list(order)
    tile.locator(".principal").click()
    assert web.app.dashboard.order == before and page.locator(".volante").count() == 0

    page.click("text=Terminé")
    page.reload()
    page.wait_for_selector(".tuile")
    assert abs(tile.bounding_box()["width"] - big["width"]) < 1
    photo(page, "tailles")
    page.set_viewport_size({"width": 700, "height": 850})
    assert page.evaluate("document.documentElement.scrollWidth") <= 700
    page.set_viewport_size({"width": 1300, "height": 850})
    web.app.dashboard.set_grid({"columns": 4, "rows": 2})                                  # feuilles : aucune tuile perdue, aucune qui déborde
    page.reload()
    page.wait_for_selector(".feuilles button")
    seen = []
    for i in range(page.locator(".feuilles button").count()):
        page.locator(".feuilles button").nth(i).click()
        seen += titles(page)
        assert len({round(t.bounding_box()["y"]) for t in page.locator(".tuile").all()}) <= 2
    assert len(seen) == len(set(seen)) == 12
    personnaliser(page)
    tile.locator(".coin").focus()
    with page.expect_response("**/api/dashboard/resize"):
        page.keyboard.press("ArrowLeft")
    assert web.app.dashboard.pages[0]["sizes"] == {"perso-2": [1, 2]}


def test_listen_menus_and_hosts(web, monkeypatch):
    monkeypatch.setattr("homenetwork.web.links", lambda: [{"name": "lo", "up": True, "addresses": ["127.0.0.1/8", "::1/128"]}, {"name": "eth0", "up": True, "addresses": ["10.0.0.2/24"]}, {"name": "eth1", "up": False, "addresses": []}])
    conf, hosts = web.tmp / "c", web.tmp / "hosts"
    conf.write_text(conf.read_text() + "listen-address=127.0.0.1, 10.0.0.2\ninterface=vieille0\nexpand-hosts\n")
    hosts.write_text("127.0.0.1\tlocalhost\n# --- BEGIN PVE ---\n10.0.0.2 HOMENETWORK.maison.lan HOMENETWORK\n# --- END PVE ---\n")
    page = web.page("admin")
    page.goto(web.url + "#reglages")
    page.wait_for_selector("select[aria-label='Interface']")
    assert "absente de cette machine" in page.locator("select[aria-label='Interface'] option:checked").inner_text()
    assert page.locator("select[aria-label=\"Adresse d'écoute\"]").count() == 2
    page.locator("select[aria-label='Interface']").select_option("eth0")
    photo(page, "reglages")
    page.click(".enregistrer >> text=Enregistrer")
    page.wait_for_selector("text=1 modification en attente")
    text = web.app.store.config().text(str(conf))
    assert "interface=eth0\n" in text and "listen-address=127.0.0.1, 10.0.0.2\n" in text       # ligne non touchée, laissée telle quelle
    page.locator("select[aria-label=\"Adresse d'écoute\"]").first.locator("xpath=../button").click()
    page.click("text=Ajouter une interface")
    page.locator("select[aria-label='Interface']").last.select_option("lo")
    page.click(".enregistrer >> text=Enregistrer")
    page.wait_for_selector("text=2 modifications en attente")
    text = web.app.store.config().text(str(conf))
    assert "listen-address=10.0.0.2\n" in text and "interface=eth0\ninterface=lo\n" in text

    page.goto(web.url + "#dns")
    page.click("tr:has-text('écrite par Proxmox') >> text=Rendre modifiable")
    photo(page, "hosts")
    page.locator("dialog button.fort").click()
    page.wait_for_selector("text=3 modifications en attente")
    page.wait_for_selector("tr:has-text('homenetwork'):has-text('repris de') >> text=Modifier")
    assert "PVE" in hosts.read_text() and str(hosts) not in web.app.store.pending
    page.goto(web.url + "#reglages")
    page.wait_for_selector("text=dnsmasq ne lit pas")
    page.click("text=Le lire de nouveau")
    page.wait_for_selector("text=Écrit par Proxmox à chaque démarrage")


def test_service_page(web):
    ago = max(1, min(47, int(time.monotonic() // 60) - 1))                                   # pas plus que la machine : celles de GitHub viennent de démarrer
    start = int((time.monotonic() - ago * 60) * 1e6)
    (web.tmp / "systemctl").write_text(f"#!/bin/sh\necho ActiveState=active\necho ActiveEnterTimestampMonotonic={start}\n")
    for name in ("c", "hosts"):
        os.utime(web.tmp / name, (time.time() - 7200,) * 2)
    page = web.page("admin")
    page.wait_for_selector(".bandeau nav")
    assert not page.locator(".bandeau >> text=Redémarrer").count() and not page.locator(".bandeau >> text=En service").count()
    page.goto(web.url + "#service")
    page.wait_for_selector(".volets h2")
    page.wait_for_selector(f".voyant:has-text('En service depuis {ago} min')")
    assert not page.locator(".alerte").count()
    top = [page.locator(s).first.bounding_box()["y"] for s in (".faits", "button:has-text('Redémarrer')", ".volets", ".journal", ".pied")]
    assert top == sorted(top) and page.locator("button:has-text('Redémarrer')").count() == 1 and page.locator("button:has-text('Redémarrer') .ico").count() == 1
    photo(page, "service")
    (web.tmp / "c").touch()                                                                  # modifié en SSH : redémarrer se propose sur toutes les pages
    page.goto(web.url + "#reseau")
    page.reload()
    page.wait_for_selector(".alerte:has-text('a changé depuis le dernier démarrage') button:has-text('Redémarrer')")
    (web.tmp / "systemctl").write_text("#!/bin/sh\necho ActiveState=inactive\n")
    page.goto(web.url + "#dns")
    page.reload()
    page.wait_for_selector(".alerte:has-text('ne tourne pas') button:has-text('Démarrer')")          # sans bouton dans le bandeau, l'alerte le propose


def test_a_page_left_early_stops(web, monkeypatch):
    """Sur un serveur lent, une page quittée avant sa réponse continuait d'interroger le serveur pour toujours."""
    inner, seen = web.app.wsgi_app, []

    def slow(env, start):
        if env["PATH_INFO"].startswith("/api/"):
            seen.append(env["PATH_INFO"])
            time.sleep(.2)
        return inner(env, start)
    page = web.page("admin")
    page.wait_for_selector(".tuile")
    monkeypatch.setattr(web.app, "wsgi_app", slow)
    for name in ("reseau", "dns", "reseau", "accueil", "reseau", "service", "comptes"):
        page.evaluate(f"location.hash = '#{name}'")
        page.wait_for_timeout(60)
    page.wait_for_selector("h1:has-text('Comptes')")
    page.wait_for_timeout(1500)
    seen.clear()
    page.wait_for_timeout(6000)                                                              # le réseau se relit toutes les 15 s, le journal toutes les 5 s ; les pannes, partout, toutes les 3 s
    assert {x for x in seen} <= {"/api/state", "/api/presence"} and seen.count("/api/presence") <= 3 and page.locator(".bulle").count() == 0


def test_admin_and_account_menus(web):
    page = web.page("admin")
    page.wait_for_selector(".tuile")
    assert page.locator(".bandeau nav a").all_inner_texts() == ["Réseau"]
    page.click("#admin")
    assert page.locator(".menu a").all_inner_texts() == ["DNS", "Proxy", "Réglages", "Fichiers", "Service", "Notifications", "Connexions", "Historique", "Comptes", "Configuration guidée"]
    assert page.locator(".menu button").all_inner_texts() == ["Adresses du plan", "Listes de ports", "Personnaliser l'accueil", "Désactiver l'accueil", "À propos"]
    photo(page, "menu-admin")
    page.click("#admin")                                                                   # un second clic referme
    assert page.locator(".menu").count() == 0
    page.click("#admin")
    page.click(".menu >> text=Réglages")
    page.wait_for_selector("#admin.actif[aria-label$='Réglages']")
    assert page.locator(".menu").count() == 0 and page.locator(".bandeau nav a[aria-current]").count() == 0
    page.click("#moi")
    assert page.locator(".menu p strong").inner_text() == "admin"
    photo(page, "menu-compte")
    page.click(".menu >> text=Mon compte")
    champ(page, "Nom affiché").fill("Nicolas")
    photo(page, "compte")
    valider(page)
    page.wait_for_selector("#moi:has-text('Nicolas')")
    page.click("#moi")
    before = page.evaluate("document.documentElement.dataset.theme")
    page.click(".menu >> text=Passer au thème")
    assert page.evaluate("document.documentElement.dataset.theme") != before
    page.click("#moi")
    page.click(".menu >> text=Changer mon mot de passe")
    champ(page, "Mot de passe actuel").fill("motdepasse-essai")
    champ(page, "Nouveau mot de passe").fill("nouveausecret")
    champ(page, "Encore une fois").fill("nouveausecret")
    valider(page)
    page.wait_for_selector("text=Mot de passe changé")
    assert web.app.users.check("admin", "nouveausecret")
    page.click("#moi")
    page.click(".menu >> text=Se déconnecter")
    page.wait_for_selector("text=Se connecter")
    reader = web.page("invite")                                                            # lecture seule : son nom à lui, quand même
    reader.click("#moi")
    reader.click(".menu >> text=Mon compte")
    champ(reader, "Nom affiché").fill("Invité")
    valider(reader)
    reader.wait_for_selector("#moi:has-text('Invité')")


def test_a_page_stays_open_when_its_session_is_renewed(web, monkeypatch):
    """Un nouveau mot de passe ferme les sessions et rouvre celle-ci. Ce que la page demande juste à ce moment part avec l'ancienne : elle ne se croit pas déconnectée."""
    import time as clock
    page, tab, refused, end = web.page("admin"), web.page("admin"), [], web.app.sessions.end_others

    def slow(*a):
        clock.sleep(.5)
        end(*a)
    monkeypatch.setattr(web.app.sessions, "end_others", slow)
    page.goto(web.url + "#reseau")
    page.wait_for_selector(".plan")
    page.on("response", lambda r: refused.append(r.url) if r.status == 401 else None)
    page.click("#moi")
    page.click(".menu >> text=Changer mon mot de passe")
    champ(page, "Mot de passe actuel").fill("motdepasse-essai")
    champ(page, "Nouveau mot de passe").fill("nouveausecret")
    champ(page, "Encore une fois").fill("nouveausecret")
    page.evaluate("() => { window.essai = setInterval(() => document.dispatchEvent(new Event('visibilitychange')), 50); }")
    valider(page)
    page.wait_for_selector("text=Mot de passe changé")
    page.evaluate("clearInterval(window.essai)")
    page.wait_for_timeout(1500)
    assert refused and page.locator(".bandeau nav").count() and not page.locator("input[name=user]").count()
    page.reload()                                                                          # le nouveau cookie n'a pas été remplacé par l'ancien, rendu par une réponse en retard
    page.wait_for_selector(".bandeau nav")
    tab.reload()                                                                           # l'autre navigateur, lui, est bien déconnecté
    tab.wait_for_selector("text=Se connecter")
    assert not tab.locator(".bandeau nav").count()


def test_home_page_shows_that_the_session_is_over(web):
    page = web.page("admin")
    page.wait_for_selector(".tuile")
    web.app.sessions.end_others(None, "admin")                                             # douze heures ont passé, onglet caché
    page.evaluate("document.dispatchEvent(new Event('visibilitychange'))")
    page.wait_for_selector(".bandeau >> text=Se connecter")                                # plus de menus qui ne mènent nulle part
    assert not page.locator("#moi, .bandeau nav").count() and page.locator(".tuile").count() == 3


def test_dns_page_shows_every_kind_of_record(web):
    """Un seul enregistrement sans adresse IPv4 (TXT, MX, alias vers l'extérieur…) et la page entière laissait place à une erreur."""
    lines = {"txt-record=essai.maison.lan,\"bonjour\"": "essai", "mx-host=maison.lan,nas.maison.lan,10": "maison.lan", "srv-host=_x._tcp.maison.lan,nas.maison.lan,80": "_x._tcp", "cname=blog.maison.lan,ailleurs.example.org": "blog",
             "address=/pub.example.org/10.0.0.50": "pub.example.org", "address=/rien.example.org/": "rien.example.org", "host-record=v6.maison.lan,fd00::5": "v6", "host-record=tv.maison.lan,10.0.0.41": "tv"}
    conf = web.tmp / "c"
    conf.write_text(conf.read_text() + "\n".join(lines) + "\n")
    page = web.page("admin")
    page.goto(web.url + "#dns")
    page.wait_for_selector("main h1")
    shown = page.locator("main tbody tr td:first-child").all_inner_texts()
    assert page.locator("main .erreur:visible").count() == 0 and [x for x in lines.values() if not any(x in name for name in shown)] == []
    page.locator("main tbody tr:has-text('10.0.0.41')").first.click(button="right")           # une adresse : son menu
    page.wait_for_selector(".menu")
    page.keyboard.press("Escape")
    page.locator("main tbody tr:has-text('essai')").first.click(button="right")               # pas d'adresse : rien à proposer
    assert page.locator(".menu").count() == 0


def test_ports_from_the_right_click(web, monkeypatch):
    state = {22: "open", 80: "closed", 443: "silent", 8006: "open"}
    monkeypatch.setattr("homenetwork.ports.probe", lambda ip, port: (state.get(port, "closed"), 1.2 if state.get(port) == "open" else None))
    web.app.presence.record(["10.0.0.20"], {"10.0.0.20": 1.0}, 1.0)
    page = web.page("admin")
    page.goto(web.url + "#reseau")
    brick = page.locator(".plan [data-ip='10.0.0.20']")
    brick.click(button="right")
    page.click(".menu >> text=Surveiller des ports")
    page.locator("dialog select").select_option(label="Proxmox : 22, 8006")
    page.locator("dialog select").select_option(label="Site web : 80, 443")
    assert page.locator(".etiquette").count() == 4
    page.click("dialog [aria-label='Retirer le port 443']")
    page.fill("dialog .ports input", "70000")
    page.click("dialog .ports >> text=Ajouter")
    page.wait_for_selector("dialog >> text=n'est pas un port")
    page.fill("dialog .ports input", "5000-5001")                                          # pas besoin de cliquer sur « Ajouter »
    photo(page, "ports")
    valider(page)
    page.wait_for_selector("dialog", state="detached")
    assert web.app.ports.hosts == {"10.0.0.20": [22, 80, 5000, 5001, 8006]}
    page.wait_for_selector(".plan .case.port-ferme[data-ip='10.0.0.20']")
    brick.click(button="right")
    rows = page.locator(".menu .port[data-port]")
    rows.first.wait_for()
    assert [" ".join(t.split()) for t in rows.all_inner_texts()][:2] == ["SSH 22 ouvert, 1.2 ms ×", "HTTP 80 fermé depuis moins d'une minute ×"]
    assert page.locator(".menu > :last-child .port, .menu > .port:last-child").count() == 1            # tout en bas du menu
    assert rows.nth(0).locator(".point.up").count() == 1 and rows.nth(1).locator(".point.ferme").count() == 1
    photo(page, "menu-ports")
    state[80] = "open"
    rows.nth(1).locator(".tester").click()
    page.wait_for_selector(".menu .port[data-port='80'] .point.up")                        # testé, menu toujours ouvert
    for port in (5000, 5001):
        page.click(f".menu .port[data-port='{port}'] .oter")
        page.wait_for_selector(f".menu .port[data-port='{port}']", state="detached")
    assert web.app.ports.hosts == {"10.0.0.20": [22, 80, 8006]}
    page.keyboard.press("Escape")
    page.wait_for_selector(".plan .case.port-ferme", state="detached")
    brick.click()
    page.wait_for_selector(".fiche >> text=Proxmox (8006)")
    page.click(".fiche >> text=Fermer")

    page.goto(web.url + "#dns")                                                             # depuis n'importe quelle page
    page.wait_for_selector("#admin.actif")
    page.click("#admin")
    page.click(".menu >> text=Listes de ports")
    page.click("text=Ajouter une liste")
    champ(page, "Nom").fill("Domotique")
    page.locator("dialog").last.locator(".ports input").fill("1883 8123")
    valider(page)
    page.wait_for_selector("dialog li:has-text('Domotique'):has-text('Home Assistant 8123')")
    photo(page, "listes")
    page.click("dialog li:has-text('Windows') >> text=Supprimer")
    page.locator("dialog").last.locator("button.danger").last.click()
    page.wait_for_selector("dialog li:has-text('Windows')", state="detached")
    assert [p["name"] for p in web.app.ports.presets][-1] == "Domotique" and len(web.app.ports.presets) == 7

    reader = web.page("invite")
    reader.goto(web.url + "#reseau")
    reader.locator(".plan [data-ip='10.0.0.20']").click(button="right")
    reader.locator(".menu .port").first.wait_for()
    assert reader.locator(".menu .oter").count() == 0 and not reader.locator(".menu >> text=Ajouter ou retirer").count()
    reader.locator(".menu .tester").first.click()
    reader.wait_for_selector(".menu .port[data-port='22'] .point.up")
    small = web.page("admin", viewport={"width": 390, "height": 844}, has_touch=True, is_mobile=True)
    small.goto(web.url + "#reseau")
    small.wait_for_selector(".plan")
    small.click("#moi")
    photo(small, "telephone")


def test_password_asked_again(web, monkeypatch):
    def later():
        """Dix minutes ont passé depuis la connexion."""
        for x in web.app.sessions.open.values():
            x["sure"] = 0
    page, other = web.page("admin"), web.page("admin")
    page.goto(web.url + "#comptes")
    page.click("text=Ajouter un compte")
    champ(page, "Identifiant").fill("camille")
    champ(page, "Mot de passe").fill("une phrase de camille")
    later()
    valider(page)
    page.wait_for_selector("text=Confirmez votre mot de passe")
    photo(page, "confirmer")
    page.locator("dialog").last.locator("text=Annuler").click()                             # rien n'est perdu : le formulaire est toujours là
    page.locator("dialog").nth(1).wait_for(state="detached")
    page.wait_for_selector("dialog button[type=submit]:enabled")
    assert page.locator("dialog .erreur:visible").count() == 0 and not web.app.users.get("camille")
    valider(page)
    page.wait_for_selector("text=Confirmez votre mot de passe")
    champ(page, "Mot de passe de").fill("pas le bon")
    valider(page)
    page.wait_for_selector("text=Mot de passe incorrect.")
    champ(page, "Mot de passe de").fill("motdepasse-essai")
    valider(page)
    page.wait_for_selector("td:has-text('camille')")
    page.locator("dialog").wait_for(state="detached")

    later()                                                                                 # ce qui n'est pas du JSON passe par un autre chemin
    page.goto(web.url + "#service")
    page.click("text=Exporter la configuration")
    for i in (0, 1):
        page.locator("dialog input").nth(i).fill("une phrase de passe")
    valider(page)
    page.wait_for_selector("text=Confirmez votre mot de passe")
    champ(page, "Mot de passe de").fill("motdepasse-essai")
    with page.expect_download():
        valider(page)

    page.click("#moi")
    page.click(".menu >> text=Mon compte")
    page.wait_for_selector("text=Ouvert aussi sur")
    photo(page, "compte-sessions")
    page.click("text=Fermer cette session")
    page.wait_for_selector("text=Autres sessions fermées.")
    other.goto(web.url + "#dns")
    other.reload()
    other.wait_for_selector("input[name=user]")

    summary = web.app.imports.open
    monkeypatch.setattr(web.app.imports, "open", lambda *a: {**summary(*a), "programs": ["dhcp-script=/usr/local/bin/bail.sh"], "others": ["/data/noms"]})
    path = web.tmp / "x.json"
    path.write_bytes(backup.export(web.app.store, "une phrase de passe")[1])
    page.click("text=Importer une configuration")
    page.set_input_files("dialog input[type=file]", str(path))
    champ(page, "Phrase de passe").fill("une phrase de passe")
    valider(page)
    page.wait_for_selector("text=dhcp-script=/usr/local/bin/bail.sh")
    photo(page, "import-programmes")


def test_dnsmasq_version(web, monkeypatch):
    p, asked = web.app.package, []
    base = {"version": "2.90", "package": "2.90-4~deb12u1", "managed": True, "system": "Debian GNU/Linux 12 (bookworm)", "checked": 1798650000, "warn": "", "found": {}, "step": "", "error": "", "last": None}
    found = {"version": "2.90-4~deb12u2", "security": True, "tried": True, "problem": "", "notes": "dnsmasq (2.90-4~deb12u2)\n  * CVE-2026-0001", "others": []}
    now = dict(base)
    monkeypatch.setattr(p, "status", lambda: dict(now))
    monkeypatch.setattr(p, "available", lambda: now["found"])

    def launch(work, *args):
        asked.append(work.__name__)
        now.update(step="Lecture des dépôts…" if work.__name__ == "check" else "Installation : dnsmasq redémarre…")
    monkeypatch.setattr(p, "launch", launch)
    page = web.page("admin")
    page.goto(web.url + "#service")
    card = page.locator(".maj:has-text('Version de dnsmasq')")
    card.locator("text=C'est la plus récente").wait_for()
    assert not page.locator("#admin.pastille").count()
    card.locator("text=Rechercher une mise à jour").click()
    card.locator("text=Lecture des dépôts…").wait_for()
    now.update(step="", found=found)
    card.locator("text=La 2.90-4~deb12u2 est disponible.").wait_for()
    page.wait_for_selector(".alerte:has-text('Mise à jour de sécurité de dnsmasq')")
    page.wait_for_selector("#admin.pastille")
    photo(page, "dnsmasq-disponible")
    card.locator("text=Mettre à jour dnsmasq").click()
    photo(page, "dnsmasq-confirmer")
    page.locator("dialog button.fort").click()
    card.locator("text=Installation : dnsmasq redémarre…").wait_for()
    photo(page, "dnsmasq-en-cours")
    now.update(step="", found={}, version="2.90", package="2.90-4~deb12u2", last={"time": 1798651000, "ok": True, "from": "a", "to": "b", "user": "admin", "text": "dnsmasq est passé de 2.90-4~deb12u1 à 2.90-4~deb12u2.", "log": ""})
    card.locator("text=dnsmasq est passé de").wait_for()
    page.locator(".alerte:has-text('dnsmasq')").wait_for(state="detached")
    assert asked == ["check", "update"]
    now.update(found={**found, "problem": "dnsmasq refuse cette configuration : bad option (ligne 3 de /etc/dnsmasq.conf)"})
    page.reload()
    card.locator("text=Elle ne veut pas de votre configuration.").wait_for()
    assert not card.locator("text=Mettre à jour dnsmasq").count()


def test_double_authentication(web, monkeypatch):
    import time as clock

    from homenetwork import otp
    ahead = [0]
    real = clock.time
    monkeypatch.setattr(otp.time, "time", lambda: real() + ahead[0])

    def code(secret):
        """Le code suivant : chacun ne sert qu'une fois."""
        ahead[0] += 30
        return otp.code(secret, int(clock.time()) // 30)
    page = web.page("admin")
    page.click("#moi")
    page.click(".menu >> text=Double authentification")
    page.wait_for_selector(".qr")
    photo(page, "otp-activer")
    secret = page.locator(".secret-otp code").inner_text().replace(" ", "")
    if cv2 := pytest.importorskip("cv2") if os.environ.get("PHOTOS") else None:       # lu à l'écran, comme par un téléphone
        shot = str(web.tmp / "qr.png")
        page.locator(".qr").screenshot(path=shot)
        read = cv2.QRCodeDetector().detectAndDecode(cv2.resize(cv2.imread(shot), None, fx=3, fy=3))[0]
        assert read.startswith("otpauth://totp/HomeNetwork") and f"secret={secret}" in read
    page.fill("dialog input[name=code]", "000000")                                          # le sixième chiffre valide tout seul
    page.wait_for_selector("text=Code incorrect.")
    page.fill("dialog input[name=code]", code(secret))
    page.wait_for_selector("text=Double authentification activée.")
    page.click("#moi")
    page.click(".menu >> text=Mon compte")
    page.wait_for_selector(".faits >> text=Active depuis le")
    page.keyboard.press("Escape")

    page.click("#moi")
    page.click(".menu >> text=Se déconnecter")
    page.click("text=Se connecter")
    page.fill("input[name=user]", "admin")
    page.fill("input[name=password]", "pas le bon mot")
    page.click("button.fort")
    page.wait_for_selector("text=Identifiant ou mot de passe incorrect.")
    page.fill("input[name=password]", "motdepasse-essai")
    page.keyboard.press("Enter")
    page.wait_for_selector("input[name=code]")
    assert not page.locator("input[name=password]").is_visible() and page.locator(".erreur:visible").count() == 0
    photo(page, "otp-connexion")
    page.keyboard.type("123")
    page.keyboard.press("Enter")
    page.wait_for_selector("text=Code incorrect.")
    page.keyboard.type(code(secret))                                                       # le champ a gardé la main
    page.wait_for_selector(".bandeau nav")

    for x in web.app.sessions.open.values():
        x["sure"] = 0
    page.goto(web.url + "#comptes")
    page.wait_for_selector("tr:has-text('admin') >> text=Double authentification")
    page.locator("tr:has-text('invite')").locator("text=Modifier").click()
    valider(page)
    page.wait_for_selector("text=Confirmez avec un code")
    photo(page, "otp-confirmer")
    page.locator("dialog").last.locator("input[name=code]").fill(code(secret))
    page.wait_for_selector("text=Compte modifié.")

    page.click("#moi")
    page.click(".menu >> text=Double authentification")
    page.wait_for_selector("text=Désactiver la double authentification ?")
    photo(page, "otp-desactiver")
    page.fill("dialog input[name=code]", code(secret))
    page.wait_for_selector("text=Double authentification désactivée.")
    assert not web.app.users.get("admin")["otp"]
    small = web.page("invite", viewport={"width": 390, "height": 844}, has_touch=True, is_mobile=True)      # sur le téléphone lui-même
    small.click("#moi")
    small.click(".menu >> text=Double authentification")
    small.wait_for_selector("text=Ouvrir dans l'application")
    assert small.evaluate("document.documentElement.scrollWidth <= document.documentElement.clientWidth") and small.locator(".tactile a").get_attribute("href").startswith("otpauth://totp/")
    photo(small, "otp-telephone")


@pytest.fixture
def neuf(web, monkeypatch):
    """Le même serveur, comme au premier démarrage : l'assistant n'a pas encore été vu."""
    monkeypatch.setattr(guided, "main_card", lambda: {"name": "eth0", "address": "10.0.0.2/24", "gateway": "10.0.0.1"})
    web.rivals = [{"server": "10.0.0.1", "offered": "10.0.0.34"}]
    monkeypatch.setattr(guided, "rivals", lambda: list(web.rivals))
    web.app.dashboard.enable(False)
    web.app.guide.saved = {"mode": "", "steps": {}, "done": False}
    return web


def etape(page, name):
    page.wait_for_function("n => document.querySelector('.avancee .ici') && document.querySelector('.avancee .ici').textContent.includes(n)", arg=name)


def test_guided_setup_simple(neuf):
    web, page = neuf, neuf.page()
    web.login(page, "admin")
    page.click(".langues >> text=Français")                                                    # ouvert tout seul après la connexion ; la langue d'abord
    page.click(".mode:has-text('Simple')")
    etape(page, "Noms et Internet")
    assert page.locator(".avancee li").count() == 6 and not page.locator("text=Options avancées").count()
    photo(page, "guide-noms")
    page.fill(".guide label.champ:has-text('Domaine local') input", "chez.local")
    page.click("text=Continuer")
    page.wait_for_selector(".guide .erreur:has-text('Évitez')")
    page.fill(".guide label.champ:has-text('Domaine local') input", "chez.lan")
    page.click(".reponses >> text=Un autre")
    page.fill(".sous-choix input", "9.9.9.9 1.1.1.1")
    page.click("text=Continuer")
    etape(page, "Adresses")
    page.reload()                                                                              # une page rechargée garde l'étape et ce qui est fait
    etape(page, "Adresses")
    page.click(".avancee >> text=Noms et Internet")
    etape(page, "Noms et Internet")
    assert page.input_value(".sous-choix input") == "9.9.9.9, 1.1.1.1"
    page.click("text=Continuer")
    etape(page, "Adresses")
    page.fill(".guide label.champ:has-text('Première adresse') input", "10.0.0.120")
    page.click("text=Continuer")
    etape(page, "Reverse proxy")
    page.click("text=Oui, j'utilise Nginx Proxy Manager")
    assert page.locator(".guide label.champ:has-text('Adresse IP') input").is_visible()
    page.click("text=Passer cette étape")
    etape(page, "Page d'accueil")
    page.click("text=Oui, l'afficher")
    page.click("text=Continuer")
    etape(page, "Votre compte")
    page.click("text=Continuer")
    etape(page, "Mise en service")
    page.wait_for_selector("text=10.0.0.1 distribue encore des adresses.")
    photo(page, "guide-fin")
    assert "chez.lan" not in (web.tmp / "c").read_text() and not page.locator("#attentes").is_visible()
    page.click(".guide .btn.fort")                                                       # la box répond encore : on demande d'abord
    page.wait_for_selector("dialog >> text=Mettre en service quand même ?")
    page.keyboard.press("Escape")
    page.wait_for_selector("dialog", state="detached")
    assert "chez.lan" not in (web.tmp / "c").read_text() and not page.locator(".guide .erreur").is_visible()
    web.rivals.clear()
    page.click("text=Vérifier de nouveau")
    page.wait_for_selector("text=Aucun autre serveur DHCP ne répond")
    page.click(".guide .btn.fort")
    page.wait_for_selector(".suites")
    text = (web.tmp / "c").read_text()
    assert "domain=chez.lan" in text and "dhcp-range=10.0.0.120,10.0.0.200" in text and "server=9.9.9.9" in text and "10.0.0.20,pc-bureau" in text
    assert web.app.guide.status() == "" and web.app.guide.saved["steps"]["proxy"] == "passe" and web.app.dashboard.enabled
    page.goto(web.url)
    page.wait_for_selector(".tuile")


def test_guided_setup_advanced_and_skipping_it(neuf):
    web, page = neuf, neuf.page()
    web.login(page, "admin")
    page.click(".langues >> text=Français")
    page.click(".mode:has-text('Avancé')")
    etape(page, "Écoute")
    assert page.locator(".avancee li").count() == 9
    page.click("text=Passer cette étape")
    etape(page, "Noms et Internet")
    page.wait_for_selector("text=Options avancées")
    page.click("text=Revenir au mode simple")
    page.wait_for_function("() => document.querySelectorAll('.avancee li').length === 6")
    page.click("text=Passer au mode avancé")
    page.wait_for_function("() => document.querySelectorAll('.avancee li').length === 9")
    page.click(".avancee >> text=Plan du réseau")
    etape(page, "Plan du réseau")
    page.click("text=Continuer")
    etape(page, "Reverse proxy")
    assert web.app.presence.scope
    page.click(".avancee >> text=Notifications")
    page.click(".guide [data-canal=webhook] >> text=Webhook")
    page.fill(".guide label.champ:has-text('Adresse du webhook') input", web.hook)
    page.click("text=Continuer")
    etape(page, "Votre compte")
    assert web.app.watch.settings()["channels"]["webhook"]["url"] == web.hook
    page.click("text=Activer la double authentification")
    page.wait_for_selector("dialog input[name=code]")
    page.keyboard.press("Escape")
    page.goto(web.url + "#reseau")                                                             # quitté en route : un rappel, et on reprend
    page.click("#alertes >> text=Reprendre")
    page.click(".mode:has-text('Avancé')")
    etape(page, "Noms et Internet")                                                            # la première étape ni faite ni passée
    page.click("text=Passer tout le reste")
    valider(page) if page.locator("dialog button[type=submit]").count() else page.locator("dialog button.fort").click()
    page.wait_for_function("() => location.hash === '#reseau'")
    assert web.app.guide.status() == "" and not web.app.store.labels
    page.reload()
    page.wait_for_selector(".bandeau nav")
    assert not page.locator("text=configuration guidée n'est pas terminée").count()
    page.click("#admin")
    page.click(".menu >> text=Configuration guidée")
    page.wait_for_selector(".mode")
    small = web.page(viewport={"width": 390, "height": 844}, has_touch=True, is_mobile=True)
    web.login(small, "admin")
    for step in ("ecoute", "noms", "dhcp", "surveillance", "proxy", "accueil", "alertes", "compte", "fin"):
        small.goto(web.url + "#assistant/" + step)
        small.wait_for_selector(".guide form h1")
        assert small.evaluate("document.documentElement.scrollWidth <= document.documentElement.clientWidth"), step


def test_language_and_colours(neuf):
    web, page = neuf, neuf.page()
    web.login(page, "admin")
    page.wait_for_selector(".langues button")
    assert page.locator(".langues button").all_inner_texts() == ["English", "Français", "Español", "Italiano", "Deutsch", "Português"]
    page.click(".langues >> text=Deutsch")
    page.wait_for_selector(".mode >> text=Einfach")                                            # la page est revenue, en allemand
    assert page.locator("html").get_attribute("lang") == "de" and web.app.guide.saved["lang"]
    page.click(".themes >> text=Violett")
    page.wait_for_function("() => document.documentElement.dataset.couleur === 'violet'")
    page.click("text=Sprache ändern")
    page.click(".langues >> text=Español")
    page.wait_for_selector(".mode >> text=Avanzado")
    page.click("text=Omitir todo")
    page.locator("dialog button.fort").click()
    page.wait_for_function("() => location.hash === '#reseau'")
    page.click("#moi")                                                                          # changer d'avis plus tard : le menu à son nom
    page.click(".menu >> text=Idioma y colores")
    assert page.locator("dialog input[type=radio]:checked").get_attribute("value") == "violet"
    page.click("dialog >> text=Turquesa")                                                       # essayé tout de suite, rendu si on ferme
    assert page.locator("html").get_attribute("data-couleur") == "turquoise"
    page.keyboard.press("Escape")
    page.wait_for_function("() => document.documentElement.dataset.couleur === 'violet'")
    page.click("#moi")
    page.click(".menu >> text=Idioma y colores")
    page.locator("dialog select").first.select_option("pt")
    page.click("dialog >> text=Verde")
    photo(page, "langue-et-couleurs")
    valider(page)
    page.wait_for_selector("nav >> text=Rede")
    me = web.app.users.get("admin")
    assert (me["lang"], me["color"]) == ("pt", "vert") and web.app.look.lang == "es"           # pour lui, pas pour tout le serveur
    # Un autre navigateur : la page de connexion suit le serveur, et a son propre menu
    other = web.page()
    other.wait_for_selector("select.langue")
    assert other.locator("html").get_attribute("lang") == "es" and other.locator("html").get_attribute("data-couleur") == "violet"
    other.select_option("select.langue", "it")
    other.wait_for_selector("text=Nome utente")
    photo(other, "connexion-italien")
    web.login(other, "invite")
    other.wait_for_selector("nav >> text=Rete")
    other.wait_for_function("() => document.documentElement.lang === 'it'")
    assert web.app.users.get("invite")["lang"] == "it"                                          # la langue choisie en se connectant devient celle du compte


def test_every_language_fits(web):
    sizes = [web.page("admin"), web.page("admin", viewport={"width": 375, "height": 800}, has_touch=True, is_mobile=True)]
    for lang in ("en", "es", "it", "de", "pt"):
        web.app.users.look("admin", {"lang": lang})
        for page in sizes:
            page.goto(web.url + "#accueil")
            page.reload()
            page.wait_for_function("l => document.documentElement.lang === l && document.querySelector('.tuile')", arg=lang)
            for name in PAGES:
                page.goto(web.url + "#" + name)
                page.wait_for_selector("main h1, main h2, .tuile")
                page.wait_for_timeout(80)
                assert page.evaluate("document.documentElement.scrollWidth <= document.documentElement.clientWidth"), (lang, name, page.viewport_size)


def test_every_theme_is_readable(web):
    page = web.page("admin")
    seen = set()
    for color in look.COLORS:
        web.app.users.look("admin", {"color": color})
        for theme in ("dark", "light"):
            page.goto(web.url + "#service")
            page.evaluate(f"localStorage.setItem('theme', '{theme}')")
            page.reload()
            page.wait_for_selector("main .btn.fort")
            page.wait_for_function("c => document.documentElement.dataset.couleur === c", arg=color)
            body, block, at = page.locator("html"), page.locator("main .maj").first, lambda s: page.locator(s).first
            got = {"titre": contrast(page, at("main h1, main h2"), body), "texte": contrast(page, at("main .maj p"), block), "discret": contrast(page, at("main .maj .faible"), block),
                   "bouton": contrast(page, at("main .btn.fort"), at("main .btn.fort")), "nom": contrast(page, at(".bandeau .titre"), at(".bandeau")), "menu": contrast(page, at(".bandeau nav a"), at(".bandeau")),
                   "pied": contrast(page, at("footer a, .pied a"), body)}
            assert min(got.values()) >= 4.5, (color, theme, got)
            seen.add(page.evaluate("getComputedStyle(document.querySelector('main .btn.fort')).backgroundColor"))
            photo(page, f"theme-{color}-{theme}")
    assert len(seen) == 2 * len(look.COLORS)


def test_update_channel(web, monkeypatch):
    """Choix du canal, puis retour à la version stable, sur ordinateur et au téléphone."""
    u, did = web.app.updater, []
    now = {"version": "9.0.0", "beta": False, "channel": "stable", "stable": None, "repo": "r", "latest": {"version": "9.0.0", "checked": 1798651000, "notes": ""},
           "available": "", "previous": "", "last": None, "busy": False}

    def choose(channel):
        did.append(channel)
        now.update(channel=channel, available="9.1.0-beta.1" if channel == "early" else "", latest={"version": "9.1.0-beta.1", "checked": 1798651000, "notes": "- New\n\n### Français\n\n- Nouveau"})
    monkeypatch.setattr(u, "status", lambda: dict(now))
    monkeypatch.setattr(u, "choose", choose)
    monkeypatch.setattr(u, "back_to_stable", lambda: did.append("retour") or "9.0.0")
    page = web.page("admin")
    page.goto(web.url + "#service")
    box = page.locator(".maj:has-text('Mise à jour de HomeNetwork')")
    box.locator(".choix [aria-pressed=true]:has-text('Stable')").wait_for()
    box.locator("text=Early adopter").first.click()
    page.click("dialog >> text=Annuler")
    assert not did
    box.locator(".choix >> text=Early adopter").click()
    page.click("dialog >> text=Devenir early adopter")
    box.locator("text=La version 9.1.0-beta.1 est disponible").wait_for()
    assert did == ["early"] and box.locator(".choix [aria-pressed=true]").inner_text() == "Early adopter"
    photo(page, "canal-early")
    now.update(version="9.1.0-beta.1", beta=True, available="", stable={"version": "9.0.0", "time": 1798651000})
    page.reload()
    box.locator("text=version d'essai").first.wait_for()
    box.locator(".choix >> text=Stable").click()                                            # sans question : rien n'est installé ni perdu
    box.locator("text=La prochaine version stable la remplacera").wait_for()
    box.locator("text=Revenir à la stable 9.0.0").click()
    page.wait_for_selector("dialog >> text=comptes et mots de passe compris")
    photo(page, "canal-retour")
    page.click("dialog >> text=Revenir et redémarrer")
    page.wait_for_selector("dialog >> text=Passage à la version 9.0.0")
    assert did == ["early", "stable", "retour"]
    small = web.page("admin", viewport={"width": 390, "height": 844}, has_touch=True, is_mobile=True)
    small.goto(web.url + "#service")
    small.locator(".maj .choix").wait_for()
    assert small.evaluate("document.documentElement.scrollWidth <= document.documentElement.clientWidth")
    small.locator(".maj .choix").scroll_into_view_if_needed()
    photo(small, "canal-telephone")
