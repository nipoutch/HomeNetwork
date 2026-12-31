"""Ce dont HomeNetwork a besoin : nom, version installée, licence, site. Montré dans « À propos » et dans le dossier de diagnostic.

Rien n'est figé : les bibliothèques sont celles du système, corrigées avec lui. Les fichiers copiés dans static/ ont leurs textes de licence
dans static/licences.txt. tests/test_credits.py vérifie qu'aucune dépendance n'est oubliée.
"""
from __future__ import annotations

import platform
import re
from importlib import metadata

from .system import run


def library(name: str) -> str:
    try:
        return metadata.version(name)
    except metadata.PackageNotFoundError:
        return ""


def program(pattern: str, *command: str) -> str:
    found = re.search(pattern, run(list(command))[1])
    return found[1] if found else ""


# Paquets du système. Les bibliothèques Python portent le nom de leur paquet, pour en lire la version.
LIBRARIES = {"Flask": ("BSD-3-Clause", "https://flask.palletsprojects.com"), "Werkzeug": ("BSD-3-Clause", "https://werkzeug.palletsprojects.com"),
             "Jinja2": ("BSD-3-Clause", "https://jinja.palletsprojects.com"), "MarkupSafe": ("BSD-3-Clause", "https://markupsafe.palletsprojects.com"),
             "ItsDangerous": ("BSD-3-Clause", "https://itsdangerous.palletsprojects.com"), "Click": ("BSD-3-Clause", "https://click.palletsprojects.com"),
             "Blinker": ("MIT", "https://blinker.readthedocs.io"), "Waitress": ("ZPL-2.1", "https://docs.pylonsproject.org/projects/waitress")}
# Copiés dans static/ : à changer ici et dans licences.txt en même temps que les fichiers.
SHIPPED = [("xterm.js", "6.0.0", "MIT", "https://xtermjs.org"), ("Lucide", "", "ISC, MIT", "https://lucide.dev"),
           ("Atkinson Hyperlegible Next", "2.001", "OFL-1.1", "https://github.com/googlefonts/atkinson-hyperlegible-next"),
           ("Atkinson Hyperlegible Mono", "2.001", "OFL-1.1", "https://github.com/googlefonts/atkinson-hyperlegible-next-mono")]


def installed(dnsmasq: str) -> list[dict]:
    """Ce que le système fournit. Une bibliothèque absente n'est pas citée : selon la version de Flask, toutes ne servent pas."""
    rows = [("dnsmasq", dnsmasq, "GPL-2.0, GPL-3.0", "https://thekelleys.org.uk/dnsmasq/doc.html"), ("Python", platform.python_version(), "PSF-2.0", "https://www.python.org"),
            *((name, v, licence, url) for name, (licence, url) in LIBRARIES.items() if (v := library(name))),
            ("OpenSSL", program(r"OpenSSL (\S+)", "openssl", "version"), "Apache-2.0", "https://www.openssl.org"),
            ("OpenSSH", program(r"OpenSSH_([^\s,]+)", "ssh", "-V"), "BSD", "https://www.openssh.com"),
            ("iproute2", program(r"iproute2-([^\s,]+)", "ip", "-V"), "GPL-2.0", "https://wiki.linuxfoundation.org/networking/iproute2")]
    return [dict(zip(("name", "version", "licence", "url"), r)) for r in rows]


def shipped() -> list[dict]:
    return [dict(zip(("name", "version", "licence", "url"), r)) for r in SHIPPED]
