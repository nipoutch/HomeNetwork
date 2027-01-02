"""Langues et couleurs : fichiers complets, langue de départ, choix de chacun, script SSH traduit."""
import json
import os
import re
import subprocess
import sys

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path[:0] = [ROOT, os.path.join(ROOT, "outils")]
import langues  # noqa: E402
from homenetwork import lang, look, shell  # noqa: E402
from homenetwork.web import create_app  # noqa: E402

FOLDER = os.path.join(ROOT, "homenetwork", "static", "lang")
PASSWORD = "motdepasse-essai"


@pytest.fixture
def make(tmp_path, monkeypatch):
    """Le serveur tel qu'il s'installe : en anglais, contrairement aux autres essais (conftest.py)."""
    monkeypatch.setattr(lang, "FRESH", "en")
    monkeypatch.setattr(look, "FRESH", "en")

    def build(**files):
        (tmp_path / "c").write_text("domain=home.lan\n")
        (tmp_path / "hosts").write_text("127.0.0.1 localhost\n")
        ctl = tmp_path / "systemctl"
        ctl.write_text("#!/bin/sh\necho ActiveState=active\n")
        ctl.chmod(0o755)
        (tmp_path / "state").mkdir(exist_ok=True)
        for name, text in files.items():
            (tmp_path / "state" / f"{name}.json").write_text(text)
        app = create_app({"dnsmasq_conf": str(tmp_path / "c"), "conf_dir": "", "hosts": str(tmp_path / "hosts"), "state_dir": str(tmp_path / "state"), "systemctl": str(ctl)})
        for name, role in (("admin", "admin"), ("guest", "lecture")):
            if not any(u["name"] == name for u in app.users.list()):
                app.users.create(name, PASSWORD, role)
        return app
    yield build
    lang.use("")
    lang.set_default("fr")


def enter(app, name="admin", language=""):
    c = app.test_client()
    c.environ_base["HTTP_X_REQUESTED_WITH"] = "homenetwork"
    if language:
        c.environ_base["HTTP_X_LANGUAGE"] = language
    r = c.post("/api/login", json={"user": name, "password": PASSWORD})
    assert r.status_code == 200, r.json
    return c


@pytest.mark.parametrize("name", lang.LANGS)
def test_every_text_is_translated(name):
    with open(os.path.join(FOLDER, f"{name}.json"), encoding="utf-8") as f:
        assert langues.problems(name, json.load(f), langues.used()) == []


def test_nothing_is_left_in_french(tmp_path, monkeypatch):
    """« {0} jours » et « ou » ont longtemps été écrits tels quels, dans toutes les langues."""
    assert langues.forgotten() == []
    (tmp_path / "static").mkdir()
    for js in ("lang", "app", "terminal", "theme"):
        (tmp_path / "static" / f"{js}.js").write_text('h("p", {}, _("bon"), a.join(" ou "), `${n} jours`, "jamais traduit, hélas", ".plan .case", "sous petit");\n' if js == "app" else "", encoding="utf-8")
    (tmp_path / "x.py").write_text('several(n, T("{0} jour"), "{0} jours")\n')
    monkeypatch.setattr(langues, "ROOT", str(tmp_path))
    assert [x.split(" : ")[1].removesuffix(" n'est pas dans _()") for x in langues.forgotten()] == ["«  ou  »", "«  jours »", "« jamais traduit, hélas »", "'{0} jours' n'est pas dans T()"]


def test_the_same_languages_everywhere():
    with open(os.path.join(ROOT, "homenetwork", "static", "lang.js"), encoding="utf-8") as f:
        shown = dict(re.findall(r'(\w\w): "(\w+)"', re.search(r"const LANGS = \{(.*?)\}", f.read())[1]))
    assert shown == lang.LANGS and {n[:-5] for n in os.listdir(FOLDER)} == set(lang.LANGS)


