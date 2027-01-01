#!/usr/bin/env python3
"""Décide ce que GitHub doit contrôler, pour ne lancer que le nécessaire. Appelé par .github/workflows/release.yml, sur la machine la moins chère.

Raisons et coûts : outils/CONTROLES.md. Aucune dépendance : git et gh suffisent.
"""
import datetime
import json
import os
import re
import subprocess
import sys

# Ce que seule une installation sur une machine vide vérifie. Une version qui y touche passe tous les contrôles.
INSTALLATION = ["install.sh", "installer.sh", "tests/installation.sh", "homenetwork/systemd.service",
                *(f"homenetwork/{n}.py" for n in ("address", "backup", "package", "system", "update"))]
WEEK = datetime.timedelta(days=7)


def decide(event: str, home: bool, released: bool, installer: bool, recent: bool, everything: bool) -> dict:
    """event : push, workflow_dispatch ou schedule. home : cette version est sur sa branche, stable sur main ou bêta sur early. released : cette version a déjà sa Release. installer : l'installation a changé depuis la dernière.
    recent : une version est sortie dans la semaine. everything : contrôle complet demandé à la main."""
    if event == "schedule":                        # le lundi : ce que les versions de la semaine n'ont pas essayé
        return {"debian": ["13"] if recent else [], "installation": recent, "navigateur": False, "publier": False}
    if (released or event == "push" and not home) and not everything:
        return {"debian": [], "installation": False, "navigateur": False, "publier": False}
    full = everything or installer
    return {"debian": ["12", "13"] if full else ["12"], "installation": full, "navigateur": True, "publier": home and not released}


def run(*command: str, check: bool = True) -> str:
    return subprocess.run(command, check=check, capture_output=True, text=True).stdout.strip()


def notes(changelog: str, version: str) -> str:
    """La section « ## X.Y.Z » du journal, sans son titre."""
    found = re.search(rf"^## {re.escape(version)}\n(.*?)(?=^## |\Z)", changelog, re.M | re.S)
    return found[1].strip() if found else ""


def both(version: str) -> str:
    """Le texte de la Release : l'anglais, puis le français. L'interface montre celui de sa langue (ownNotes, dans app.js)."""
    parts = []
    for name in ("CHANGELOG.md", "CHANGELOG.fr.md"):
        with open(name, encoding="utf-8") as f:
            parts.append(notes(f.read(), version))
    return "\n\n### Français\n\n".join(parts) if all(parts) else ""


def main() -> None:
    with open("homenetwork/__init__.py") as f:
        version = re.search(r'^VERSION = "(.+)"', f.read(), re.M)[1]
    text = both(version)
    if sys.argv[1:] == ["notes"]:
        print(text)
        return
    # Une erreur de l'API arrête tout ici : mieux vaut un échec visible qu'une version publiée sans contrôle.
    releases = json.loads(run("gh", "api", f"repos/{os.environ['GITHUB_REPOSITORY']}/releases?per_page=30"))
    released = any(r["tag_name"] == f"v{version}" for r in releases)
    branch, beta = os.environ["GITHUB_REF"].removeprefix("refs/heads/"), "-beta." in version
    if branch == "main" and beta:
        sys.exit(f"{version} est une version d'essai : elle se publie depuis early, jamais depuis main")
    if not beta:                                   # une stable se compare à la stable d'avant : rien de ce que les bêtas ont changé n'échappe aux contrôles
        releases = [r for r in releases if not r["prerelease"]]
    installer, recent = not releases, False        # la toute première version passe tous les contrôles
    if releases:
        run("git", "fetch", "-q", "--depth", "1", "origin", "tag", releases[0]["tag_name"])
        installer = bool(run("git", "diff", "--name-only", releases[0]["tag_name"], "HEAD", "--", *INSTALLATION))
        when = datetime.datetime.fromisoformat(releases[0]["published_at"].replace("Z", "+00:00"))
        recent = datetime.datetime.now(datetime.timezone.utc) - when < WEEK
    plan = decide(os.environ["GITHUB_EVENT_NAME"], branch == ("early" if beta else "main"), released, installer, recent, os.environ.get("COMPLET") == "true")
    if plan["publier"] and not text:
        sys.exit(f"Section « ## {version} » absente ou vide dans CHANGELOG.md ou CHANGELOG.fr.md")
    print(f"HomeNetwork {version} : {plan}")
    with open(os.environ["GITHUB_OUTPUT"], "a") as f:
        f.writelines(f"{k}={json.dumps(v)}\n" for k, v in plan.items())


if __name__ == "__main__":
    main()
