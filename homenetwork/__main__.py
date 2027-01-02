"""Ligne de commande : « serve » lance l'interface, « passwd [compte] » définit un mot de passe, « otp-reset [compte] » retire la double authentification.

« stable » quitte une version d'essai pour la stable d'avant, avec ses données (voir update.py).
« export dossier » écrit un export complet, « import fichier » le met en place sur cette machine (voir backup.py).
"""
from __future__ import annotations

import argparse
import getpass
import json
import os
import sys
import threading
import time

from . import VERSION
from .backup import Import, export, resume
from .conf import ConfError
from .store import CONFIG, DEFAULTS, NAME, Store
from .system import interface
from .update import Updater, write_private
from .users import Users
from .look import Look
from .lang import T, log, reason


def load(path: str) -> dict:
    try:
        with open(path, encoding="utf-8") as f:
            settings = json.load(f)
    except FileNotFoundError:
        return {}
    except ValueError as e:
        sys.exit(T("{0} n'est pas un JSON valide : {1}", path, e))
    unknown = set(settings) - set(DEFAULTS) - {"password"}      # « password » : première version
    if unknown:
        sys.exit(T("Réglage inconnu dans {0} : {1}", path, ', '.join(sorted(unknown))))
    return settings


def phrase_from(question: str) -> str:
    return getpass.getpass(question) if sys.stdin.isatty() else sys.stdin.readline().rstrip("\n")


def bring(path: str, settings: dict, config: str, keep: bool, auto: bool) -> int:
    """« import » : la même chose que la page Service, au clavier."""
    with open(path, "rb") as f:
        blob = f.read()
    store = Store(settings)
    for left in (2, 1, 0):
        try:
            found = Import(blob, phrase_from(T("Phrase de passe : ")), store.s, config)
            break
        except ConfError as e:
            if not left or not sys.stdin.isatty():
                raise
            print(e)
    x, ask = found.summary(), sys.stdin.isatty() and not auto
    print(T("\nExport de {0} du {1}, HomeNetwork {2}.", x['host'], time.strftime('%Y-%m-%d %H:%M', time.localtime(x['time'])), x['version']))
    if not x["home"]:
        was = T(" et ").join(x["expected"])
        print(T("L'ancien serveur avait l'adresse {0}. Celui-ci a {1}.", was, T(" et ").join(x['own']) or T("aucune adresse")))
        if x["new"] and ask and not keep:
            print(T("  1. Il prendra {0} (conseillé) : rien à changer sur vos appareils.", was))
            print(T("  2. Il garde {0} : la configuration est adaptée. Les appareils réglés à la main sur {1} seront à changer.", x['new'], was))
            while (answer := input(T("Votre choix [1] : ")).strip()) not in ("", "1", "2"):
                pass
            keep = answer == "2"
    for title, rows in ((T("Attention, cet export fait lancer des programmes en root par dnsmasq :"), x["programs"]), (T("Il écrit aussi des fichiers hors des dossiers habituels de dnsmasq :"), x["others"])):
        if rows:
            print("\n  ".join([title, *rows]))
    if ask and input(T("Toute la configuration de cette machine va être remplacée. Une copie en est gardée. Continuer ? [O/n] ")).strip().lower() not in ("", "o", "oui", "y", "yes", "s", "si", "sí", "sim", "j", "ja"):
        print(T("Rien n'a changé."))
        return 1
    interface(store.s).stop()
    try:
        out = found.run(keep and bool(x["new"]))
    finally:
        interface(store.s).start()
    print()
    for line in out["done"]:
        print(line)
    for line in out["warn"]:
        print(T("Attention : {0}", line))
    if out["todo"]:
        print(T("\nIl vous reste à faire :"))
        for line in out["todo"]:
            print(f"  - {line}")
    if out["log"]:
        print(out["log"])
    return 0 if out["ok"] else 2


def daily(app) -> None:
    """Recherche des nouvelles versions, de dnsmasq et de HomeNetwork, même si personne n'ouvre l'interface."""
    while True:
        time.sleep(300)                            # le temps que la machine finisse de démarrer
        try:
            app.package.daily()
            app.updater.check_daily()
        except Exception as e:                     # une recherche ratée n'arrête pas les suivantes
            log("Recherche de nouvelles versions : {0}", e)
        time.sleep(1500)


