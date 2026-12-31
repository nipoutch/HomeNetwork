"""La documentation : mêmes commandes dans les deux langues, et des liens qui mènent quelque part."""
import os
import re

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
GUIDES = ("README", "INSTALLATION", "CHANGELOG")


def read(name):
    with open(os.path.join(ROOT, name), encoding="utf-8") as f:
        return f.read()


def commands(text):
    return [line for line in text.splitlines() if re.match(r"    [^ {\"]", line)]


def anchors(text):
    """Les titres, écrits comme GitHub en fait des liens."""
    return {re.sub(r"[^\w\- ]", "", title.strip().lower()).replace(" ", "-") for title in re.findall(r"^#+ (.+)$", text, re.M)}


@pytest.mark.parametrize("name", GUIDES)
def test_both_languages_say_the_same(name):
    en, fr = read(f"{name}.md"), read(f"{name}.fr.md")
    assert commands(en) == commands(fr)
    assert re.findall(r"^(#+) ", en, re.M) == re.findall(r"^(#+) ", fr, re.M) and re.findall(r"^\|-", en, re.M) == re.findall(r"^\|-", fr, re.M)
    assert re.findall(r"^## (\d.*)$", read("CHANGELOG.md"), re.M) == re.findall(r"^## (\d.*)$", read("CHANGELOG.fr.md"), re.M)


@pytest.mark.parametrize("name", [n + end for n in GUIDES for end in (".md", ".fr.md")])
def test_links_lead_somewhere(name):
    for link in re.findall(r"\]\(([^)]+)\)", read(name)):
        if not link.startswith("http"):
            path, _, anchor = link.partition("#")
            assert not path or os.path.exists(os.path.join(ROOT, path)), link
            assert not anchor or anchor in anchors(read(path or name)), link
