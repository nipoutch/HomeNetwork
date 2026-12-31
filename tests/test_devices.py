"""Carnet des appareils : nouveaux venus, machines hors DHCP, conflits d'adresse."""
import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from homenetwork import presence as P  # noqa: E402
from homenetwork.devices import DAY, KEEP, RECENT, Book, busy, complete, is_random, norm_mac  # noqa: E402
from homenetwork.web import create_app  # noqa: E402

NAS, PC, TEL, BOX, REP = ("00:11:32:00:00:01", "3c:22:fb:00:00:02", "da:a1:19:00:00:03", "00:24:d4:00:00:04", "50:c7:bf:00:00:05")
T = 1_800_000_000.0


def lease(mac, ip, name=""):
    return {"mac": mac, "ip": ip, "name": name, "expires": 0, "clientid": "", "v6": False}


def device(ip, mac, name="", fixed=False, leased=True):
    return {"kind": "fixe" if fixed else "dynamique", "ip": ip, "name": name, "macs": [mac], "warn": [],
            "reservation": {"ip": ip} if fixed else None, "lease": lease(mac, ip, name) if leased else None}


def host(*macs, up=True, since=T):
    return {"up": up, "since": since, "ms": None, "macs": list(macs)}


@pytest.fixture
def book(tmp_path):
    return Book(str(tmp_path / "devices.json"))


def test_macs():
    assert norm_mac("1-3C:2:FB:10:9A:07") == "3c:02:fb:10:9a:07"
    assert is_random(TEL) and not is_random(NAS) and not is_random("*:22:fb:00:00:02")


def test_first_scan_is_the_baseline(book):
    book.observe({}, [], [], T)                                # rien vu : on n'apprend pas un réseau vide
    book.observe({"10.0.0.5": [NAS]}, [lease(PC, "10.0.0.50", "pc")], [], T)
    assert book.newcomers() == []
    book.observe({"10.0.0.5": [NAS]}, [lease(TEL, "10.0.0.51", "tel")], [], T + 60)
    assert [(d["mac"], d["ip"], d["name"]) for d in book.newcomers()] == [(TEL, "10.0.0.51", "tel")]
    again = Book(book.path)                                    # le carnet survit à un redémarrage
    assert len(again.newcomers()) == 1
    assert again.acknowledge([TEL.upper()], T) == 1 and Book(book.path).newcomers() == []


def test_declared_device_is_never_new(book):
    book.observe({"10.0.0.5": [NAS]}, [], [], T)
    book.observe({"10.0.0.6": [PC]}, [], [{"ip": "10.0.0.6", "macs": [PC.upper()]}], T)
    assert book.newcomers() == [] and book.all()[PC]["ips"] == []


def test_static_addresses(book):
    book.observe({"10.0.0.5": [NAS], "10.0.0.50": [PC]}, [lease(PC, "10.0.0.50")], [], T)
    assert book.all()[NAS]["ips"] == ["10.0.0.5"] and book.all()[PC]["ips"] == []
    book.observe({}, [], [], T + DAY)                          # éteint : l'adresse reste notée
    assert book.all()[NAS]["ips"] == ["10.0.0.5"] and book.all()[NAS]["last"] == T
    book.observe({"10.0.0.60": [NAS]}, [lease(NAS, "10.0.0.60")], [], T + 2 * DAY)      # passé en DHCP
    assert book.all()[NAS]["ips"] == []
    book.observe({}, [], [], T + 3 * DAY + KEEP)
    assert book.all() == {}


def test_complete(book):
    book.observe({"10.0.0.5": [NAS], "10.0.0.1": [BOX]}, [lease(PC, "10.0.0.50", "pc")], [], T)
    devices = [device("10.0.0.50", PC, "pc")]
    hosts = {"10.0.0.5": host(NAS), "10.0.0.1": host(BOX)}
    complete(devices, book.all(), hosts, {"10.0.0.5": "nas"}, T)
    assert [(d["ip"], d["kind"], d["name"]) for d in devices] == [
        ("10.0.0.50", "dynamique", "pc"), ("10.0.0.1", "hors DHCP", ""), ("10.0.0.5", "hors DHCP", "nas")]
    assert busy(devices, {}, T) == ["10.0.0.1", "10.0.0.5"]    # même éteint, le NAS garde son adresse
    later = [device("10.0.0.50", PC, "pc")]
    complete(later, book.all(), {}, {}, T + RECENT + 1)
    assert len(later) == 1


def test_gone_newcomer_stays_listed_without_hiding_the_current_owner(book):
    book.observe({"10.0.0.5": [NAS]}, [], [], T)
    book.observe({}, [lease(TEL, "10.0.0.51", "tel")], [], T)
    devices = [device("10.0.0.51", PC, "pc")]                  # l'adresse a été donnée à un autre depuis
    complete(devices, book.all(), {"10.0.0.51": host(PC)}, {}, T)
    last = devices[-1]
    assert (last["kind"], last["name"], last["gone"], last["new"]) == ("parti", "tel", True, [TEL])
    assert devices[0]["warn"] == []


@pytest.mark.parametrize("hosts, expected", [
    ({"10.0.0.50": host(PC)}, None),
    ({"10.0.0.50": host(PC, NAS)}, "2 cartes réseau"),
    ({"10.0.0.50": host(NAS)}, f"C'est {NAS}"),
    ({"10.0.0.50": host(REP), "10.0.0.51": host(REP)}, None),  # répéteur Wi-Fi
    ({"10.0.0.50": host(NAS, up=False)}, None),
])
def test_conflicts(hosts, expected):
    devices = [device("10.0.0.50", PC, "pc", fixed=True, leased=False)]
    complete(devices, {}, hosts, {}, T)
    warn = devices[0]["warn"]
    assert (warn == []) if expected is None else (len(warn) == 1 and warn[0].startswith(expected))


