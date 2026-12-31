"""homenetwork/system.py : les commandes exactes données à systemd, et la règle qui veut que lui seul les connaisse."""
import ast
import glob
import os

import pytest

from homenetwork import system

ROOT = os.path.join(os.path.dirname(__file__), "..", "homenetwork")
PROGRAMS = {"systemctl", "journalctl", "systemd_run", "systemd-run", "systemd-detect-virt"}


@pytest.fixture
def place(tmp_path):
    """De faux programmes, qui notent ce qu'on leur demande."""
    log = tmp_path / "log"
    for name in ("systemctl", "journalctl", "systemd-run"):
        (tmp_path / name).write_text(f'#!/bin/sh\necho "{name} $*" >> {log}\n. {tmp_path}/answer\n')
        (tmp_path / name).chmod(0o755)
    (tmp_path / "answer").write_text("")

    class Place:
        settings = {"systemctl": str(tmp_path / "systemctl"), "journalctl": str(tmp_path / "journalctl"), "systemd_run": str(tmp_path / "systemd-run"),
                    "service": "dnsmasq", "app_service": "homenetwork"}

        def answers(self, script):
            (tmp_path / "answer").write_text(script)

        def asked(self):
            rows = log.read_text().splitlines()
            log.unlink()
            return rows
    return Place()


def test_exact_commands(place):
    x = system.dnsmasq(place.settings)
    assert [f()[0] for f in (x.start, x.stop, x.restart, x.enable, x.disable)] == [0] * 5 and x.active() and x.enabled()
    x.forgive()
    system.reload(place.settings)
    assert place.asked() == [f"systemctl {a}" for a in ("start dnsmasq", "stop dnsmasq", "restart dnsmasq", "enable dnsmasq", "disable dnsmasq", "is-active --quiet dnsmasq",
                                                        "is-enabled --quiet dnsmasq", "reset-failed dnsmasq", "daemon-reload")]
    x.definition()
    x.journal(25)
    system.interface(place.settings).journal(30, dates=False)
    assert place.asked() == ["systemctl cat dnsmasq", "journalctl -u dnsmasq -n 25 --no-pager -o short-iso", "journalctl -u homenetwork -n 30 --no-pager -o cat"]
    system.detached(place.settings, "homenetwork-update", "/dossier", "python3", "-m", "x")
    system.outside(place.settings, "homenetwork-dnsmasq", {"A": "1"}, "apt-get", "install")
    assert place.asked() == ["systemd-run --collect --quiet --unit=homenetwork-update --property=WorkingDirectory=/dossier python3 -m x",
                             "systemd-run --quiet --wait --collect --pipe --unit=homenetwork-dnsmasq --setenv=A=1 apt-get install"]


def test_state_and_failures(place):
    x = system.dnsmasq(place.settings)
    place.answers("echo ActiveState=active; echo SubState=running; echo ActiveEnterTimestampMonotonic=2500000")
    assert x.state() == ("active", 2.5)
    place.answers("echo ActiveState=failed; echo ActiveEnterTimestampMonotonic=")
    assert x.state() == ("failed", 0.0)
    place.answers("echo raté; exit 3")
    assert x.state() == ("unknown", 0.0) and x.start() == (3, "raté") and not x.active() and not x.enabled()
    assert system.Service({"systemctl": "/nulle/part"}, "dnsmasq").start()[0] == 127


def test_nobody_else_talks_to_systemd():
    """Hors de system.py, ces noms ne servent qu'à lister des réglages : jamais lus pour lancer quelque chose, jamais écrits dans une commande."""
    found = []
    for path in glob.glob(os.path.join(ROOT, "*.py")):
        if os.path.basename(path) == "system.py":
            continue
        with open(path, encoding="utf-8") as f:
            tree = ast.parse(f.read())
        for node in ast.walk(tree):
            used = [node.slice] if isinstance(node, ast.Subscript) else node.elts if isinstance(node, ast.List) else node.args if isinstance(node, ast.Call) else []
            found += [f"{os.path.basename(path)}:{x.lineno}" for x in used if isinstance(x, ast.Constant) and x.value in PROGRAMS]
    assert found == []
