"""Lecture et édition de la configuration dnsmasq.

Principe : on ne régénère jamais un fichier. On lit les fichiers existants ligne
par ligne, et chaque modification ne touche que la ligne concernée. Commentaires,
ordre et mise en page d'origine sont donc conservés.

Ce module ne fait que du texte : il n'écrit rien sur le disque. L'écriture, la
validation et le redémarrage sont dans store.py.
"""
from __future__ import annotations

import base64
import glob
import hashlib
import ipaddress
import json
import os
import re
from dataclasses import dataclass, field

from .lang import T, several


HEADER = "# Added from HomeNetwork.\n"


class ConfError(Exception):
    """Erreur à montrer telle quelle à l'utilisateur."""


class Unchanged(ConfError):
    """Ce qu'on demande est déjà en place."""


# --------------------------------------------------------------------------
# Découpage d'une ligne, avec les mêmes règles que dnsmasq
# --------------------------------------------------------------------------

_ESCAPES = {'"': '"', "\\": "\\", "t": "\t", "n": "\n", "b": "\b", "r": "\r", "e": "\033"}


def split_comment(raw: str) -> tuple[str, str]:
    """Sépare « corps » et « commentaire ».

    Pour dnsmasq, un # n'ouvre un commentaire qu'en début de ligne ou après un
    espace, et jamais entre guillemets (ex. server=1.1.1.1#53 n'est pas coupé).
    """
    quoted, white, i = False, True, 0
    while i < len(raw):
        c = raw[i]
        if quoted:
            if c == "\\" and i + 1 < len(raw):
                i += 1
            elif c == '"':
                quoted = False
        elif c == '"':
            quoted, white = True, False
        elif c.isspace():
            white = True
        elif c == "#" and white:
            return raw[:i].strip(), raw[i + 1:].strip()
        else:
            white = False
        i += 1
    return raw.strip(), ""


def tokens(value: str) -> list[str]:
    """Découpe sur les virgules, en respectant les guillemets."""
    out, cur, quoted, i = [], "", False, 0
    while i < len(value):
        c = value[i]
        if quoted:
            if c == "\\" and i + 1 < len(value) and value[i + 1] in _ESCAPES:
                i += 1
                cur += _ESCAPES[value[i]]
            elif c == '"':
                quoted = False
            else:
                cur += c
        elif c == '"':
            quoted = True
        elif c == ",":
            out.append(cur.strip())
            cur = ""
        else:
            cur += c
        i += 1
    out.append(cur.strip())
    return out


def quote(token: str) -> str:
    """Met un champ entre guillemets seulement quand c'est nécessaire."""
    if re.search(r"[\x00-\x1f\x7f]", token):
        raise ConfError(T("Les caractères de contrôle et retours à la ligne ne sont pas acceptés."))
    if token == "" or re.search(r'[,"\\#\s]', token):
        return '"' + token.replace("\\", "\\\\").replace('"', '\\"') + '"'
    return token


# --------------------------------------------------------------------------
# Lignes et fichiers
# --------------------------------------------------------------------------

@dataclass
class Line:
    """Une ligne active d'un des fichiers de configuration."""
    path: str
    no: int          # numéro de ligne, à partir de 0
    raw: str
    role: str        # "conf", "hosts" (type /etc/hosts) ou "dhcphosts"
    key: str = ""
    value: str = ""
    note: str = ""   # commentaire en fin de ligne
    locked: bool = False

    def id(self, sub: int = 0) -> str:
        """Identifiant opaque, qui reste valable si d'autres lignes bougent."""
        digest = hashlib.sha1(self.raw.encode("utf-8", "surrogateescape")).hexdigest()[:12]
        blob = json.dumps([self.path, self.no, digest, sub])
        return base64.urlsafe_b64encode(blob.encode()).decode().rstrip("=")


def _ignored(name: str) -> bool:
    """Fichiers que dnsmasq saute dans un conf-dir (sauvegardes d'éditeur, etc.)."""
    return name.startswith(".") or name.endswith("~") or (name.startswith("#") and name.endswith("#"))


def list_dir(path: str, filters: list[str] = ()) -> list[str]:
    """Contenu d'un conf-dir, avec les filtres d'extension de dnsmasq."""
    only = [f[1:] for f in filters if f.startswith("*") and len(f) > 1]
    skip = [f for f in filters if f and not f.startswith("*")]
    out = []
    for name in sorted(os.listdir(path)) if os.path.isdir(path) else []:
        full = os.path.join(path, name)
        if _ignored(name) or not os.path.isfile(full):
            continue
        if only and not any(name.endswith(s) for s in only):
            continue
        if any(name.endswith(s) for s in skip):
            continue
        out.append(full)
    return out


# --------------------------------------------------------------------------
# Ce qui ne s'ajoute pas depuis l'interface
# --------------------------------------------------------------------------

CONTROL = re.compile(r"[\x00-\x08\x0a-\x1f\x7f\x85\u2028\u2029]")
LONGEST = 1000                 # octets : au-delà de 1024, dnsmasq lit la suite comme une nouvelle ligne
RUNS = {"dhcp-script", "dhcp-luascript", "conf-script"}      # font lancer un programme, en root
READS = {"conf-file", "conf-dir", "addn-hosts", "hostsdir", "dhcp-hostsfile", "dhcp-hostsdir", "dhcp-optsfile", "dhcp-optsdir", "servers-file", "resolv-file", "tftp-root"}
WRITES = {"log-facility", "dhcp-leasefile", "pid-file", "dumpfile", "dnssec-timestamp"}
WHO = {"user", "group", "dhcp-scriptuser"}
STATE = ("/run/dnsmasq", "/var/run/dnsmasq", "/var/lib/misc/", "/var/lib/dnsmasq")
USUAL = (*STATE, "/etc/dnsmasq", "/usr/share/dnsmasq", "/etc/hosts", "/etc/ethers", "/etc/resolv.conf", "/run/systemd/resolve/", "/run/NetworkManager/", "/run/resolvconf/", "/run/network/",
         "/srv/", "/tftpboot/", "/var/lib/tftpboot/", "/var/ftpd/")
USUAL_CONF = ("/etc/dnsmasq", "/usr/share/dnsmasq")      # pas /srv : qui écrit dans un partage n'a pas à commander dnsmasq
USUAL_OUT = (*STATE, "/var/log/", "/var/tmp/", "/tmp/")
CRITICAL = re.compile(r"/(etc/(passwd|shadow|group|gshadow|sudoers|ssh|cron|systemd|pam|ld\.so|profile|bash|environment|apt|init|rc|security|network|netplan|udev|modprobe|modules|logrotate|update-motd|dbus|polkit|rsyslog|fstab|crypttab|default/(?!dnsmasq$))|boot|proc|sys|dev|bin|sbin|lib|usr/(bin|sbin|lib)|var/spool|opt/homenetwork)"
                      r"|.*/\.(ssh|bashrc|profile|bash_profile)(/|$)")


def bare_key(raw: str) -> str:
    """Nom de la directive tel que dnsmasq le comprend : pour lui, « conf-scr"ipt" » et « conf-script » sont pareils."""
    return re.sub(r'["\\]', "", raw.partition("=")[0]).strip()


def usual_place(path: str, places=USUAL) -> bool:
    """Un endroit où dnsmasq a l'habitude d'avoir ses fichiers. Les liens sont suivis."""
    return all(any((p + "/").startswith(x) if x.endswith("/") else p.startswith(x) for x in places) for p in {os.path.normpath(path), os.path.realpath(path)})


