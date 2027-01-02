#!/usr/bin/env python3
"""Vérifie les traductions (homenetwork/static/lang/*.json) : rien ne manque, rien de trop, {0} et espaces respectés.

    python3 outils/langues.py            dit ce qui ne va pas
    python3 outils/langues.py --ajouter  ajoute les textes nouveaux à chaque fichier, vides (le français s'affiche en attendant),
                                         et retire ceux qui ne servent plus

La clé est le texte français écrit dans le code. Pour corriger une traduction, seule la valeur change. fr.json sert aussi : sa valeur,
si elle est différente de la clé, remplace le français du code. Aucune dépendance.
"""
import ast
import glob
import json
import os
import re
import sys

ROOT = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "homenetwork")
FOLDER = os.path.join(ROOT, "static", "lang")
MARKS = {"T", "N", "log", "note", "several", "later"}


def used() -> list[str]:
    """Tous les textes marqués dans le code, dans l'ordre des fichiers."""
    found: dict[str, None] = {}
    for name in ("lang", "app", "terminal"):
        with open(os.path.join(ROOT, "static", f"{name}.js"), encoding="utf-8") as f:
            text = "\n".join(line for line in f.read().split("\n") if not line.lstrip().startswith(("*", "/*", "//")))
        for m in re.finditer(r'(?<![\w$])_\(("(?:[^"\\]|\\.)*")', text):
            found[json.loads(m[1])] = None
    for path in sorted(glob.glob(os.path.join(ROOT, "*.py"))):
        with open(path, encoding="utf-8") as f:
            tree = ast.parse(f.read())
        for n in ast.walk(tree):
            if isinstance(n, ast.Call) and isinstance(n.func, ast.Name) and n.func.id in MARKS and n.args and isinstance(n.args[0], ast.Constant) and isinstance(n.args[0].value, str):
                found[n.args[0].value] = None
    sys.path.insert(0, os.path.dirname(ROOT))
    from homenetwork.shell import SAID, SCRIPT
    with open(SCRIPT, encoding="utf-8") as f:
        for _, text in SAID.findall(f.read()):
            if re.search(r"[a-zà-ÿ]{3}", re.sub(r"\$\w+|\$\{.*?\}", "", text)):
                found[text] = None
    return list(found)


ACCENT, FRENCH = re.compile("[éèêàùçôîûœ«»]"), re.compile(r"\b(le|la|les|des|du|une|est|pas|sur|dans|pour|avec|jours?|aucun|depuis|vers|ou|et|de)\b", re.I)
CODE = re.compile(r"\w+( \w+)*|.*[-.#>\[\]=/*()~+{};$<].*")          # noms de classes, sélecteurs, adresses : rien qui s'affiche
FINE = ("Français", "Português")                                       # le nom d'une langue s'écrit dans cette langue
SHOWN = re.compile(r'(?:placeholder|title|"aria-label"|alt): "([a-zà-ÿ’ ]{4,}|[^"]*\bexemple\b[^"]*)"')      # un mot seul, là où il s'affiche à coup sûr


def forgotten() -> list[str]:
    """Textes français qui arriveraient tels quels à l'écran : hors de _() dans la page, hors de T() dans un pluriel du serveur."""
    out = []
    for name in ("lang", "app", "terminal", "theme"):
        with open(os.path.join(ROOT, "static", f"{name}.js"), encoding="utf-8") as f:
            for i, line in enumerate(f, 1):
                if line.lstrip().startswith(("*", "/*", "//")):
                    continue
                out += [f"{name}.js, ligne {i} : « {m[1]} » n'est pas dans _()" for m in SHOWN.finditer(line) if m[1] != "homenetwork"]
                bare = re.sub(r'(?<![\w$])_\("(?:[^"\\]|\\.)*"', "", re.sub(r"(^|\s)//\s.*$", "", line))
                for m in re.finditer(r'"((?:[^"\\]|\\.)*)"|`((?:[^`\\]|\\.)*)`', bare):
                    text = re.sub(r"\$\{[^}]*\}", "", m[1] if m[1] is not None else m[2])
                    if text.strip("\\n# ") not in FINE and (ACCENT.search(text) or FRENCH.search(text) and not CODE.fullmatch(text)):
                        out.append(f"{name}.js, ligne {i} : « {text} » n'est pas dans _()")
    for path in sorted(glob.glob(os.path.join(ROOT, "*.py"))):
        with open(path, encoding="utf-8") as f:
            tree = ast.parse(f.read())
        for n in ast.walk(tree):
            if isinstance(n, ast.Call) and isinstance(n.func, ast.Name) and n.func.id == "several":
                out += [f"{os.path.basename(path)}, ligne {n.lineno} : {ast.unparse(a)} n'est pas dans T()" for a in n.args[1:3] if isinstance(a, ast.Constant)]
    return out


def holes(text: str) -> tuple:
    """Ce qu'une traduction doit garder : {0}, les variables du script SSH, et les espaces du début et de la fin.

    L'espace avant un deux-points est une règle française : ailleurs, le texte commence par le deux-points."""
    text = re.sub(r"^\s(?=[:;!?])", "", text)
    shell = re.findall(r"\$\(\w+\)|\$\{.*?\}|\$\w+|\$\*", text)
    return sorted(set(re.findall(r"\{\d+\}", text))), sorted(set(shell)), text[:len(text) - len(text.lstrip())], text[len(text.rstrip()):]


def problems(lang: str, texts: dict, keys: list[str]) -> list[str]:
    out = [f"{lang} : manque « {k} »" for k in keys if not texts.get(k)] + [f"{lang} : ne sert plus « {k} »" for k in texts if k not in keys]
    for k in keys:
        v = texts.get(k)
        if v and holes(v) != holes(k):
            out.append(f"{lang} : {{0}}, variables ou espaces différents : « {k} » -> « {v} »")
        if v and "$" in k and re.search(r'["`\\]', v):
            out.append(f"{lang} : ni guillemet droit ni barre oblique inverse dans un texte du script SSH : « {v} »")
    return out


def main() -> int:
    keys, bad = used(), forgotten()
    for path in sorted(glob.glob(os.path.join(FOLDER, "*.json"))):
        lang = os.path.basename(path)[:-5]
        with open(path, encoding="utf-8") as f:
            texts = json.load(f)
        if "--ajouter" in sys.argv:
            texts = {k: texts.get(k, k if lang == "fr" else "") for k in keys}
            with open(path, "w", encoding="utf-8") as f:
                json.dump(texts, f, ensure_ascii=False, indent=1)
                f.write("\n")
        bad += problems(lang, texts, keys)
    print("\n".join(bad) or f"{len(keys)} textes, toutes les langues sont complètes.")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
