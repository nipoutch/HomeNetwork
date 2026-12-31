"""Les essais lisent l'interface en français, la langue du code. Une installation neuve, elle, commence en anglais (tests/test_lang.py)."""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from homenetwork import lang, look  # noqa: E402

lang.FRESH = look.FRESH = "fr"
lang.set_default("fr")
