"""Écritures dans /etc : tout ou rien, même sur un disque plein ou quand dnsmasq refuse de repartir."""
import errno
import json
import os
import threading

import pytest

from homenetwork import store as S
from homenetwork.conf import ConfError
from homenetwork.store import ApplyError, Store
from homenetwork.update import write_private


@pytest.fixture
def store(tmp_path):
    """Deux fichiers de configuration, et un service qui note ce qu'on lui demande. Il ne démarre pas si « 10.9.9.9 » est dans la configuration."""
    (tmp_path / "d").mkdir()
    (tmp_path / "c").write_text("domain=maison.lan\n")
    (tmp_path / "hosts").write_text("127.0.0.1 localhost\n")
    ctl = tmp_path / "systemctl"
    ctl.write_text(f'#!/bin/sh\necho "$1" >> {tmp_path}/calls\ncase "$1" in restart|is-active) ! grep -rq 10.9.9.9 {tmp_path}/c {tmp_path}/d;; esac\n')
    ctl.chmod(0o755)
    return Store({"dnsmasq_conf": str(tmp_path / "c"), "conf_dir": str(tmp_path / "d"), "hosts": str(tmp_path / "hosts"), "state_dir": str(tmp_path / "state"),
                  "systemctl": str(ctl), "journalctl": "true"})


def full(monkeypatch, *names):
    """Plus de place dans ces dossiers."""
    real = S.tempfile.mkstemp

    def mkstemp(prefix="", dir=""):
        if os.path.basename(dir) in names:
            raise OSError(errno.ENOSPC, "No space left on device")
        return real(prefix=prefix, dir=dir)
    monkeypatch.setattr(S.tempfile, "mkstemp", mkstemp)


def state(tmp_path):
    return {n: (tmp_path / n).read_text() if (tmp_path / n).is_file() else None for n in ("c", "hosts", "d/90-interface.conf")}


def change(store, tmp_path, ip="10.0.0.5"):
    store.stage({str(tmp_path / "c"): "domain=maison.lan\ncache-size=500\n", str(tmp_path / "hosts"): "127.0.0.1 localhost\n10.0.0.9 tel\n",
                 str(tmp_path / "d/90-interface.conf"): f"host-record=nas.maison.lan,{ip}\n"}, "Essai")


def test_full_disk_changes_nothing(store, tmp_path, monkeypatch):
    before = state(tmp_path)
    change(store, tmp_path)
    for folder in ("d", "versions"):                       # le troisième fichier, puis l'historique
        with monkeypatch.context() as m:
            full(m, folder)
            with pytest.raises(ApplyError, match="rien n'a changé"):
                store.apply()
        assert state(tmp_path) == before and store.history() == [] and len(store.pending) == 3
        assert "restart" not in (tmp_path / "calls").read_text() if (tmp_path / "calls").exists() else True      # dnsmasq n'est pas dérangé
        assert not [n for _, _, names in os.walk(tmp_path) for n in names if n.startswith(".homenetwork-")]
    store.apply()
    assert state(tmp_path)["d/90-interface.conf"] == "host-record=nas.maison.lan,10.0.0.5\n" and len(store.history()) == 1 and not store.pending


def test_what_cannot_be_saved_is_not_pending(store, tmp_path, monkeypatch):
    change(store, tmp_path)
    before = (dict(store.pending), list(store.labels))
    with monkeypatch.context() as m:
        full(m, "state")
        with pytest.raises(OSError):
            store.stage({str(tmp_path / "c"): "domain=autre.lan\n"}, "Autre")
        assert (store.pending, store.labels) == before
        store.discard()                                    # abandonner ne demande pas de place
        assert not store.pending and not (tmp_path / "state" / "pending.json").exists()
    assert Store(store.s).pending == {}


def test_refused_change_keeps_its_words(store, tmp_path):
    change(store, tmp_path)
    with pytest.raises(ConfError):
        store.stage({str(tmp_path / "c"): "nimporte=1\n"}, "Refusé")
    assert store.labels == ["Essai"] and json.loads((tmp_path / "state" / "pending.json").read_text())["labels"] == ["Essai"]


def test_service_that_does_not_start(store, tmp_path):
    before, place = state(tmp_path), os.stat(tmp_path / "c").st_ino
    change(store, tmp_path, "10.9.9.9")
    with pytest.raises(ApplyError, match="L'ancienne a été remise et le service tourne"):
        store.apply()
    assert state(tmp_path) == before and store.history() == [] and store.pending and os.stat(tmp_path / "c").st_ino != place
    S.put_back({str(tmp_path / "c"): "domain=maison.lan\n", str(tmp_path / "absent"): None})
    now = os.stat(tmp_path / "c").st_ino
    S.put_back({str(tmp_path / "c"): "domain=maison.lan\n"})
    assert os.stat(tmp_path / "c").st_ino == now           # inchangé : pas réécrit


def test_two_writes_at_once(tmp_path):
    """Le même fichier, écrit par deux fils à la fois : toujours l'un ou l'autre en entier, et aucune erreur."""
    path, texts, errors = str(tmp_path / "x.json"), ["a" * 200_000, "b" * 300_000], []

    def many(text):
        try:
            for _ in range(60):
                write_private(path, text)
                with open(path) as f:
                    assert f.read() in texts
        except BaseException as e:
            errors.append(e)
    both = [threading.Thread(target=many, args=(t,)) for t in texts]
    [t.start() for t in both]
    [t.join() for t in both]
    assert not errors and os.listdir(tmp_path) == ["x.json"] and os.stat(path).st_mode & 0o777 == 0o600
