"""Présence : transitions d'état, et vrai ping de la boucle locale quand les droits le permettent."""
import os
import sys
import time

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from homenetwork.conf import ConfError  # noqa: E402
from homenetwork.presence import GRACE, Presence, ping_all  # noqa: E402
from homenetwork.store import Store  # noqa: E402


@pytest.fixture
def presence(tmp_path):
    (tmp_path / "dnsmasq.conf").write_text("dhcp-range=10.0.0.10,10.0.0.20,255.255.255.0,1h\n")
    (tmp_path / "hosts").write_text("")
    return Presence(Store({"dnsmasq_conf": str(tmp_path / "dnsmasq.conf"), "conf_dir": "", "hosts": str(tmp_path / "hosts"),
                           "state_dir": str(tmp_path / "state")}))


def test_targets(presence):
    t = presence.targets(presence.store.config())
    assert len(t) == 254 and t[0] == "10.0.0.1"


def test_green_orange_grey(presence):
    ips, now = ["10.0.0.1", "10.0.0.2"], time.time()
    state = lambda: {ip: h["state"] for ip, h in presence.status()["hosts"].items()}  # noqa: E731
    presence.record(ips, {"10.0.0.1": 1.0}, now - GRACE - 60)
    assert state() == {"10.0.0.1": "up"}                       # .2 n'a jamais répondu
    presence.record(ips, {}, now - GRACE + 5)
    assert state() == {"10.0.0.1": "lost"}
    presence.record(ips, {}, now)                              # un nouveau passage ne relance pas le délai
    assert presence.hosts["10.0.0.1"]["since"] == now - GRACE + 5
    presence.hosts["10.0.0.1"]["since"] = now - GRACE - 1
    assert state() == {"10.0.0.1": "down"}
    presence.record(ips, {"10.0.0.1": 2.0}, now)
    assert state() == {"10.0.0.1": "up"}


def test_interval_is_kept(presence):
    presence.set_interval(300)
    assert Presence(presence.store).interval == 300
    for bad in (1, "60", None):
        with pytest.raises(ConfError):
            presence.set_interval(bad)


def test_real_ping():
    try:
        found = ping_all(["127.0.0.1", "127.0.0.2"], wait=0.5)
    except PermissionError:
        pytest.skip("ping non autorisé ici")
    assert set(found) == {"127.0.0.1", "127.0.0.2"}


def test_chosen_networks(presence, monkeypatch):
    monkeypatch.setattr("homenetwork.presence.interfaces", lambda: [])
    conf = presence.store.config
    presence.hosts = {ip: {"up": True, "since": 0, "ms": 1, "macs": []} for ip in ("10.0.0.5", "10.0.0.200")}
    presence.set_scope(["10.0.0.7/25", " 192.168.5.10 - 192.168.5.19 ", "10.9.0.0/28"])
    assert presence.scope == ["10.0.0.0/25", "192.168.5.10-192.168.5.19", "10.9.0.0/28"] and set(presence.hosts) == {"10.0.0.5"}
    t = presence.targets(conf())
    # .127 est une machine : le vrai réseau est le /24 de la plage DHCP. Le /28 n'est connu de personne : ses bords sont les siens.
    assert len(t) == 127 + 10 + 14 and "10.0.0.127" in t and "10.0.0.0" not in t and "10.9.0.15" not in t
    assert presence.watches("192.168.5.19") and not presence.watches("192.168.5.20") and not presence.watches("fd00::1")
    presence.set_interval(300)
    again = Presence(presence.store)
    assert (again.scope, again.interval) == (presence.scope, 300)
    for bad in (["10.0.0.0/20"], ["8.8.8.0/24"], ["10.0.0.9-10.0.0.1"], ["x"], ["10.0.0.0/24", "10.0.0.50-10.0.0.60"], ["127.0.0.0/28"]):
        with pytest.raises(ConfError):
            presence.set_scope(bad)
    assert presence.scope == again.scope
    presence.set_scope([])
    assert len(presence.targets(conf())) == 254