def refuse_dangerous(rows: list[str], known: set[str], more: list[str]) -> None:
    """Refuse les lignes nouvelles qui donneraient la main sur le serveur lui-même.

    « known » : lignes déjà en service, écrites par quelqu'un qui avait accès au serveur ; elles restent permises.
    Qui vole une session de l'interface ne doit pas pouvoir faire lancer un programme en root, ni lire /etc/shadow.
    """
    for raw in rows:
        if raw in known or not raw.strip():
            continue
        if CONTROL.search(raw.rstrip("\r")):
            raise ConfError(T("Une ligne contient un caractère de contrôle, que dnsmasq pourrait lire comme une fin de ligne."))
        if len(raw.encode("utf-8", "surrogateescape")) > LONGEST:
            raise ConfError(T("Une ligne dépasse {0} octets : dnsmasq la couperait en deux. Commence par : {1}…", LONGEST, raw[:60]))
        body = split_comment(raw)[0]
        if not body:
            continue
        key, value = bare_key(body), body.partition("=")[2]
        if re.search(r'["\\]', body.partition("=")[0]):
            raise ConfError(T("Écrivez « {0} » sans guillemets ni barre oblique inverse.", key))
        if key in RUNS or key in WHO:
            what = T("fait lancer un programme en root") if key in RUNS else T("change le compte de dnsmasq")
            raise ConfError(T("« {0} » {1}. Pour la sécurité du serveur, cette ligne ne s'ajoute pas depuis l'interface. Écrivez-la dans le fichier, en SSH ; l'interface la gardera.", key, what))
        if key in READS | WRITES:
            if "\\" in body or re.search(r"(^|[/=,\s])\.\.([/,\s]|$)", raw):
                raise ConfError(T("« {0} » : écrivez le chemin complet, sans « .. » ni barre oblique inverse.", key))
            values = [t for t in tokens(value) if t]
            places = USUAL_OUT if key in WRITES else (*(USUAL_CONF if key in ("conf-file", "conf-dir") else USUAL), *more)
            for i, t in enumerate(values):
                # Un chemin sans « / » au début partirait de la racine : « etc/shadow » serait /etc/shadow. log-facility accepte aussi un nom (DAEMON) ou « - ».
                if t.startswith("/") and not usual_place(t, places) or not t.startswith("/") and ("/" in t or i == 0 and key != "log-facility"):
                    raise ConfError(T("« {0} » vise {1}, hors des dossiers habituels de dnsmasq : pour la sécurité du serveur, cette ligne ne s'ajoute pas depuis l'interface. Prenez {2}, ou écrivez-la en SSH ; l'interface la gardera.", key, t, T("/var/log ou /var/lib/misc") if key in WRITES else '/etc/dnsmasq.d'))


class Config:
    """Vue d'ensemble de la configuration (fichiers du disque + modifs en attente)."""

    def __init__(self, main: str, conf_dir: str | None, hosts: str = "/etc/hosts",
                 overlay: dict[str, str] | None = None):
        self.main, self.hosts = main, hosts
        self.overlay = overlay or {}
        self.files: dict[str, str] = {}        # chemin -> rôle, dans l'ordre de lecture
        self.lines: list[Line] = []
        self.dirs: list[tuple[str, list[str]]] = []
        self._seen: set[str] = set()
        self._load(main, "conf")
        if conf_dir:
            self._load_dir(conf_dir)
        if not self.has("no-hosts"):
            self._load(hosts, "hosts")

    # -- lecture -----------------------------------------------------------

    def text(self, path: str) -> str | None:
        if path in self.overlay:
            return self.overlay[path]
        try:
            with open(path, encoding="utf-8", errors="surrogateescape", newline="") as f:
                return f.read()
        except FileNotFoundError:
            return None
        except (OSError, IsADirectoryError):
            return None

    def _load_dir(self, spec: str, role: str = "conf") -> None:
        path, *filters = [p.strip() for p in spec.split(",")]
        path = path.rstrip("/") or "/"
        if role == "conf":
            self.dirs.append((path, filters))
        names = set(list_dir(path, filters))
        # Un fichier créé depuis l'interface n'existe pas encore sur le disque.
        names |= {p for p in self.overlay if os.path.dirname(p) == path and p.endswith(".conf")}
        for p in sorted(names):
            self._load(p, role)

    def _load(self, path: str, role: str) -> None:
        real = os.path.realpath(path)
        if real in self._seen:
            return
        self._seen.add(real)
        if os.path.isdir(path):
            for p in list_dir(path):
                self._load(p, role)
            return
        text = self.text(path)
        if text is None and path != self.main:
            return
        self.files[path] = role
        includes: list[tuple[str, str]] = []
        locked = False
        for no, raw in enumerate((text or "").split("\n")):
            # Proxmox réécrit ce bloc de /etc/hosts à chaque démarrage du conteneur.
            if "--- BEGIN PVE ---" in raw:
                locked = True
            elif "--- END PVE ---" in raw:
                locked = False
            body, note = split_comment(raw)
            if not body:
                continue
            line = Line(path, no, raw, role, note=note, locked=locked)
            if role == "conf":
                key, _, value = body.partition("=")
                line.key, line.value = key.strip(), value.strip()
            else:
                line.key, line.value = {"hosts": "hosts", "dhcphosts": "dhcp-host"}[role], body
            self.lines.append(line)
            if role == "conf":
                target = {"addn-hosts": "hosts", "hostsdir": "hosts", "conf-file": "conf",
                          "dhcp-hostsfile": "dhcphosts", "dhcp-hostsdir": "dhcphosts"}.get(line.key)
                if target and line.value:
                    for p in (sorted(glob.glob(line.value)) if "*" in line.value else [line.value]):
                        includes.append((p, target))
                elif line.key == "conf-dir" and line.value:
                    includes.append((line.value, "dir"))
        for p, target in includes:
            if target == "dir":
                self._load_dir(p)
            else:
                self._load(p, target)

    # -- accès simples -----------------------------------------------------

    def get(self, key: str) -> list[Line]:
        return [ln for ln in self.lines if ln.role == "conf" and ln.key == key]

    def has(self, key: str) -> bool:
        return any(True for _ in self.get(key))

    def first(self, key: str) -> str | None:
        found = self.get(key)
        return found[0].value if found else None

    @property
    def domain(self) -> str:
        for ln in self.get("domain"):
            parts = tokens(ln.value)
            if parts[0] and parts[0] != "#":
                return parts[0].lower()
        return ""

    def fqdn(self, name: str) -> str:
        name = name.lower().rstrip(".")
        return f"{name}.{self.domain}" if self.domain and "." not in name else name

    def complete(self, name: str, direct: str = "") -> str:
        """Nom saisi, complété par le domaine : « nas », mais aussi « nas.ip », forme courte de l'accès direct."""
        name = name.strip().lower().rstrip(".")
        if self.domain and direct and name.endswith(f".{direct}"):
            return f"{name}.{self.domain}"
        return self.fqdn(name)

    def resolve_id(self, ident: str) -> tuple[Line, int]:
        """Retrouve une ligne à partir de son identifiant, même décalée."""
        try:
            path, no, digest, sub = json.loads(base64.urlsafe_b64decode(ident + "=" * (-len(ident) % 4)))
        except (ValueError, TypeError):
            raise ConfError(T("Identifiant de ligne illisible."))
        same = [ln for ln in self.lines if ln.path == path and ln.id(sub) and
                hashlib.sha1(ln.raw.encode("utf-8", "surrogateescape")).hexdigest()[:12] == digest]
        if not same:
            raise ConfError(T("Cette ligne a changé entre-temps. Rechargez la page et recommencez."))
        line = min(same, key=lambda ln: abs(ln.no - no))
        if line.locked:
            raise ConfError(T("Cette ligne est gérée par Proxmox : elle serait réécrite au prochain démarrage."))
        return line, sub


# --------------------------------------------------------------------------
# Édition de lignes (renvoie le nouveau texte du fichier)
# --------------------------------------------------------------------------

