"""Dépendances : toutes citées, avec leur version, et les licences de ce qui est copié dans static/."""
import ast
import glob
import os
import re
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
from homenetwork import credits  # noqa: E402

STATIC = os.path.join(ROOT, "homenetwork", "static")


def read(*path):
    with open(os.path.join(ROOT, *path), encoding="utf-8") as f:
        return f.read()


def test_every_library_is_named():
    used = set()
    for path in glob.glob(os.path.join(ROOT, "homenetwork", "*.py")):
        for n in ast.walk(ast.parse(read(path))):
            if isinstance(n, ast.Import):
                used |= {x.name.split(".")[0] for x in n.names}
            elif isinstance(n, ast.ImportFrom) and not n.level:
                used.add(n.module.split(".")[0])
    outside = used - set(sys.stdlib_module_names) - {"homenetwork"}
    assert outside and outside <= {name.lower() for name in credits.LIBRARIES}, outside


def test_versions_are_read_from_the_system():
    rows = {x["name"]: x for x in credits.installed("2.91")}
    assert rows["dnsmasq"]["version"] == "2.91" and all(rows[n]["version"] for n in ("Python", "Flask", "Werkzeug", "Waitress"))
    assert re.match(r"\d+\.\d", rows["OpenSSL"]["version"]) and all(x["licence"] and x["url"].startswith("https://") for x in [*rows.values(), *credits.shipped()])


def test_a_missing_library_is_not_named(monkeypatch):
    monkeypatch.setitem(credits.LIBRARIES, "nexiste-pas", ("MIT", "https://exemple.lan"))
    assert "nexiste-pas" not in {x["name"] for x in credits.installed("")}


def test_shipped_files_come_with_their_licences():
    """Un fichier copié d'ailleurs doit être accompagné de son avis de droit d'auteur et du texte de sa licence."""
    texts = read("homenetwork", "static", "licences.txt")
    ours = {"app.css", "app.js", "lang.js", "terminal.css", "terminal.js", "terminal.html", "theme.js", "themes.css", "index.html", "icon.svg", "motif-clair.svg", "motif-sombre.svg", "licences.txt"}
    for folder, _, names in os.walk(STATIC):
        for name in names:
            path = os.path.relpath(os.path.join(folder, name), STATIC)
            assert path in ours or path.startswith("lang" + os.sep) or name in ("LICENSE", "OFL.txt") or f"static/{path}" in texts, path
    for x in credits.shipped():
        assert x["name"].split(" Hyper")[0] in texts and x["version"] in texts, x
    for notice in ("The xterm.js authors", "Lucide Icons and Contributors", "Cole Bemis", "Hyperlegible Next Project Authors", "Hyperlegible Mono Project Authors"):
        assert notice in texts, notice
    # Le texte entier de chaque licence, pas seulement son nom.
    assert texts.count("Permission is hereby granted, free of charge") == 4 and "Permission to use, copy, modify, and/or distribute" in texts and "SIL OPEN FONT LICENSE Version 1.1" in texts