def test_free_address_ignores_old_silence():
    hosts = {"10.0.0.7": host(PC), "10.0.0.8": host(PC, up=False, since=T - 60), "10.0.0.9": host(PC, up=False, since=T - 2 * DAY)}
    assert busy([], hosts, T) == ["10.0.0.7", "10.0.0.8"]


def test_neighbours(monkeypatch):
    import ipaddress
    net = {"name": "eth0", "mac": "02:00:00:00:00:01", "ip": "10.0.0.2", "net": ipaddress.ip_network("10.0.0.0/24")}
    targets = [f"10.0.0.{i}" for i in range(1, 60)] + ["10.9.0.1"]
    monkeypatch.setattr(P, "interfaces", lambda: [net])
    monkeypatch.setattr(P, "arp_all", lambda itf, hosts: {"10.0.0.5": [NAS]})
    macs, empty = P.neighbours(targets)
    assert macs == {"10.0.0.5": [NAS]} and "10.0.0.9" in empty
    assert not empty & {"10.0.0.2", "10.0.0.5", "10.9.0.1"}    # soi-même et les réseaux lointains : au ping de trancher
    # Un routeur qui répond pour tout le monde ne prouve rien.
    monkeypatch.setattr(P, "arp_all", lambda itf, hosts: {ip: [BOX] for ip in hosts} | {"10.0.0.5": [BOX, NAS]})
    assert P.neighbours(targets) == ({"10.0.0.5": [NAS]}, set())
    # ARP muet ou interdit : on revient au ping partout.
    monkeypatch.setattr(P, "arp_all", lambda itf, hosts: {})
    assert P.neighbours(targets) == ({}, set())


def test_api(tmp_path):
    (tmp_path / "dnsmasq.conf").write_text(
        "domain=maison.lan\ndhcp-range=10.0.0.100,10.0.0.150,255.255.255.0,1h\nhost-record=nas.maison.lan,10.0.0.5\n"
        f"dhcp-leasefile={tmp_path}/leases\n")
    (tmp_path / "hosts").write_text("")
    (tmp_path / "leases").write_text(f"0 {PC} 10.0.0.100 pc *\n")
    app = create_app({"dnsmasq_conf": str(tmp_path / "dnsmasq.conf"), "conf_dir": "", "hosts": str(tmp_path / "hosts"),
                      "state_dir": str(tmp_path / "state")})
    app.users.create("admin", "motdepasse-essai", "admin")
    app.users.create("invite", "motdepasse-essai", "lecture")
    web, head = app.test_client(), {"X-Requested-With": "homenetwork"}
    web.post("/api/login", json={"user": "admin", "password": "motdepasse-essai"}, headers=head)
    book, now = app.presence.book, P.time.time()
    book.observe({"10.0.0.5": [NAS]}, app.store.leases(), [], now)
    book.observe({"10.0.0.5": [NAS], "10.0.0.9": [TEL]}, app.store.leases(), [], now)
    app.presence.hosts = {"10.0.0.5": host(NAS, since=now), "10.0.0.9": host(TEL, since=now)}
    net = web.get("/api/network").get_json()
    assert {d["ip"]: (d["kind"], d["name"]) for d in net["devices"]} == {
        "10.0.0.100": ("dynamique", "pc"), "10.0.0.5": ("hors DHCP", "nas"), "10.0.0.9": ("hors DHCP", "")}
    assert "10.0.0.9" in net["busy"]
    assert [d["mac"] for d in web.get("/api/state").get_json()["newcomers"]] == [TEL]
    reader = app.test_client()
    reader.post("/api/login", json={"user": "invite", "password": "motdepasse-essai"}, headers=head)
    assert reader.post("/api/devices/known", json={"macs": [TEL]}, headers=head).status_code == 403
    assert web.post("/api/devices/known", json={"macs": [TEL]}, headers=head).get_json() == {"count": 1}
    assert web.get("/api/state").get_json()["newcomers"] == []


def test_forget(tmp_path):
    book = Book(str(tmp_path / "devices.json"))
    a, b, c, d = (f"aa:bb:cc:00:00:0{i}" for i in range(1, 5))
    book.observe({"10.0.0.5": [a], "10.0.0.6": [a], "10.0.0.7": [b], "10.0.0.8": [c]}, [], [], 1000)
    assert book.forget("10.0.0.5", [], set(), 1001) == 1 and book.all()[a]["ips"] == ["10.0.0.6"]                    # elle occupe une autre adresse : on n'oublie que celle-ci
    assert book.forget("10.0.0.6", [], set(), 1002) == 1 and a not in book.all()
    assert book.forget("10.0.0.7", [], {b}, 1003) == 1 and book.all()[b]["ips"] == []                                  # dnsmasq la connaît : elle reste au carnet
    book.observe({"10.0.0.8": [d]}, [], [], 1004)
    assert book.forget("10.0.0.8", [], set(), 1005) == 2 and set(book.all()) == {b}                                     # deux machines s'y sont succédé
    assert book.forget("10.0.0.99", [], set(), 1006) == 0
    book.observe({"10.0.0.9": [d]}, [], [], 1007)
    assert [n["mac"] for n in book.newcomers()] == [d]                                                                  # de retour : signalée comme nouvelle
    assert book.forget("", ["AA-BB-CC-00-00-04".replace("-", ":"), b], {b}, 1008) == 1 and set(book.all()) == {b}
    assert set(Book(str(tmp_path / "devices.json")).all()) == {b}