def test_the_check_finds_mistakes():
    keys = ["{0} bail", "Compte $COMPTE créé."]
    good = {"{0} bail": "{0} lease", "Compte $COMPTE créé.": "Account $COMPTE created."}
    assert langues.problems("en", good, keys) == []
    for bad in ({**good, "{0} bail": "lease"}, {**good, "{0} bail": ""}, {**good, "vieux": "old"}, {"{0} bail": "{0} lease"}, {**good, "Compte $COMPTE créé.": "Account created."},
                {**good, "Compte $COMPTE créé.": 'Account "$COMPTE" created.'}, {**good, "{0} bail": "{0} lease "}):
        assert len(langues.problems("en", bad, keys)) == 1, bad


def test_a_new_server_starts_in_english(make):
    app = make()
    c = app.test_client()
    assert b'<html lang="en"' in c.get("/").data
    c.environ_base["HTTP_X_REQUESTED_WITH"] = "homenetwork"
    assert c.post("/api/login", json={"user": "admin", "password": "x"}).json["error"] == "Wrong username or password."
    assert enter(app).get("/api/state").json["look"] == {"lang": "en", "color": "orange"}


@pytest.mark.parametrize("files", [{"running": '{"version": "2.7.0", "time": 1}'}, {"presence": "{}"}])
def test_a_server_already_in_use_stays_in_french(make, tmp_path, files):
    app = make(**files)
    (tmp_path / "state" / "running.json").write_text('{"version": "2.8.1"}')                      # mis à jour, puis relancé
    assert make().look.lang == "fr"
    assert b'<html lang="fr"' in app.test_client().get("/").data
    assert app.test_client().get("/api/me").json["error"] == "Connectez-vous."


def test_a_new_server_does_not_change_language_by_itself(make):
    """Rien n'a été choisi, mais une page a servi à changer l'intervalle : ce n'est pas un ancien serveur."""
    assert enter(make()).post("/api/presence/interval", json={"interval": 300}).status_code == 200
    assert enter(make()).get("/api/state").json["look"]["lang"] == "en"


@pytest.mark.parametrize("saved", ["", "[]", "{", '{"lang": "xx", "color": 3}', '{"lang": "../../etc/passwd"}'])
def test_a_damaged_choice_is_ignored(make, saved):
    assert enter(make(interface=saved)).get("/api/state").json["look"] == {"lang": "en", "color": "orange"}


def test_each_page_gets_its_own_language(make):
    app = make()
    said = {n: enter(app, language=n).post("/api/dns", json={"type": "A", "fields": {"name": "nas", "ip": "x"}}).json["error"] for n in lang.LANGS}
    assert len(set(said.values())) == len(lang.LANGS) and said["fr"].startswith("L'adresse") and all("x" in t and "{" not in t for t in said.values()), said
    assert enter(app, language="xx").post("/api/setup", json={"mode": "x"}).json["error"] == enter(app, language="en").post("/api/setup", json={"mode": "x"}).json["error"]


def test_everyone_chooses_and_the_administrator_chooses_for_the_server(make, tmp_path):
    app = make()
    admin, guest = enter(app), enter(app, "guest")
    assert guest.post("/api/me/look", json={"lang": "de", "color": "vert", "everyone": True}).status_code == 200                # pas administrateur : pour lui seul
    state = guest.get("/api/state").json
    assert (state["user"]["lang"], state["user"]["color"]) == ("de", "vert") and state["look"] == {"lang": "en", "color": "orange"}
    assert admin.post("/api/me/look", json={"lang": "it"}).status_code == 200
    assert admin.get("/api/state").json["look"]["lang"] == "en"
    assert admin.post("/api/me/look", json={"lang": "es", "color": "violet", "everyone": True}).status_code == 200
    assert json.loads((tmp_path / "state" / "interface.json").read_text()) == {"lang": "es", "color": "violet"}
    page = make().test_client().get("/").data                                                                                    # gardé au redémarrage
    assert b'<html lang="es"' in page and b'data-couleur="violet"' in page
    for bad in ({"lang": "xx"}, {"color": "rose"}, {"lang": ["en"]}, {"color": '"><script>'}):
        assert admin.post("/api/me/look", json=bad).status_code == 400, bad
    assert enter(app, "guest").get("/api/state").json["user"]["lang"] == "de"