@dataclass
class Edits:
    """Un lot de modifications, appliqué en une fois à une Config."""
    conf: Config
    managed: str                      # fichier qui reçoit les directives sans voisine
    replace: dict[tuple[str, int], list[str]] = field(default_factory=dict)
    append: dict[str, list[str]] = field(default_factory=dict)

    @staticmethod
    def render(line_role: str, key: str, value: str, note: str = "") -> str:
        body = f"{key}={value}" if line_role == "conf" and value != "" else (key if line_role == "conf" else value)
        note = re.sub(r"[\s\x00-\x1f\x7f]+", " ", str(note or "")).strip()
        row = f"{body}  # {note}" if note else body
        if CONTROL.search(row):                    # une fin de ligne glissée dans un champ ajouterait une directive
            raise ConfError(T("Les caractères de contrôle et retours à la ligne ne sont pas acceptés."))
        if len(row.encode("utf-8", "surrogateescape")) > LONGEST:
            raise ConfError(T("Cette ligne dépasserait {0} octets : dnsmasq la couperait en deux. Raccourcissez-la, ou sa note.", LONGEST))
        return row

    def set(self, line: Line, *new: str) -> None:
        """Remplace une ligne par zéro, une ou plusieurs lignes."""
        if line.locked:
            raise ConfError(T("Cette ligne est gérée par Proxmox : elle serait réécrite au prochain démarrage."))
        self.replace[(line.path, line.no)] = list(new)

    def add(self, key: str, value: str, note: str = "") -> None:
        """Ajoute une directive à côté de ses semblables, sinon dans le fichier géré."""
        same = [ln for ln in self.conf.lines if ln.key == key and ln.role in ("conf", "dhcphosts") and not ln.locked]
        if same:
            counts: dict[str, int] = {}
            for ln in same:
                counts[ln.path] = counts.get(ln.path, 0) + 1
            path = max(counts, key=lambda p: counts[p])
            last = [ln for ln in same if ln.path == path][-1]
            slot = self.replace.setdefault((last.path, last.no), [last.raw])
            slot.append(self.render(last.role, key, value, note))
        else:
            self.append.setdefault(self.managed, []).append(self.render("conf", key, value, note))

    def texts(self) -> dict[str, str]:
        """Nouveau contenu de chaque fichier touché."""
        out = {}
        for path in {p for p, _ in self.replace} | set(self.append):
            old = self.conf.text(path)
            if old is None:
                old = HEADER
            rows: list[str] = []
            for no, raw in enumerate(old.split("\n")):
                rows.extend(self.replace.get((path, no), [raw]))
            extra = self.append.get(path, [])
            if extra:
                if rows and rows[-1] == "":
                    rows.pop()
                rows += extra + [""]
            out[path] = "\n".join(rows)
        return out


# --------------------------------------------------------------------------
# Contrôles de saisie
# --------------------------------------------------------------------------

_LABEL = r"[A-Za-z0-9_](?:[A-Za-z0-9_-]{0,61}[A-Za-z0-9_])?"


def fields(data) -> dict:
    """Champs d'un formulaire : des textes et des cases cochées, quoi qu'on ait envoyé."""
    return {k: v if v is None or isinstance(v, (str, bool)) else str(v) for k, v in data.items()} if isinstance(data, dict) else {}


def check_name(name: str, what: str = "", wildcard: bool = False) -> str:
    what = what or T("Le nom")
    name = str(name or "").strip().rstrip(".").lower()
    if not name:
        raise ConfError(T("{0} est obligatoire.", what))
    if wildcard:
        name = re.sub(r"^\*?\.", "", name)
    if wildcard and name == "#":
        return name
    try:
        ascii_name = name if name.isascii() else name.encode("idna").decode()
    except UnicodeError:
        raise ConfError(T("{0} « {1} » n'est pas un nom DNS valide.", what, name))
    if len(ascii_name) > 253 or not re.fullmatch(rf"{_LABEL}(\.{_LABEL})*", ascii_name):
        raise ConfError(T("{0} « {1} » n'est pas valide : lettres, chiffres, tirets et points seulement.", what, name))
    return ascii_name


def check_ip(value: str, version: int | None = None, what: str = "") -> str:
    what = what or T("L'adresse")
    try:
        ip = ipaddress.ip_address(str(value or "").strip())
    except ValueError:
        raise ConfError(T("{0} « {1} » n'est pas une adresse IP valide.", what, str(value or "").strip()))
    # Python accepte n'importe quoi après « % » (fe80::1%eth0), même une fin de ligne.
    if not re.fullmatch(r"[0-9a-f:.]+(%[\w.-]{1,15})?", str(ip)):
        raise ConfError(T("{0} n'est pas une adresse IP valide.", what))
    if version and ip.version != version:
        raise ConfError(T("{0} « {1} » doit être une adresse IPv{2}.", what, ip, version))
    return str(ip)


def check_mac(value: str) -> str:
    """Accepte aa:bb:.., aa-bb-.., aabb.ccdd.eeff et aabbccddeeff."""
    v = str(value or "").strip().lower()
    if re.fullmatch(r"(\d{1,2}-)?([0-9a-f]{1,2}|\*)(:([0-9a-f]{1,2}|\*)){5}", v):
        return v
    digits = re.sub(r"[:.\-\s]", "", v)
    if not re.fullmatch(r"[0-9a-f]{12}", digits):
        raise ConfError(T("« {0} » n'est pas une adresse MAC valide (exemple : 3c:22:fb:10:9a:07).", str(value or "").strip()))
    return ":".join(digits[i:i + 2] for i in range(0, 12, 2))


def check_int(value, low: int, high: int, what: str) -> int:
    try:
        n = int(str(value).strip())
    except ValueError:
        raise ConfError(T("{0} doit être un nombre.", what))
    if not low <= n <= high:
        raise ConfError(T("{0} doit être compris entre {1} et {2}.", what, low, high))
    return n


def check_duration(value: str) -> str:
    v = str(value or "").strip().lower()
    if v and not re.fullmatch(r"\d+[smhdw]?|infinite", v):
        raise ConfError(T("La durée du bail s'écrit 45m, 12h, 7d ou infinite."))
    return v


def check_tag(value: str) -> str:
    v = (value or "").strip()
    if v and not re.fullmatch(r"!?[A-Za-z0-9_.-]+", v):
        raise ConfError(T("L'étiquette « {0} » ne doit contenir que lettres, chiffres, tirets et points.", v))
    return v


# --------------------------------------------------------------------------
# Baux fixes (dhcp-host)
# --------------------------------------------------------------------------

_BYTE = r"(25[0-5]|2[0-4]\d|1\d\d|[1-9]?\d)"
IPV4 = re.compile(rf"{_BYTE}(\.{_BYTE}){{3}}")       # une vraie adresse : pour dnsmasq, 300.1.1.1 est un nom de machine
_MAC_RE = re.compile(r"([0-9A-Fa-f]{1,2}-)?([0-9A-Fa-f]{1,2}|\*)(:([0-9A-Fa-f]{1,2}|\*)){2,}")


def parse_host(line: Line) -> dict:
    r = {"id": line.id(), "macs": [], "clientid": "", "sets": [], "tags": [], "ip": "", "ip6": "",
         "name": "", "lease": "", "ignore": False, "note": line.note, "file": line.path, "line": line.no + 1}
    for t in tokens(line.value):
        if not t:
            continue
        if t.startswith("id:"):
            r["clientid"] = t[3:]
        elif t.startswith(("set:", "net:")):
            r["sets"].append(t[4:])
        elif t.startswith("tag:"):
            r["tags"].append(t[4:])
        elif t == "ignore":
            r["ignore"] = True
        elif t.startswith("["):
            r["ip6"] = t.strip("[]")
        elif IPV4.fullmatch(t):
            r["ip"] = t
        elif _MAC_RE.fullmatch(t):
            r["macs"].append(t.lower())
        elif re.fullmatch(r"\d+[smhdw]?|infinite", t, re.I):
            r["lease"] = t.lower()
        else:
            r["name"] = t
    return r


def build_host(r: dict) -> str:
    parts = list(r["macs"])
    if r["clientid"]:
        parts.append("id:" + r["clientid"])
    parts += ["set:" + s for s in r["sets"]] + ["tag:" + s for s in r["tags"]]
    if r["ip"]:
        parts.append(r["ip"])
    if r["ip6"]:
        parts.append(f"[{r['ip6']}]")
    parts += [x for x in (r["name"], r["lease"]) if x]
    if r["ignore"]:
        parts.append("ignore")
    return ",".join(parts)


def reservations(conf: Config) -> list[dict]:
    return [parse_host(ln) for ln in conf.lines if ln.key == "dhcp-host" and ln.role in ("conf", "dhcphosts")]


