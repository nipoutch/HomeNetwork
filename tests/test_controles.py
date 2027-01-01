"""Ce que GitHub contrôle selon le changement (outils/controles.py)."""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "outils"))
from controles import INSTALLATION, decide, notes  # noqa: E402

ROOT = os.path.join(os.path.dirname(__file__), "..")
NOTHING = {"debian": [], "installation": False, "navigateur": False, "publier": False}


def plan(event="push", home=True, released=False, installer=False, recent=True, everything=False):
    return decide(event, home, released, installer, recent, everything)


def test_only_what_is_needed():
    assert plan(released=True) == plan(released=True, installer=True) == NOTHING                                  # même version : rien
    assert plan() == {"debian": ["12"], "installation": False, "navigateur": True, "publier": True}
    full = {"debian": ["12", "13"], "installation": True, "navigateur": True}
    assert plan(installer=True) == {**full, "publier": True}
    assert plan("workflow_dispatch", released=True, everything=True) == {**full, "publier": False}                # jamais publiée deux fois
    assert not plan("workflow_dispatch", home=False)["publier"]                                                   # une branche d'essai ne publie pas
    assert plan(home=False) == NOTHING                                                                            # une stable qui attend sur early : contrôlée en arrivant sur main
    assert plan("schedule") == plan("schedule", released=True) == {"debian": ["13"], "installation": True, "navigateur": False, "publier": False}
    assert plan("schedule", recent=False) == NOTHING


def test_nothing_is_published_unchecked():
    for i in range(32):
        p = plan(("push", "workflow_dispatch")[i & 1], *(bool(i >> k & 1) for k in range(1, 5)), everything=i % 3 == 0)
        assert not p["publier"] or ("12" in p["debian"] and p["navigateur"])


def test_notes_and_files():
    assert notes("# Journal\n\n## 2.1.0\n\n- a\n- b\n\n## 2.0.0\n\n- c\n", "2.1.0") == "- a\n- b" and notes("## 2.1.0\n- c\n", "2.1.0") == "- c"
    assert notes("## 2.10.0\n- x\n", "2.1.0") == notes("## 2x1x0\n- x\n", "2.1.0") == ""
    assert all(os.path.exists(os.path.join(ROOT, n)) for n in INSTALLATION)