def main() -> None:
    p = argparse.ArgumentParser(prog=NAME, description=T("HomeNetwork, interface web pour dnsmasq"))
    p.add_argument("command", choices=["serve", "passwd", "otp-reset", "export", "import", "stable"])
    p.add_argument("target", nargs="?", default="", help=T("compte visé par passwd ou otp-reset (admin par défaut), dossier de l'export, ou fichier à importer"))
    p.add_argument("--yes", "--oui", dest="oui", action="store_true", help=T("import : ne rien demander"))
    p.add_argument("--keep-address", "--garder-adresse", dest="garder_adresse", action="store_true", help=T("import : cette machine garde son adresse, la configuration y est adaptée"))
    p.add_argument("--config", default=CONFIG)
    args = p.parse_args()
    settings = load(args.config)
    Look(settings.get("state_dir", DEFAULTS["state_dir"]))                 # les messages suivent la langue du serveur

    if args.command == "import":
        try:
            sys.exit(bring(args.target, settings, args.config, args.garder_adresse, args.oui))
        except (ConfError, OSError) as e:
            sys.exit(T("Erreur : {0}", reason(e)))

    if args.command == "stable":
        updater = Updater(Store(settings).s)
        try:
            version = updater.back_to_stable()
        except (ConfError, OSError) as e:
            sys.exit(T("Erreur : {0}", reason(e)))
        while updater.busy():
            time.sleep(0.3)
        last = updater.status()["last"] or {}
        if last.get("time", 0) < updater.started or not last["ok"]:
            sys.exit(T("Erreur : {0}", last.get("error") or T("pas de réponse du programme de mise à jour")))
        print(T("HomeNetwork {0} est remis, avec ses données d'alors.", version))
        return

    if args.command == "export":
        phrase = phrase_from(T("Phrase de passe de l'export : "))
        try:
            name, data, made = export(Store(settings), phrase, args.config)
        except ConfError as e:
            sys.exit(T("Erreur : {0}", reason(e)))
        path = os.path.join(args.target or ".", name)
        with os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "wb") as f:
            f.write(data)
        print(path)
        if made["left"]:
            print(T("Trop gros, ces fichiers ne sont pas dans l'export : {0}. Gardez-en une copie à part.", ", ".join(made["left"])), file=sys.stderr)
        return

    if args.command == "passwd":
        args.user = args.target or "admin"
        if sys.stdin.isatty():
            first = getpass.getpass(T("Mot de passe pour « {0} » : ", args.user))
            if first != getpass.getpass(T("Encore une fois : ")):
                sys.exit(T("Les deux saisies sont différentes, rien n'a changé."))
        else:
            first = sys.stdin.readline().rstrip("\n")
        state = settings.get("state_dir", DEFAULTS["state_dir"])
        os.makedirs(state, mode=0o700, exist_ok=True)
        try:
            Users(os.path.join(state, "users.json"), settings.get("password", "")).rescue(args.user, first)
        except ConfError as e:
            sys.exit(T("{0} Rien n'a changé.", e))
        print(T("Mot de passe enregistré pour « {0} ».", args.user.lower()))
        if (Users(os.path.join(state, "users.json")).get(args.user.lower()) or {}).get("otp"):
            print(T("Le code à six chiffres reste demandé. Téléphone perdu : {0} otp-reset {1}", NAME, args.user.lower()))
        return

    if args.command == "otp-reset":                # téléphone perdu : il faut être root sur le serveur, c'est ce qui prouve qui l'on est
        name = (args.target or "admin").strip().lower()
        try:
            done = Users(os.path.join(settings.get("state_dir", DEFAULTS["state_dir"]), "users.json")).otp_remove(name)
        except (ConfError, OSError) as e:
            sys.exit(T("{0} Rien n'a changé.", e))
        if not done:
            print(T("La double authentification n'est pas active pour « {0} ». Rien n'a changé.", name))
            return
        print(T("Double authentification retirée pour « {0} ». Ses sessions ouvertes sont fermées.\nConnectez-vous avec le mot de passe seul, puis réactivez-la : menu à votre nom, « Double authentification ».", name))
        return

    from waitress import serve
    from waitress.server import BaseWSGIServer
    from .security import WAITRESS, limited_channel
    from .web import create_app
    app = create_app(settings, args.config)
    app.presence.start()
    app.watch.start()
    threading.Thread(target=daily, args=(app,), daemon=True).start()
    threading.Thread(target=resume, args=(app.store,), daemon=True).start()
    for proxy in app.proxies.items:                # première lecture des hôtes, en arrière-plan
        proxy.snapshot()
    # Repère pour la mise à jour : quelle version vient de démarrer.
    write_private(os.path.join(app.store.s["state_dir"], "running.json"), json.dumps({"version": VERSION, "time": time.time()}))
    listen, port = app.store.s["listen"], app.store.s["port"]
    log("HomeNetwork {0} écoute sur http://{1}:{2}", VERSION, listen, port)
    BaseWSGIServer.channel_class = limited_channel(app.allowance)
    serve(app, host=listen, port=port, **WAITRESS)


if __name__ == "__main__":
    main()