def save_reservation(conf: Config, managed: str, data: dict, ident: str | None) -> tuple[Edits, str]:
    """Ajoute (ident=None) ou modifie un bail fixe. Renvoie les éditions et leur résumé."""
    line = conf.resolve_id(ident)[0] if ident else None
    r = parse_host(line) if line else parse_host(Line("", 0, "", "conf"))
    macs, data = data.get("macs"), fields(data)
    if not isinstance(macs, list):
        macs = re.split(r"[,\s]+", str(macs or ""))
    r["macs"] = list(dict.fromkeys(check_mac(m) for m in map(str, macs) if m.strip()))
    if not r["macs"] and not r["clientid"]:
        raise ConfError(T("L'adresse MAC est obligatoire."))
    r["ip"] = check_ip(data["ip"], 4) if (data.get("ip") or "").strip() else ""
    r["name"] = check_name(data["name"]) if (data.get("name") or "").strip() else ""
    r["lease"] = check_duration(data.get("lease", ""))
    r["sets"] = [check_tag(t) for t in re.split(r"[,\s]+", (data.get("set") or "").strip()) if t]
    r["note"] = data.get("note", "")
    if not (r["ip"] or r["name"] or r["sets"] or r["ignore"] or r["ip6"]):
        raise ConfError(T("Indiquez au moins une adresse IP ou un nom."))

    for other in reservations(conf):
        if line and other["id"] == line.id():
            continue
        who = other["name"] or other["ip"] or ", ".join(other["macs"])
        shared = set(other["macs"]) & set(r["macs"])
        if shared and not other["tags"]:
            raise ConfError(T("La MAC {0} a déjà un bail fixe : {1}.", shared.pop(), who))
        if r["ip"] and other["ip"] == r["ip"]:
            raise ConfError(T("L'adresse {0} est déjà réservée à {1}.", r['ip'], who))
    if r["ip"]:
        nets = networks(conf)
        hit = [n for n in nets if ipaddress.ip_address(r["ip"]) in n["net"]]
        if nets and not hit:
            raise ConfError(T("{0} n'est dans aucun réseau géré par le DHCP ({1}).", r['ip'], ', '.join(str(n['net']) for n in nets)))
        if hit and r["ip"] in (str(hit[0]["net"].network_address), str(hit[0]["net"].broadcast_address)):
            raise ConfError(T("{0} est l'adresse de réseau ou de diffusion, elle ne peut pas être attribuée.", r['ip']))

    edits = Edits(conf, managed)
    if line:
        edits.set(line, edits.render(line.role, "dhcp-host", build_host(r), r["note"]))
    else:
        edits.add("dhcp-host", build_host(r), r["note"])
    label = " ".join(x for x in (r["name"], r["ip"]) if x) or r["macs"][0]
    return edits, T("Bail fixe modifié : {0}", label) if line else T("Bail fixe ajouté : {0}", label)


# --------------------------------------------------------------------------
# Plages DHCP et réseaux
# --------------------------------------------------------------------------

_MODES = {"static", "proxy", "ra-only", "slaac", "ra-names", "ra-stateless", "ra-advrouter", "off-link"}


def parse_range(value: str) -> dict:
    """Découpe un dhcp-range IPv4 simple ; sinon renvoie seulement {"raw": ...}."""
    toks = tokens(value)
    r = {"set": "", "tag": "", "start": "", "end": "", "mask": "", "broadcast": "", "lease": ""}
    while toks and toks[0].startswith(("set:", "tag:", "net:")):
        kind = "tag" if toks[0].startswith("tag:") else "set"
        if r[kind]:
            return {"raw": value}
        r[kind] = toks.pop(0)[4:]
    try:
        if not toks:
            raise ValueError
        ipaddress.IPv4Address(toks[0])
        r["start"] = toks.pop(0)
        if toks and toks[0] in _MODES:
            r["end"] = toks.pop(0)
        elif toks:
            ipaddress.IPv4Address(toks[0])
            r["end"] = toks.pop(0)
        for k in ("mask", "broadcast"):
            if toks and IPV4.fullmatch(toks[0]):
                r[k] = toks.pop(0)
        if toks and re.fullmatch(r"\d+[smhdw]?|infinite", toks[0]):
            r["lease"] = toks.pop(0)
        if toks:
            raise ValueError
    except ValueError:
        return {"raw": value}
    return r


def build_range(r: dict) -> str:
    if "raw" in r:
        v = r["raw"].strip()
        if not v:
            raise ConfError(T("Une plage DHCP est vide."))
        return v
    start = check_ip(r.get("start"), 4, T("Le début de plage"))
    end = (r.get("end") or "").strip()
    if end not in _MODES:
        end = check_ip(end, 4, T("La fin de plage"))
        if ipaddress.IPv4Address(end) < ipaddress.IPv4Address(start):
            raise ConfError(T("La plage {0} – {1} est à l'envers.", start, end))
    mask, broadcast = (r.get("mask") or "").strip(), (r.get("broadcast") or "").strip()
    if mask:
        try:
            ipaddress.IPv4Network(f"0.0.0.0/{mask}")
        except ValueError:
            raise ConfError(T("« {0} » n'est pas un masque réseau valide (exemple : 255.255.255.0).", mask))
    parts = [f"{k}:{check_tag(r.get(k, ''))}" for k in ("set", "tag") if r.get(k)]
    parts += [start, end] + [x for x in (mask, broadcast if mask else "", check_duration(r.get("lease", ""))) if x]
    return ",".join(parts)


def networks(conf: Config) -> list[dict]:
    """Réseaux IPv4 servis par le DHCP, avec leurs plages dynamiques."""
    out: dict[ipaddress.IPv4Network, dict] = {}
    for ln in conf.get("dhcp-range"):
        r = parse_range(ln.value)
        if "raw" in r:
            continue
        try:                                       # sans masque, dnsmasq prend celui de l'interface ; /24 est le cas courant
            net = ipaddress.IPv4Network(f"{r['start']}/{r['mask'] or '255.255.255.0'}", strict=False)
        except ValueError:                         # masque impossible, écrit à la main
            continue
        n = out.setdefault(net, {"net": net, "pools": []})
        if r["end"] not in _MODES and r["end"]:
            n["pools"].append([r["start"], r["end"]])
    return list(out.values())


# --------------------------------------------------------------------------
# Enregistrements DNS
# --------------------------------------------------------------------------

# Directives affichées en lecture seule : on les modifie dans l'onglet Fichiers.
_OTHER = {"caa-record": "CAA", "naptr-record": "NAPTR", "dns-rr": "RR", "interface-name": "IFACE",
          "synth-domain": "SYNTH", "dynamic-host": "DYN"}


def _row(line: Line, sub: int, typ: str, name: str, value: str, /, **fields) -> dict:
    return {"id": line.id(sub), "type": typ, "name": name, "value": value, "fields": fields, "note": line.note,
            "file": line.path, "line": line.no + 1, "readonly": line.locked, "proxmox": line.locked, "warn": []}


def _split_host_record(value: str) -> tuple[list[str], list[str], list[str], str]:
    names, v4, v6, ttl = [], [], [], ""
    for t in tokens(value):
        if IPV4.fullmatch(t):
            v4.append(t)
        elif ":" in t:
            v6.append(t)
        elif t.isdigit() and names:
            ttl = t
        elif t:
            names.append(t)
    return names, v4, v6, ttl


def _split_cname(value: str) -> tuple[list[str], str, str]:
    parts = [t for t in tokens(value) if t]
    ttl = parts.pop() if len(parts) > 2 and parts[-1].isdigit() else ""
    return parts[:-1], parts[-1] if parts else "", ttl