def test_nobody_chooses_without_an_account(make):
    c = make().test_client()
    c.environ_base["HTTP_X_REQUESTED_WITH"] = "homenetwork"
    assert c.post("/api/me/look", json={"lang": "de", "everyone": True}).status_code == 401


def test_zero_one_many():
    """En français, zéro est au singulier. Pas ailleurs."""
    for name, wanted in (("fr", ["one", "one", "many"]), ("en", ["many", "one", "many"]), ("de", ["many", "one", "many"])):
        lang.use(name)
        assert [lang.several(n, "one", "many") for n in (0, 1, 2)] == wanted
    lang.use("")


def test_what_was_said_in_the_background_follows_the_reader():
    """La raison d'une panne est trouvée sans personne devant l'écran, donc dans la langue du serveur."""
    said = lang.later("la machine est en ligne, mais {0}", lang.later("rien n'écoute sur le port {0}", 81))
    assert said == "la machine est en ligne, mais rien n'écoute sur le port 81"
    lang.use("en")
    assert lang.again(said) == "the machine is online, but nothing is listening on port 81" and lang.again("tel quel") == "tel quel"
    lang.use("")


def test_a_correction_in_the_file_is_enough(monkeypatch):
    """Y compris pour le français, dont le texte est aussi dans le code."""
    monkeypatch.setitem(lang._texts, "fr", {"Compte {0} créé": "Le compte {0} est prêt"})
    lang.use("fr")
    assert lang.T("Compte {0} créé", "léa") == "Le compte léa est prêt" and lang.T("Autre {0}", "x") == "Autre x"
    lang.use("")


def test_a_damaged_file_does_not_stop_the_server(tmp_path, monkeypatch):
    (tmp_path / "it.json").write_text("{")
    monkeypatch.setattr(lang, "FOLDER", str(tmp_path))
    monkeypatch.setattr(lang, "_texts", {})
    lang.use("it")
    assert lang.T("Compte {0} créé", "léa") == "Compte léa créé"
    lang.use("")


@pytest.mark.parametrize("name", lang.LANGS)
def test_the_ssh_script_stays_valid(name, tmp_path):
    with open(shell.SCRIPT, encoding="utf-8") as f:
        source = f.read()
    lang.use(name)
    text = shell.translated(source)
    lang.use("")
    (tmp_path / "s.sh").write_text(text)
    for checker in (["sh", "-n"], ["bash", "-n"]):
        assert subprocess.run([*checker, str(tmp_path / "s.sh")], capture_output=True, text=True).stderr == ""
    # Seuls les messages changent : le reste du script est identique, ligne pour ligne.
    bare = lambda t: re.sub(r"printf '[^']*%s\\n'", "printf", shell.SAID.sub(r"\1", t))  # noqa: E731
    assert bare(text) == bare(source)
    got = subprocess.run(["sh", str(tmp_path / "s.sh"), "A B"], capture_output=True, text=True, env={**os.environ, "HOME": str(tmp_path)})
    assert got.returncode and (name == "fr") == got.stderr.startswith("Erreur :"), got


def test_system_errors_are_translated():
    """« No space left on device » arrivait tel quel à l'écran, dans toutes les langues."""
    full, missing = OSError(28, "No space left on device"), FileNotFoundError(2, "No such file or directory", "/etc/absent")
    try:
        lang.use("fr")
        assert lang.reason(full) == "le disque est plein" and lang.reason(missing) == "/etc/absent : il n'existe pas"
        assert lang.reason(OSError(28, "No space left on device", "/var/lib/homenetwork/.homenetwork-x1")) == "le disque est plein"
        assert lang.reason(TimeoutError("timed out")) == "pas de réponse" and lang.reason(ConnectionRefusedError(111, "Connection refused")) == "connexion refusée"
        assert lang.reason(OSError(95, "Operation not supported")) == "Operation not supported" and lang.reason(ValueError("x")) == "x" and lang.reason(KeyboardInterrupt()) == "KeyboardInterrupt"
        said = lang.later("{0} est hors ligne : {1}.", "nas", lang.reason(full))
        lang.use("en")
        assert lang.again(said) == "nas is offline: the disk is full."
    finally:
        lang.use("")