def records(conf: Config) -> list[dict]:
    """Tous les enregistrements déclarés, une entrée par nom."""
    rows: list[dict] = []
    expand = conf.has("expand-hosts")
    for ln in conf.lines:
        if ln.role == "hosts":
            ip, *names = ln.value.split()
            seen = set()
            for i, n in enumerate(names):
                full = conf.fqdn(n) if expand else n.lower()
                v6 = ":" in ip
                # « ip nas.domaine nas » ne fait qu'un nom ; localhost et ip6-* sont du décor système.
                if full in seen or re.match(r"(localhost|ip6-)", n, re.I):
                    continue
                seen.add(full)
                rows.append(_row(ln, i, "A", full, ip, name=n, ip="" if v6 else ip, ip6=ip if v6 else "", ttl=""))
        elif ln.role != "conf":
            continue
        elif ln.key == "host-record":
            names, v4, v6, ttl = _split_host_record(ln.value)
            for i, n in enumerate(names):
                rows.append(_row(ln, i, "A", n.lower(), ", ".join(v4 + v6), name=n, ip=", ".join(v4),
                                 ip6=", ".join(v6), ttl=ttl))
        elif ln.key == "cname":
            names, target, ttl = _split_cname(ln.value)
            for i, n in enumerate(names):
                rows.append(_row(ln, i, "CNAME", n.lower(), target, name=n, target=target, ttl=ttl))
        elif ln.key == "address" and ln.value.startswith("/"):
            *doms, ip = ln.value[1:].split("/")
            for i, d in enumerate(doms):
                shown = {"": T("n'existe pas"), "#": "0.0.0.0"}.get(ip, ip)
                rows.append(_row(ln, i, "ZONE", d.lower(), shown, name=d, ip=ip))
        elif ln.key == "txt-record":
            name, *texts = tokens(ln.value)
            rows.append(_row(ln, 0, "TXT", name.lower(), " ".join(texts), name=name, text="\n".join(texts)))
        elif ln.key == "srv-host":
            p = (tokens(ln.value) + [""] * 5)[:5]
            rows.append(_row(ln, 0, "SRV", p[0].lower(), f"{p[1] or '.'}:{p[2] or 1}", name=p[0], target=p[1],
                             port=p[2], priority=p[3], weight=p[4]))
        elif ln.key == "mx-host":
            p = (tokens(ln.value) + ["", ""])[:3]
            if p[1].isdigit() and not p[2]:
                p[1], p[2] = "", p[1]
            rows.append(_row(ln, 0, "MX", p[0].lower(), f"{p[1] or p[0]} ({p[2] or 1})", name=p[0], target=p[1],
                             priority=p[2]))
        elif ln.key == "ptr-record":
            p = (tokens(ln.value) + [""])[:2]
            rows.append(_row(ln, 0, "PTR", p[0].lower(), p[1], name=p[0], target=p[1]))
        elif ln.key in _OTHER:
            p = tokens(ln.value)
            rows.append({**_row(ln, 0, _OTHER[ln.key], p[0].lower(), ", ".join(p[1:])), "readonly": True})
    return rows


# Accès direct d'un service quand il ne s'appelle pas « nom.ip » : noté en commentaire sur son CNAME.
# Le lien reste ainsi dans les fichiers de dnsmasq, et suit l'historique comme le reste.
_DIRECT = re.compile(r"(?:^|\s*;\s*)(?:accès direct :|direct access:) (\S+)\s*$")


def split_note(note: str) -> tuple[str, str]:
    """Sépare la note de l'utilisateur du nom d'accès direct."""
    m = _DIRECT.search(note)
    return (note[:m.start()].strip(), m.group(1)) if m else (note, "")


def join_note(note: str, direct: str) -> str:
    return " ; ".join(x for x in (note.strip(), f"direct access: {direct}" if direct else "") if x)


def direct_name(conf: Config, name: str, note: str, direct: str) -> str:
    """Nom de l'accès direct d'un service : celui noté sur son CNAME, sinon « nom.ip.domaine »."""
    custom = split_note(note)[1]
    return conf.complete(custom, direct) if custom else f"{name[: -len(conf.domain) - 1]}.{direct}.{conf.domain}"


def annotate(conf: Config, rows: list[dict], dhcp_names: set[str], reverses: set[str], direct: str) -> None:
    """Signale les enregistrements qui ne marcheront pas comme attendu. « reverses » : noms des reverse proxies."""
    known = {r["name"] for r in rows if r["type"] in ("A", "CNAME", "IFACE")} | dhcp_names
    by_name: dict[str, list[dict]] = {}
    for r in rows:
        by_name.setdefault(r["name"], []).append(r)
    for r in rows:
        if r["type"] == "CNAME":
            target = r["value"].lower().rstrip(".")
            if target not in known:
                r["warn"].append(T("La cible n'est déclarée nulle part ici : dnsmasq ne renverra aucune adresse."))
            # Convention « service derrière le reverse proxy » : nom -> reverse, nom.ip -> adresse réelle
            if target in reverses and r["name"].endswith("." + conf.domain):
                twin = direct_name(conf, r["name"], r["note"], direct)
                r["direct_name"] = twin
                r["direct_id"] = next((x["id"] for x in by_name.get(twin, []) if x["type"] == "A"), None)
        elif r["type"] == "A":
            same = {x["value"] for x in by_name[r["name"]] if x["type"] == "A" and
                    (":" in x["value"]) == (":" in r["value"])}
            if r["value"].startswith("127.") or r["value"] == "::1":
                r["warn"].append(T("Adresse locale : chaque appareil qui demande ce nom tombera sur lui-même."))
            if len(same) > 1:
                r["warn"].append(T("Ce nom a plusieurs adresses : ") + ", ".join(sorted(same)) + ".")
        if r["type"] in ("A", "CNAME") and conf.domain and not r["readonly"]:
            full = conf.complete(r["name"], direct)
            if full != r["name"] and full not in known:
                r["full"] = full
                r["warn"].append(T("Il manque le domaine : dnsmasq répond à « {0} », pas à « {1} ».", r['name'], full))
        if len(by_name[r["name"]]) > 1 and any(x["type"] == "CNAME" for x in by_name[r["name"]]):
            r["warn"].append(T("Ce nom a un CNAME et un autre enregistrement : un seul des deux sera utilisé."))


def build_record(typ: str, f: dict) -> tuple[str, str, str]:
    """Renvoie (directive, valeur, nom affiché) pour un enregistrement saisi."""
    f = {k: str(v or "").strip() for k, v in f.items()}
    ttl = str(check_int(f["ttl"], 0, 2**31 - 1, T("Le TTL"))) if f.get("ttl") else ""
    name = check_name(f.get("name"), wildcard=typ == "ZONE")
    if typ == "A":
        ips = [check_ip(x, 4) for x in re.split(r"[,\s]+", f.get("ip", "")) if x]
        ips += [check_ip(x, 6) for x in re.split(r"[,\s]+", f.get("ip6", "")) if x]
        if not ips:
            raise ConfError(T("Indiquez au moins une adresse."))
        return "host-record", ",".join([name, *ips] + ([ttl] if ttl else [])), name
    if typ == "CNAME":
        target = check_name(f.get("target"), T("La cible"))
        if target == name:
            raise ConfError(T("Un CNAME ne peut pas pointer vers lui-même."))
        return "cname", ",".join([name, target] + ([ttl] if ttl else [])), name
    if typ == "ZONE":
        ip = f.get("ip", "")
        return "address", f"/{name}/{check_ip(ip) if ip not in ('', '#') else ip}", "*." + name
    if typ == "TXT":
        texts = [t for t in (f.get("text") or "").split("\n") if t.strip()]
        if not texts:
            raise ConfError(T("Le texte est obligatoire."))
        if any(len(t.encode()) > 255 for t in texts):
            raise ConfError(T("Chaque ligne d'un enregistrement TXT est limitée à 255 octets : coupez-la en plusieurs lignes."))
        return "txt-record", ",".join([name] + [quote(t.strip()) for t in texts]), name
    if typ == "SRV":
        parts = [name, check_name(f.get("target"), T("La cible")), str(check_int(f.get("port"), 1, 65535, T("Le port")))]
        if f.get("priority") or f.get("weight"):
            parts.append(str(check_int(f.get("priority") or 0, 0, 65535, T("La priorité"))))
        if f.get("weight"):
            parts.append(str(check_int(f["weight"], 0, 65535, T("Le poids"))))
        return "srv-host", ",".join(parts), name
    if typ == "MX":
        pref = str(check_int(f.get("priority") or 10, 0, 65535, T("La priorité")))
        return "mx-host", ",".join([name, check_name(f.get("target"), T("Le serveur de courrier")), pref]), name
    if typ == "PTR":
        try:  # on accepte directement une adresse IP
            name = ipaddress.ip_address(f["name"]).reverse_pointer
        except ValueError:
            pass
        return "ptr-record", f"{name},{check_name(f.get('target'), T('La cible'))}", name
    raise ConfError(T("Type d'enregistrement inconnu."))


def _without_name(conf: Config, line: Line, sub: int) -> list[str]:
    """Ligne réécrite sans son n-ième nom (liste vide s'il n'en reste aucun)."""
    render = lambda value: [Edits.render(line.role, line.key, value, line.note)]  # noqa: E731
    if line.role == "hosts":
        ip, *names = line.value.split()
        # « nas » et « nas.domaine » désignent le même enregistrement : ils partent ensemble.
        names = [n for n in names if conf.fqdn(n) != conf.fqdn(names[sub])]
        return render(" ".join([ip, *names])) if names else []
    if line.key == "host-record":
        names, v4, v6, ttl = _split_host_record(line.value)
        names.pop(sub)
        return render(",".join(names + v4 + v6 + ([ttl] if ttl else []))) if names else []
    if line.key == "cname":
        names, target, ttl = _split_cname(line.value)
        names.pop(sub)
        return render(",".join(names + [target] + ([ttl] if ttl else []))) if names else []
    if line.key == "address":
        *doms, ip = line.value[1:].split("/")
        doms.pop(sub)
        return render("/" + "/".join(doms + [ip])) if doms else []
    return []


def _clash(rows: list[dict], typ: str, name: str, value_line: str, skip: str | None = None) -> None:
    for r in rows:
        if r["id"] == skip or r["name"] != name:
            continue
        if typ == "CNAME" and r["type"] == "CNAME":
            raise ConfError(T("{0} a déjà un CNAME vers {1}. dnsmasq refuse les doublons.", name, r['value']))
        if "CNAME" in (typ, r["type"]) and typ != r["type"] and r["type"] != "ZONE" and typ != "ZONE":
            raise ConfError(T("{0} existe déjà en {1} ({2}) : un CNAME ne peut pas cohabiter avec lui.", name, r['type'], r['value']))
        if typ == r["type"] == "A" and r["fields"].get("ip") == value_line and value_line:
            raise ConfError(T("{0} pointe déjà vers {1}.", name, value_line))


def save_record(conf: Config, managed: str, typ: str, f: dict, ident: str | None, direct: str = "") -> tuple[Edits, str]:
    rows, f = records(conf), fields(f)
    edits = Edits(conf, managed)
    # Un nom court qu'on vient d'écrire est complété par le domaine local. Déjà dans le fichier, il reste tel quel.
    before = next((r["fields"] for r in rows if r["id"] == ident), {}) if ident else {}
    f = {**f, **{k: conf.complete(v, direct) for k in ("name", "target")
                 if isinstance(v := f.get(k), str) and v.strip() not in ("", "#", before.get(k))}}
    key, value, name = build_record(typ, f)
    note = f.get("note", "")
    if not ident:
        _clash(rows, typ, name, (f.get("ip") or "").strip())
        edits.add(key, value, note)
        return edits, T("{0} ajouté : {1}", typ, name)

    line, sub = conf.resolve_id(ident)
    if line.role == "hosts" and typ == "A":
        ips = [x for x in (f.get("ip"), f.get("ip6")) if (x or "").strip()]
        if len(ips) != 1:
            raise ConfError(T("Une ligne de fichier hosts ne porte qu'une adresse."))
        new = Edits.render("hosts", "hosts", f"{check_ip(ips[0])} {name}", note)
    else:
        new = Edits.render("conf", key, value, note)
        if line.role != "conf":
            raise ConfError(T("Un fichier hosts ne peut contenir que des adresses."))
    _clash(rows, typ, conf.fqdn(name) if line.role == "hosts" else name, (f.get("ip") or "").strip(), ident)
    # Si la ligne porte plusieurs noms, on en sort celui qui change.
    edits.set(line, *_without_name(conf, line, sub), new)
    old = next(r["name"] for r in rows if r["id"] == ident)
    if typ == "A" and name != old:                 # l'accès direct d'un service garde son lien sous son nouveau nom
        by_line: dict[tuple[str, int], tuple[Line, list[int]]] = {}
        for r in direct_users(conf, rows, old, direct):
            link, at = conf.resolve_id(r["id"])
            by_line.setdefault((link.path, link.no), (link, []))[1].append(at)
        for link, subs in by_line.values():
            _relink(conf, edits, link, subs, name, direct)
    return edits, T("{0} modifié : {1}", typ, name)


def direct_users(conf: Config, rows: list[dict], twin: str, direct: str) -> list[dict]:
    """CNAME des services dont « twin » est l'accès direct."""
    return [r for r in rows if r["type"] == "CNAME" and conf.domain and r["name"].endswith("." + conf.domain)
            and direct_name(conf, r["name"], r["note"], direct) == twin]


def _relink(conf: Config, edits: Edits, line: Line, subs: list[int], twin: str, direct: str) -> None:
    """Note sur le CNAME d'un service le nom de son accès direct, s'il n'est pas celui par défaut."""
    names, target, ttl = _split_cname(line.value)
    moved, rest = [n for i, n in enumerate(names) if i in subs], [n for i, n in enumerate(names) if i not in subs]
    short = twin[: -len(conf.domain) - 1] if twin.endswith("." + conf.domain) else twin
    usual = len(moved) == 1 and twin == direct_name(conf, moved[0].lower(), "", direct)
    note = join_note(split_note(line.note)[0], "" if usual else short)
    if note != line.note:
        edits.set(line, *[edits.render("conf", "cname", ",".join([*group, target] + ([ttl] if ttl else [])), text)
                          for group, text in ((rest, line.note), (moved, note)) if group])


def save_service(conf: Config, managed: str, f: dict, reverse: str, direct: str) -> tuple[Edits, str]:
    """Service derrière le reverse proxy : CNAME vers le proxy, et accès direct à la machine.

    f["direct"] : nom de l'accès direct. Absent : celui en place, ou « nom.ip ». Vide : pas d'accès direct.
    Un nom qui existe déjà convient s'il mène à la même adresse : plusieurs services peuvent le partager.
    """
    if not conf.domain:
        raise ConfError(T("Renseignez d'abord le domaine local dans Réglages."))
    f = fields(f)
    name = check_name(f.get("name"))
    base = name[: -len(conf.domain) - 1] if name.endswith("." + conf.domain) else name
    full, target = f"{base}.{conf.domain}", conf.fqdn(reverse)
    rows, edits, note = records(conf), Edits(conf, managed), f.get("note", "")
    cname = next((r for r in rows if r["type"] == "CNAME" and r["name"] == full and r["value"].lower() == target), None)
    before = direct_name(conf, full, cname["note"] if cname else "", direct)
    wanted = f.get("direct")
    twin = before if wanted is None else conf.complete(check_name(wanted, T("Le nom de l'accès direct")), direct) if str(wanted or "").strip() else ""
    if twin == full:
        raise ConfError(T("L'accès direct doit porter un autre nom que le service : celui-ci mène au reverse proxy."))
    if not cname:
        _clash(rows, "CNAME", full, "")

    find = lambda n: next((r for r in rows if r["type"] == "A" and r["name"] == n), None)  # noqa: E731
    usual, added = direct_name(conf, full, "", direct), False
    if twin:
        ip = check_ip(f.get("ip"), what=T("L'adresse réelle"))
        _clash([r for r in rows if r["type"] == "CNAME"], "A", twin, ip)
        record, others = find(twin), [r["name"] for r in direct_users(conf, rows, before, direct) if r["name"] != full]
        good = bool(record) and ip in record["value"].split(", ")
        if record and not good:
            if twin != before or not cname or not f.get("move"):
                raise ConfError(T("{0} existe déjà et pointe vers {1}. Choisissez un autre nom, ou cette adresse.", twin, record['value']))
            if others:
                raise ConfError(T("{0} sert aussi d'accès direct à {1} : donnez un autre nom à l'accès direct de ce service.", twin, ', '.join(n[: -len(conf.domain) - 1] for n in others)))
        # « nom.ip » n'existe que pour ce service : il change de nom avec lui. Un autre nom peut être celui d'une machine : il reste.
        old = find(before) if cname and twin != before and before == usual and not others else None
        change = record if record and not good else old
        if change:
            line, sub = conf.resolve_id(change["id"])
            key, value = ("hosts", f"{ip} {twin}") if line.role == "hosts" else ("host-record", f"{twin},{ip}")
            edits.set(line, *_without_name(conf, line, sub), *([] if good else [edits.render(line.role, key, value, line.note)]))
        added = not record and not change
    if cname and twin:
        line, sub = conf.resolve_id(cname["id"])
        _relink(conf, edits, line, [sub], twin, direct)
    # Les ajouts viennent après : ils s'accrochent à une ligne voisine qui ne doit plus être réécrite.
    if not cname:
        short = twin[: -len(conf.domain) - 1] if twin.endswith("." + conf.domain) else twin
        edits.add("cname", f"{full},{target}", join_note(note, short if twin and twin != usual else ""))
    if added:
        edits.add("host-record", f"{twin},{ip}", note if not cname else "")
    if not edits.replace and not edits.append:
        raise Unchanged(T("Ce service est déjà déclaré."))
    return edits, T("Service modifié : {0}", base) if cname else T("Service ajouté : {0}", base)


def repoint(conf: Config, managed: str, idents: list[str], target: str) -> tuple[Edits, str]:
    """Change la cible de plusieurs CNAME d'un coup."""
    edits = Edits(conf, managed)
    by_line: dict[tuple[str, int], tuple[Line, list[int]]] = {}
    for ident in idents:
        line, sub = conf.resolve_id(ident)
        by_line.setdefault((line.path, line.no), (line, []))[1].append(sub)
    for line, subs in by_line.values():
        names, old, ttl = _split_cname(line.value)
        moved, rest = [n for i, n in enumerate(names) if i in subs], [n for i, n in enumerate(names) if i not in subs]
        edits.set(line, *[edits.render("conf", "cname", ",".join([*group, to] + ([ttl] if ttl else [])), line.note)
                          for group, to in ((rest, old), (moved, target)) if group])
    return edits, several(len(idents), T("{0} service vers {1}"), T("{0} services vers {1}"), target)


def retarget(conf: Config, managed: str, olds: list[str], new: str, old_ip: str, new_ip: str, known: str, follow: bool) -> tuple[Edits, str]:
    """Change le nom ou l'adresse d'un reverse proxy, et tout ce qui pointe vers lui.

    « olds » : son nom actuel, puis les précédents. « known » : adresse qu'a déjà « new » s'il désigne une autre
    machine. « follow » : si l'adresse change, les autres enregistrements qui portaient l'ancienne suivent.
    """
    edits, count = Edits(conf, managed), 0
    main = olds[0] if olds else new
    if any(r["type"] == "CNAME" and r["name"] == new for r in records(conf)):
        raise ConfError(T("{0} est lui-même un alias (CNAME) : choisissez un nom qui porte une adresse.", new))
    own, own_ip = (new, known) if new != main and known else (main, old_ip)
    ip = new_ip or own_ip
    if own == new != main and new_ip == old_ip:    # champ « adresse » laissé tel quel : celle du nouveau nom l'emporte
        ip = known
    if not ip:
        raise ConfError(T("Indiquez l'adresse IP de {0}.", new))
    rename, found = new if own == main else own, False
    follow = follow and bool(old_ip) and new_ip not in ("", old_ip)
    for ln in conf.lines:
        if ln.locked:
            continue
        out = None
        if ln.role == "conf" and ln.key == "cname":
            names, target, ttl = _split_cname(ln.value)
            if target.lower().rstrip(".") in olds and target.lower().rstrip(".") != new:
                count += len(names)
                out = [",".join([*names, new] + ([ttl] if ttl else []))]
        elif ln.role == "conf" and ln.key == "address" and ln.value.startswith("/"):
            doms, _, to = ln.value.rpartition("/")
            if follow and to == old_ip != ip:
                out = [f"{doms}/{ip}"]
        elif ln.role == "hosts" or (ln.role == "conf" and ln.key == "host-record"):
            hosts = ln.role == "hosts"
            if hosts:
                (addr, *names), v6, ttl = ln.value.split(), [], ""
                v4 = [addr]
            else:
                names, v4, v6, ttl = _split_host_record(ln.value)
            full = conf.fqdn if hosts else str.lower
            mine, rest = [n for n in names if full(n) == own], [n for n in names if full(n) not in (own, main)]
            left = [n for n in names if full(n) == main != own]      # l'ancien nom reste à son ancienne machine
            found = found or bool(mine and v4)
            write = lambda names, v4: " ".join(v4 + names) if hosts else ",".join(names + v4 + v6 + ([ttl] if ttl else []))  # noqa: E731
            change = lambda before: [ip if x == before else x for x in v4]  # noqa: E731
            # « reverse » et « reverse.domaine » sur la même ligne désignent le même nom.
            named = list(dict.fromkeys(rename if rename != own else n for n in mine))
            groups: dict[tuple, list[str]] = {}     # une ligne par adresse
            for part, ips in ((named, change(own_ip) if own_ip else v4), (rest, change(old_ip) if follow else v4), (left, v4)):
                if part:
                    groups.setdefault(tuple(ips), []).extend(part)
            parts = [(part, list(ips)) for ips, part in groups.items()]
            if [(sorted(a), b) for a, b in parts] != [(sorted(names), v4)]:
                out = [write(*p) for p in parts]
        if out is not None:
            edits.set(ln, *[edits.render(ln.role, ln.key, v, ln.note) for v in out])
    if not found and own != new or not found and ip != own_ip:
        edits.add("host-record", f"{new},{ip}")
    return edits, several(count, T("Reverse proxy {1} : {0} enregistrement changé"), T("Reverse proxy {1} : {0} enregistrements changés"), new) if count else T("Reverse proxy {0} : {1}", new, ip)


def delete_records(conf: Config, managed: str, idents: list[str]) -> tuple[Edits, str]:
    edits = Edits(conf, managed)
    by_line: dict[tuple[str, int], tuple[Line, list[int]]] = {}
    for ident in idents:
        line, sub = conf.resolve_id(ident)
        by_line.setdefault((line.path, line.no), (line, []))[1].append(sub)
    names = {r["id"]: r["name"] for r in records(conf)}
    for line, subs in by_line.values():
        cur, rest = line, [line.raw]
        for sub in sorted(subs, reverse=True):
            rest = _without_name(conf, cur, sub)
            if not rest:
                break
            body, note = split_comment(rest[0])
            cur = Line(line.path, line.no, rest[0], line.role, line.key,
                       body.partition("=")[2] if line.role == "conf" else body, note)
        edits.set(line, *rest)
    label = ", ".join(names.get(i, "?") for i in idents[:3]) + (T(" et {0} autres", len(idents) - 3) if len(idents) > 3 else "")
    return edits, T("Supprimé du DNS : {0}", label)


# --------------------------------------------------------------------------
# Le fichier /etc/hosts de cette machine
# --------------------------------------------------------------------------

def system_name(ip: str, name: str) -> bool:
    """Ce qui ne sert qu'à la machine elle-même : localhost, ip6-*, et tout nom posé sur 127.x."""
    try:
        addr = ipaddress.ip_address(ip.split("%")[0])
    except ValueError:
        return True
    return addr.is_loopback or addr.is_multicast or addr.is_unspecified or bool(re.match(r"(localhost|ip6-)", name, re.I))


def read_hosts(conf: Config) -> dict:
    """Noms utiles au réseau écrits dans /etc/hosts, que dnsmasq le lise ou non."""
    names, proxmox = [], False
    for raw in (conf.text(conf.hosts) or "").split("\n"):
        if "--- BEGIN PVE ---" in raw:
            proxmox = True
        elif "--- END PVE ---" in raw:
            proxmox = False
        words = split_comment(raw)[0].split()
        if found := [n for n in words[1:] if not system_name(words[0], n)]:
            names.append({"ip": words[0], "names": found, "proxmox": proxmox})
    return {"path": conf.hosts, "used": not conf.has("no-hosts"), "names": names}


def adopt_hosts(conf: Config, managed: str) -> tuple[Edits, str]:
    """dnsmasq ne lit plus /etc/hosts, et reprend à son compte les noms qu'il y trouvait.

    Proxmox réécrit une partie de ce fichier à chaque démarrage du conteneur : les noms du réseau n'ont rien à y faire.
    dnsmasq continue de répondre aux mêmes noms, courts et complets, mais ils se modifient comme les autres.
    """
    if conf.has("no-hosts"):
        raise Unchanged(T("dnsmasq ne lit déjà plus {0}.", conf.hosts))
    edits, _ = save_settings(conf, managed, {"flags": {"no-hosts": True}})
    kept = [r for r in records(conf) if r["file"] != conf.hosts and r["type"] in ("A", "CNAME")]
    alias = {r["name"] for r in kept if r["type"] == "CNAME"}
    have = {(r["name"], ip) for r in kept if r["type"] == "A" for ip in r["value"].split(", ")}
    expand, count = conf.has("expand-hosts"), 0
    for x in read_hosts(conf)["names"]:
        ip = check_ip(x["ip"])
        names = dict.fromkeys(n for y in x["names"] for n in ((conf.fqdn(y), y.lower()) if expand else (y.lower(),)))
        new = [n for n in names if n not in alias and (n, ip) not in have]
        if new:
            edits.add("host-record", ",".join([*new, ip]), T("repris de {0}", conf.hosts))
            have |= {(n, ip) for n in new}
            count += 1
    return edits, several(count, T("{1} n'est plus lu, {0} machine reprise dans dnsmasq"), T("{1} n'est plus lu, {0} machines reprises dans dnsmasq"), conf.hosts) if count else T("{0} n'est plus lu", conf.hosts)


# --------------------------------------------------------------------------
# Réglages
# --------------------------------------------------------------------------

FLAGS = ["domain-needed", "bogus-priv", "expand-hosts", "no-resolv", "no-hosts", "strict-order", "all-servers",
         "stop-dns-rebind", "no-negcache", "localise-queries", "bind-interfaces", "log-queries",
         "dhcp-authoritative", "dhcp-sequential-ip", "log-dhcp"]
SCALARS = ["domain", "cache-size", "port", "local-ttl", "dhcp-lease-max"]


def parse_server(line: Line) -> dict:
    v = line.value
    if v.startswith("/"):
        dom, _, addr = v[1:].rpartition("/")
        return {"id": line.id(), "domain": dom, "addr": addr}
    return {"id": line.id(), "domain": "", "addr": v}


def build_server(item: dict) -> tuple[str, str]:
    dom, addr = (item.get("domain") or "").strip().strip("/"), (item.get("addr") or "").strip()
    if re.search(r"[\s,]", dom + addr):
        raise ConfError(T("Un serveur DNS par ligne, sans espace ni virgule."))
    if addr and addr != "#":
        host = re.split(r"[#@]", addr)[0]
        try:
            ipaddress.ip_address(host.split("%")[0])
        except ValueError:
            check_name(host, T("Le serveur"))
    if not dom and not addr:
        raise ConfError(T("Un serveur DNS est vide."))
    if dom:
        return ("server", f"/{dom}/{addr}") if addr else ("local", f"/{dom}/")
    return "server", addr


def parse_option(line: Line) -> dict:
    toks, tag = tokens(line.value), ""
    if toks and toks[0].startswith(("tag:", "net:")):
        tag = toks.pop(0)[4:]
    if not toks or not re.fullmatch(r"\d+|option6?:[\w-]+", toks[0]):
        return {"id": line.id(), "raw": line.value}
    return {"id": line.id(), "tag": tag, "option": toks[0], "value": ",".join(toks[1:])}


def build_option(item: dict) -> str:
    if "raw" in item:
        return item["raw"].strip()
    option = (item.get("option") or "").strip()
    if not re.fullmatch(r"\d+|option6?:[\w-]+", option):
        raise ConfError(T("Une option DHCP s'écrit option:router ou par son numéro (3)."))
    value = ",".join(quote(v.strip()) if re.search(r'["\\#\s]', v.strip()) else v.strip()
                     for v in (item.get("value") or "").split(","))
    tag = check_tag(item.get("tag", ""))
    return ",".join(x for x in (f"tag:{tag}" if tag else "", option, value) if x)


def read_settings(conf: Config) -> dict:
    where = lambda ln: {"file": ln.path, "line": ln.no + 1}  # noqa: E731
    return {
        "flags": {k: conf.has(k) for k in FLAGS},
        "scalars": {k: conf.first(k) or "" for k in SCALARS},
        "lists": {
            "server": [{**parse_server(ln), **where(ln)} for ln in conf.lines
                       if ln.role == "conf" and ln.key in ("server", "local")],
            "interface": [{"id": ln.id(), "value": ln.value} for ln in conf.get("interface")],
            "listen-address": [{"id": ln.id(), "value": ln.value} for ln in conf.get("listen-address")],
            "dhcp-range": [{"id": ln.id(), **parse_range(ln.value)} for ln in conf.get("dhcp-range")],
            "dhcp-option": [parse_option(ln) for ln in conf.get("dhcp-option")],
        },
    }


def _uncomment(conf: Config, key: str) -> Line | None:
    """Trouve une ligne « #cle » telle que livrée dans le fichier d'exemple Debian."""
    for path, role in conf.files.items():
        if role != "conf":
            continue
        for no, raw in enumerate((conf.text(path) or "").split("\n")):
            if re.fullmatch(rf"#\s?{re.escape(key)}\s*", raw):
                return Line(path, no, raw, role)
    return None


def save_settings(conf: Config, managed: str, data: dict) -> tuple[Edits, str]:
    edits = Edits(conf, managed)
    changed: list[str] = []
    flags, scalars, lists = (data[k] if isinstance(data.get(k), dict) else {} for k in ("flags", "scalars", "lists"))
    for key in FLAGS:
        want, have = flags.get(key), conf.get(key)
        if want is None or bool(want) == bool(have):
            continue
        changed.append(key)
        if want:
            off = _uncomment(conf, key)
            edits.set(off, key) if off else edits.add(key, "")
        else:
            for ln in have:
                edits.set(ln, "#" + ln.raw.lstrip())

    for key in SCALARS:
        if key not in scalars:
            continue
        want, have = str(scalars[key] or "").strip(), conf.get(key)
        if want == (have[0].value if have else ""):
            continue
        changed.append(key)
        if want and key == "domain":
            want = ",".join([check_name(tokens(want)[0], T("Le domaine"))] + [t for t in tokens(want)[1:]])
        elif want:
            want = str(check_int(want, 0, 65535 if key == "port" else 2**31 - 1, f"« {key} »"))
        if have:
            edits.set(have[0], *([edits.render("conf", key, want, have[0].note)] if want else []))
        else:
            edits.add(key, want)

    def plain(key):
        def build(item):
            v = (item.get("value") or "").strip()
            for part in v.split(","):
                if key == "listen-address":
                    check_ip(part, what=T("L'adresse d'écoute"))
                elif not re.fullmatch(r"[\w.:*@-]+", part):
                    raise ConfError(T("« {0} » n'est pas un nom d'interface valide.", v))
            return key, v
        return build

    builders = {"server": build_server, "interface": plain("interface"), "listen-address": plain("listen-address"),
                "dhcp-range": lambda i: ("dhcp-range", build_range(i)),
                "dhcp-option": lambda i: ("dhcp-option", build_option(i))}
    for key, build in builders.items():
        items = lists.get(key)
        if not isinstance(items, list):
            continue
        keys = ("server", "local") if key == "server" else (key,)
        have = {ln.id(): ln for ln in conf.lines if ln.role == "conf" and ln.key in keys}
        # D'abord les lignes modifiées et retirées, ensuite les ajouts : ceux-ci
        # s'accrochent à une ligne voisine qui ne doit plus être réécrite après.
        fresh, kept, touched = [], set(), False
        for item in map(fields, items):
            new_key, value = build(item)
            ident = item.get("id")
            if not ident:
                fresh.append((new_key, value))
                continue
            if ident not in have:
                raise ConfError(T("La configuration a changé entre-temps. Rechargez la page et recommencez."))
            kept.add(ident)
            ln = have[ident]
            if key == "server":
                old = parse_server(ln)
                same = (old["domain"], old["addr"]) == ((item.get("domain") or "").strip().strip("/"),
                                                        (item.get("addr") or "").strip())
            else:
                same = ln.value == value
            if not same:
                edits.set(ln, edits.render("conf", new_key, value, ln.note))
                touched = True
        for ident, ln in have.items():
            if ident not in kept:
                edits.set(ln)
                touched = True
        for new_key, value in fresh:
            edits.add(new_key, value)
            touched = True
        if touched:
            changed.append(key)
    return edits, T("Réglages : ") + ", ".join(changed) if changed else ""
