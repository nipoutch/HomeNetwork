"""Page d'accueil : une tuile par service de NPM, plus celles qu'on ajoute à la main.

Seuls les choix de l'utilisateur sont enregistrés (/var/lib/homenetwork/dashboard.json) : ordre, tuiles
masquées, titres, pages. Le reste vient de NPM à chaque affichage : un nouveau service apparaît tout seul.

L'accueil a une ou plusieurs pages. Chacune suit une règle (voir RULES) : tous les services, ceux qui ne
répondent pas, ceux qu'on a choisis, ou ceux qui contiennent un mot.

Une tuile ajoutée à la main ouvre un site, surveillé ou non, ou donne l'heure (« clock »). Un groupe rassemble des
tuiles d'une page dans un cadre. Il est propre à sa page, où il prend place comme une tuile, sous le nom « groupe-N ».

Icônes, par ordre de préférence, gardées dans /var/lib/homenetwork/icons :
  1. celle que l'utilisateur a envoyée ou choisie ;
  2. celle de la bibliothèque homarr-labs/dashboard-icons, si on reconnaît le logiciel à sa page ;
  3. celle que le site déclare lui-même.
"""
from __future__ import annotations

import base64
import hashlib
import http.client
import json
import os
import re
import ssl
import threading
import time
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from html.parser import HTMLParser

from . import VERSION
from .conf import ConfError, check_int
from .update import read_json, write_private
from .lang import N, T

LIBRARY = "https://raw.githubusercontent.com/homarr-labs/dashboard-icons/main/png/{}.png"
MAX_ICON, MAX_PAGE = 1024 * 1024, 512 * 1024
RETRY = 86400                                      # une icône introuvable est cherchée de nouveau le lendemain

# Mots à trouver dans le titre de la page, ou dans le nom du service : (motif, nom affiché, icône).
# Les plus précis d'abord : « Proxmox Backup Server » avant « Proxmox ».
PRODUCTS = [(re.compile(p, re.I), label, slug) for p, label, slug in (
    (r"proxmox backup|^pbs\b", "Proxmox Backup Server", "proxmox-backup-server"), (r"proxmox", "Proxmox VE", "proxmox"),
    (r"truenas", "TrueNAS", "truenas"), (r"zigbee2mqtt|^zigbee\b|^z2m\b", "Zigbee2MQTT", "zigbee2mqtt"),
    (r"immich|immish", "Immich", "immich"), (r"adguard", "AdGuard Home", "adguard-home"), (r"\bn8n\b", "n8n", "n8n"),
    (r"frigate", "Frigate", "frigate"), (r"jeedom", "Jeedom", "jeedom"), (r"home ?assistant", "Home Assistant", "home-assistant"),
    (r"vaultwarden", "Vaultwarden", "vaultwarden"), (r"bitwarden", "Bitwarden", "bitwarden"), (r"sabnzbd", "SABnzbd", "sabnzbd"),
    (r"seafile", "Seafile", "seafile"), (r"nextcloud", "Nextcloud", "nextcloud"), (r"octoprint", "OctoPrint", "octoprint"),
    (r"guacamole", "Guacamole", "guacamole"), (r"unifi", "UniFi", "unifi"), (r"wireguard|wg-easy", "WireGuard", "wireguard"),
    (r"jellyfin", "Jellyfin", "jellyfin"), (r"\bplex\b", "Plex", "plex"), (r"portainer", "Portainer", "portainer"),
    (r"grafana", "Grafana", "grafana"), (r"nginx proxy manager", "Nginx Proxy Manager", "nginx-proxy-manager"))]


# « all » est réservée à la page de base, la seule qu'on ne peut pas supprimer.
RULES = ("all", "down", "pick", "text")
BASE = "services"
PAGES = [{"id": BASE, "title": N("Services"), "rule": "all"}, {"id": "panne", "title": N("En panne"), "rule": "down"}]
MOST, MOST_GROUPS = 12, 40                         # pages ; groupes par page
GROUP = re.compile(r"groupe-([0-9]+)")

# Réglages d'une tuile « heure et date » : valeurs admises, la première par défaut. L'interface met en forme.
CLOCK = {"show": ("both", "time", "date"), "hours": ("24", "12"), "date": ("complete", "day", "long", "short", "digits", "iso")}

# Ce qu'une tuile affiche : son titre, et la ligne du dessous. Le premier est le choix d'origine ; vide, sur une tuile : comme les autres.
LABELS = {"top": ("dns", "fqdn", "product"), "sub": ("auto", "dns", "fqdn", "product", "none")}
COLORS = ("rouge", "orange", "ambre", "vert", "turquoise", "bleu", "indigo", "violet", "rose", "gris")      # teintes définies dans app.css

# Disposition des tuiles : (nom affiché, minimum, maximum). 0 : automatique.
GRID = {"columns": (N("Le nombre de colonnes"), 1, 20), "rows": (N("Le nombre de lignes"), 1, 20),
        "width": (N("La largeur des colonnes"), 100, 800), "height": (N("La hauteur des lignes"), 60, 800)}


def recognise(title: str, name: str, hints=()) -> tuple[str, str]:
    """(logiciel, icône) d'après le titre de la page, ce qu'elle dit d'autre, puis le nom du service."""
    for text in (title, *hints, name):
        for pattern, label, slug in PRODUCTS:
            if text and pattern.search(text):
                return label, slug
    return "", ""


def image_type(data: bytes) -> str:
    """Type MIME lu dans le contenu : ce que le site annonce n'est pas une preuve."""
    for magic, mime in ((b"\x89PNG\r\n\x1a\n", "image/png"), (b"\xff\xd8\xff", "image/jpeg"), (b"GIF8", "image/gif"), (b"\0\0\1\0", "image/x-icon")):
        if data.startswith(magic):
            return mime
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp"
    head = data[:2000].lstrip(b"\xef\xbb\xbf \r\n\t").lower()
    return "image/svg+xml" if head.startswith((b"<svg", b"<?xml", b"<!--", b"<!doctype svg")) and b"<svg" in data[:4000].lower() else ""


def clean_link(url) -> str:
    url = str(url or "").strip()
    if url and "://" not in url:
        url = "http://" + url
    try:
        u = urllib.parse.urlsplit(url)
        good = u.scheme in ("http", "https") and bool(u.hostname) and (u.port is None or u.port > 0)
    except ValueError:
        good = False
    if not good or re.search(r"[\s\x00-\x1f]", url) or len(url) > 500:
        raise ConfError(T("Cette adresse n'est pas valide. Exemple : http://192.168.1.10:8080"))
    return url


def clean_clock(data: dict) -> dict:
    out = {k: v if (v := str(data.get(k))) in good else good[0] for k, good in CLOCK.items()}
    zone = str(data.get("zone") or "")             # vide : celui de l'appareil qui affiche la page
    if not re.fullmatch(r"([A-Za-z0-9_+-]{1,30}(/[A-Za-z0-9_+-]{1,30}){0,2})?", zone):
        raise ConfError(T("Ce fuseau horaire n'est pas valide. Exemple : Europe/Paris"))
    return {**out, "seconds": bool(data.get("seconds")), "week": bool(data.get("week")), "zone": zone}


def clean_color(value) -> str:
    """Couleur de fond : une teinte de la palette, « #rrggbb », ou rien."""
    value = str(value or "").strip().lower()
    if value and value not in COLORS and not re.fullmatch(r"#[0-9a-f]{6}", value):
        raise ConfError(T("Cette couleur n'est pas valide."))
    return value


def clean_text(value, most: int) -> str:
    return re.sub(r"\s+", " ", str(value or "")).strip()[:most]


def _texts(value) -> list[str]:
    return [str(x) for x in value] if isinstance(value, list) else []


def site(scheme: str, host: str, port) -> str:
    """Adresse directe d'un service, comme NPM l'appelle. Une adresse IPv6 y prend des crochets."""
    return f"{scheme}://[{host}]:{port}" if host.count(":") > 1 and not host.startswith("[") else f"{scheme}://{host}:{port}"


def host_of(url: str) -> str:
    """Nom ou adresse de la machine. Vide si l'adresse est mal écrite : dans NPM, c'est un texte libre."""
    try:
        return urllib.parse.urlsplit(url).hostname or ""
    except ValueError:
        return ""


def port_of(url: str) -> int:
    try:
        u = urllib.parse.urlsplit(url)
        return u.port or (443 if u.scheme == "https" else 80)
    except ValueError:
        return 0


def shown_host(url: str) -> str:
    """Nom et port d'une adresse, comme un navigateur les montre : sans le port ordinaire."""
    if not host_of(url):
        return url.partition("://")[2]
    u = urllib.parse.urlsplit(url)
    host = u.netloc.rpartition("@")[2].lower()
    return host.removesuffix({"http": ":80", "https": ":443"}.get(u.scheme, " "))


class _Page(HTMLParser):
    """Titre et icônes déclarées par une page, et les autres endroits où un logiciel écrit son nom."""

    def __init__(self):
        super().__init__()
        self.title, self.icons, self.hints, self.inside, self.noscript = "", [], [], False, False

    def handle_starttag(self, tag, attrs):
        a = {k: v or "" for k, v in attrs}
        self.inside = tag == "title" and not self.title
        self.noscript = self.noscript or tag == "noscript"
        if tag == "meta" and (a.get("name") or a.get("property") or "").lower() in ("application-name", "apple-mobile-web-app-title", "og:site_name", "og:title"):
            self.hints.append(a.get("content", "")[:200])
        if tag == "link" and "icon" in a.get("rel", "").lower() and "mask" not in a.get("rel", "").lower() and a.get("href"):
            size = max((int(n) for n in re.findall(r"\d+", a.get("sizes", ""))), default=0)
            score = 1000 if a["href"].lower().endswith(".svg") else size or (180 if "apple" in a["rel"].lower() else 16)
            self.icons.append((score, a["href"]))

    def handle_endtag(self, tag):
        self.inside = False
        self.noscript = self.noscript and tag != "noscript"

    def handle_data(self, data):
        if self.inside:
            self.title += data
        elif self.noscript:                        # « Pour utiliser Immich, activez JavaScript » : le titre, lui, n'est mis que par le script
            self.hints.append(data.strip()[:200])


class _WebOnly(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return super().redirect_request(req, fp, code, msg, headers, newurl) if newurl.startswith(("http://", "https://")) else None


def _opener(check: bool):
    """Les services du réseau ont souvent un certificat maison : on ne leur envoie rien de secret, seule l'image compte."""
    context = ssl.create_default_context()
    if not check:
        context.check_hostname, context.verify_mode = False, ssl.CERT_NONE
    proxy = [] if check else [urllib.request.ProxyHandler({})]
    return urllib.request.build_opener(_WebOnly, urllib.request.HTTPSHandler(context=context), *proxy)


def fetch(url: str, limit: int, check: bool = False) -> tuple[bytes, str]:
    """(contenu, adresse finale). Lève OSError ou ValueError en cas d'échec."""
    req = urllib.request.Request(url, headers={"User-Agent": f"Mozilla/5.0 HomeNetwork/{VERSION}", "Accept": "*/*"})
    try:
        with _opener(check).open(req, timeout=5) as res:
            data = res.read(limit + 1)
            if len(data) > limit:
                raise ValueError(T("réponse trop grosse"))
            return data, res.geturl()
    except http.client.HTTPException as e:         # ce port ne parle pas HTTP, ou la réponse est coupée
        raise OSError(type(e).__name__) from None


def from_library(slug: str) -> bytes:
    data, _ = fetch(LIBRARY.format(slug), MAX_ICON, check=True)
    if not image_type(data):
        raise ValueError(T("pas une image"))
    return data


class Dashboard:
    def __init__(self, folder: str):
        self.path, self.icons = os.path.join(folder, "dashboard.json"), os.path.join(folder, "icons")
        os.makedirs(self.icons, mode=0o700, exist_ok=True)
        self.lock = threading.Lock()
        saved = read_json(self.path) or {}
        self.order: list[str] = saved.get("order", [])
        self.hidden: list[str] = saved.get("hidden", [])
        # id : title, top, sub, subtext, product, color, direct, quiet ; ajoutée à la main : own, url, plain (simple lien) ou clock
        self.custom: dict[str, dict] = saved.get("tiles", {})
        self.labels: dict[str, str] = {k: v if (v := saved.get("labels", {}).get(k)) in good else good[0] for k, good in LABELS.items()}
        self.pages: list[dict] = saved.get("pages") or [dict(p) for p in PAGES]
        self.grid: dict[str, int] = {k: saved.get("grid", {}).get(k, 0) for k in GRID}
        self.found: dict[str, dict] = read_json(os.path.join(self.icons, "index.json")) or {}      # id : type, product, tried, chosen
        self.working = False
        self.last: int = saved.get("last", 0)      # dernier numéro donné : jamais repris, sinon une nouvelle tuile hériterait de l'état d'une ancienne
        # Une option, à activer dans le menu « Administration ». Les installations d'avant la 2.5.0, qui l'affichaient d'office, le gardent :
        # le choix est écrit tout de suite, pour qu'il ne change jamais de lui-même.
        self.enabled: bool = saved.get("enabled", bool(saved or self.found))
        if "enabled" not in saved:
            self._save()

    def _save(self) -> None:
        write_private(self.path, json.dumps({"order": self.order, "hidden": self.hidden, "tiles": self.custom, "pages": self.pages,
                                             "enabled": self.enabled, "grid": self.grid, "labels": self.labels, "last": self.last}, ensure_ascii=False))

    def _file(self, ident: str) -> str:
        return os.path.join(self.icons, hashlib.sha1(ident.encode()).hexdigest())

    # -- réglages ----------------------------------------------------------------

    def enable(self, on: bool) -> None:
        """Sans accueil, HomeNetwork s'ouvre sur la page Réseau et ne montre rien sans compte. Les tuiles sont gardées."""
        with self.lock:
            self.enabled = on
            self._save()

    def set_grid(self, data: dict) -> None:
        """Disposition des tuiles, et ce qu'elles affichent d'office."""
        grid = {k: 0 if str(data.get(k) or "").strip() in ("", "0") else check_int(data[k], low, high, T(what)) for k, (what, low, high) in GRID.items()}
        with self.lock:
            self.grid = grid
            self.labels = {k: data[k] if data.get(k) in good else self.labels[k] for k, good in LABELS.items()}
            self._save()

    # -- tuiles ------------------------------------------------------------------

    def picked(self) -> set[str]:
        """Tuiles choisies à la main sur une page au moins."""
        return {i for p in self.pages if p["rule"] == "pick" for i in p["ids"]}

    def tiles(self, services: list[dict]) -> tuple[list[dict], list[dict]]:
        """(tuiles visibles sur une page au moins, tuiles visibles nulle part)."""
        out = {}
        for s in services:
            n = s["npm"]
            if n and n["enabled"]:
                mine = self.custom.get(s["name"], {})
                out[s["name"]] = {
                    "id": s["name"], "own": False, "name": s["short"], "title": s["short"], "renamed": bool(mine.get("title")),
                    "proxy": f"{'https' if n['certificate_id'] else 'http'}://{s['name']}", "direct": site(n["scheme"], n["host"], n["port"]),
                    "first": "direct" if mine.get("direct") else "proxy", "quiet": bool(mine.get("quiet")), "watched": True}
        for ident, t in self.custom.items():
            if t.get("clock"):
                out[ident] = {"id": ident, "own": True, "name": T("Heure et date"), "title": t["title"] or T("Heure et date"), "renamed": bool(t["title"]), "proxy": "", "direct": "",
                              "first": "direct", "quiet": True, "watched": False, "clock": t["clock"]}
            elif t.get("own"):
                out[ident] = {"id": ident, "own": True, "name": t["title"], "title": t["title"], "renamed": True, "proxy": "", "direct": t["url"],
                              "first": "direct", "quiet": bool(t.get("quiet")), "watched": not t.get("plain")}
        for ident, t in out.items():
            icon = self.found.get(ident, {})
            t["product"] = icon.get("product", "")
            self._label(t, self.custom.get(ident, {}))
            t["icon"] = f"/api/dashboard/icon/{urllib.parse.quote(ident, safe='')}?v={int(icon['tried'])}" if icon.get("type") else ""
        place = {ident: i for i, ident in enumerate(self.order)}
        rows = sorted(out.values(), key=lambda t: (place.get(t["id"], len(place)), t["title"].lower()))
        gone = set(self.hidden) - self.picked()
        return [t for t in rows if t["id"] not in gone], [t for t in rows if t["id"] in gone]

    def _label(self, t: dict, mine: dict) -> None:
        """Titre et deuxième ligne d'une tuile, et sa couleur. Un choix est suivi à la lettre ; un produit inconnu laisse la place au nom."""
        t["color"], found = mine.get("color", ""), t["product"]
        t["product"] = mine.get("product") or found
        if t.get("clock"):
            t["sub"] = ""
            return
        host = shown_host(t[t["first"]])
        names = {"dns": "" if t["own"] else t["name"], "fqdn": host if t["own"] else t["id"], "product": t["product"]}
        if not t["own"]:
            t["title"] = mine.get("title") or names[mine.get("top") or self.labels["top"]] or t["name"]
        how = mine.get("sub") or self.labels["sub"]
        if how == "auto":                          # le produit, sinon l'adresse, sans répéter le titre
            t["sub"] = next((x for x in (t["product"], host, t["name"]) if x and x.lower() != t["title"].lower()), "")
        else:
            t["sub"] = {"none": "", "text": mine.get("subtext", "")}.get(how, names.get(how) or host)
        t["look"] = {k: mine.get(k, "") for k in ("top", "sub", "subtext", "product")} | {"names": names, "found": found}

    def layout(self, tiles: list[dict]) -> list[dict]:
        """Pages, avec les tuiles et les groupes que chacune montre. Les tuiles ont déjà leur état (« state »)."""
        out, place = [], {ident: i for i, ident in enumerate(self.order)}
        for p in self.pages:
            base, groups = [t for t in tiles if t["id"] not in self.hidden], p.get("groups", {})
            if p["rule"] == "all":
                names = [(t["id"], t["title"]) for t in base] + [(i, g["title"]) for i, g in groups.items()]
                ids = [i for i, _ in sorted(names, key=lambda x: (place.get(x[0], len(place)), x[1].lower()))]
            elif p["rule"] == "down":
                ids = [t["id"] for t in tiles if t["state"] == "down"]
            elif p["rule"] == "pick":
                have = {t["id"] for t in tiles}
                ids = [i for i in p["ids"] if i in have or i in groups]
            else:
                ids = [t["id"] for t in base if any(w in " ".join((t["title"], t["name"], t["product"], t["proxy"], t["direct"])).lower() for w in p["words"])]
            inside = {i for g in groups.values() for i in g["ids"]}
            out.append({"id": p["id"], "title": T(p["title"]), "rule": p["rule"], "tiles": [i for i in ids if i not in inside], "words": p.get("words", []),
                        "groups": {i: {"title": g["title"], "named": g["named"], "color": g.get("color", ""), "tiles": [x for x in g["ids"] if x in ids]} for i, g in groups.items()},
                        "sizes": {i: s for i, s in p.get("sizes", {}).items() if i in ids}, "base": p["id"] == BASE})
        return out

    def _page(self, ident: str) -> dict:
        for p in self.pages:
            if p["id"] == ident:
                return p
        raise ConfError(T("Cette page n'existe plus. Rechargez l'accueil."))

    def save_page(self, ident: str, data: dict) -> str:
        """Change une page, ou en ajoute une (ident vide). « place » : sa position, à partir de 0."""
        title = clean_text(data.get("title"), 30)
        if not title:
            raise ConfError(T("Donnez un titre à cette page."))
        with self.lock:
            old = self._page(ident) if ident else None
            if not old and len(self.pages) >= MOST:
                raise ConfError(T("{0} pages au maximum.", MOST))
            ident = ident or f"page-{max((int(p['id'][5:]) for p in self.pages if re.fullmatch(r'page-[0-9]+', p['id'])), default=0) + 1}"
            page = {"id": ident, "title": title, "rule": "all" if ident == BASE else str(data.get("rule"))}
            if ident != BASE and page["rule"] not in RULES[1:]:
                raise ConfError(T("Choisissez ce que cette page doit montrer."))
            if page["rule"] == "pick":
                page["ids"] = [i for i in dict.fromkeys(_texts(data.get("ids"))) if not GROUP.fullmatch(i)][:500]
            if old and page["rule"] in ("all", "pick"):
                page |= {k: old[k] for k in ("sizes", "groups") if old.get(k)}
            if page["rule"] == "pick" and page.get("groups"):      # les groupes gardent leur place, et perdent les tuiles retirées de la page
                kept = [i for i in old["ids"] if i in page["groups"] or i in page["ids"]]
                page["ids"] = kept + [i for i in page["ids"] if i not in kept]
                page["groups"] = {n: {**g, "ids": [i for i in g["ids"] if i in page["ids"]]} for n, g in page["groups"].items()}
            if page["rule"] == "text":
                page["words"] = [w for w in (w.strip().lower()[:60] for w in _texts(data.get("words"))) if w][:20]
                if not page["words"]:
                    raise ConfError(T("Indiquez au moins un mot à chercher."))
            place = self.pages.index(old) if old else len(self.pages)
            rest = [p for p in self.pages if p is not old]
            if isinstance(data.get("place"), int):
                place = max(0, min(data["place"], len(rest)))
            self.pages = [*rest[:place], page, *rest[place:]]
            self._save()
            return ident

    def delete_page(self, ident: str) -> None:
        with self.lock:
            if ident == BASE:
                raise ConfError(T("La page de base ne peut pas être supprimée, seulement renommée."))
            page = self._page(ident)
            self.pages = [p for p in self.pages if p is not page]
            self._save()

    def reorder(self, ids: list[str], page: str = BASE, groups: dict | None = None) -> None:
        """Ordre des tuiles et des groupes d'une page. « groups » : {groupe: ses tuiles}, si des tuiles ont changé de groupe."""
        with self.lock:
            ids, p = list(dict.fromkeys(str(i) for i in ids))[:500], self._page(page)
            if isinstance(groups, dict) and p["rule"] in ("all", "pick") and p.get("groups"):
                seen, fresh = set(ids), {}
                for n in p["groups"]:
                    row = groups.get(n)
                    fresh[n] = [i for i in dict.fromkeys(str(i) for i in row) if i not in seen and not GROUP.fullmatch(i)][:500] if isinstance(row, list) else []
                    seen.update(fresh[n])
                for n, g in p["groups"].items():     # une tuile absente pour l'instant reste dans son groupe
                    g["ids"] = fresh[n] + [i for i in g["ids"] if i not in seen]
            if p["rule"] == "pick":                # un service absent pour l'instant garde sa place, à la fin
                p["ids"] = [i for i in ids if i in p["ids"]] + [i for i in p["ids"] if i not in ids]
            elif p["rule"] == "all":
                self.order = ids + [i for i in self.order if i not in ids]
            else:
                raise ConfError(T("L'ordre de cette page est automatique."))
            self._save()

    def resize(self, page: str, ident: str, width, height) -> None:
        """Place prise par une tuile sur une page, en colonnes et en lignes. 1 × 1 : la taille ordinaire."""
        size = [check_int(width, 1, 20, T("La largeur de la tuile")), check_int(height, 1, 20, T("La hauteur de la tuile"))]
        with self.lock:
            p = self._page(page)
            if p["rule"] not in ("all", "pick"):
                raise ConfError(T("Le contenu de cette page est automatique."))
            sizes = {i: s for i, s in p.get("sizes", {}).items() if i != ident}
            p["sizes"] = sizes if size == [1, 1] and ident not in p.get("groups", {}) else {**sizes, ident: size}
            self._save()

    def pick(self, page: str, ident: str, on: bool) -> None:
        """Ajoute une tuile à une page choisie à la main, ou l'en retire."""
        with self.lock:
            p = self._page(page)
            if p["rule"] != "pick":
                raise ConfError(T("Le contenu de cette page est automatique."))
            p["ids"] = [i for i in p["ids"] if i != ident] + ([ident] if on else [])
            if not on:
                self._leave(p, ident)
            self._save()

    # -- groupes -----------------------------------------------------------------

    @staticmethod
    def _leave(page: dict, ident: str) -> None:
        for g in page.get("groups", {}).values():
            g["ids"] = [i for i in g["ids"] if i != ident]

    def _places(self, page: dict) -> list[str]:
        """La liste qui donne l'ordre de cette page."""
        if page["rule"] not in ("all", "pick"):
            raise ConfError(T("Le contenu de cette page est automatique."))
        return page["ids"] if page["rule"] == "pick" else self.order

    def save_group(self, page: str, ident: str, data: dict) -> str:
        """Change un groupe, ou en ajoute un en tête de page (ident vide). « ids » : ses tuiles, prises aux autres groupes."""
        title, named, color = clean_text(data.get("title"), 40), bool(data.get("named")), clean_color(data.get("color"))
        if named and not title:
            raise ConfError(T("Donnez un titre à ce groupe, ou choisissez de ne pas l'afficher."))
        with self.lock:
            p = self._page(page)
            places, groups = self._places(p), p.get("groups", {})
            if ident and ident not in groups:
                raise ConfError(T("Ce groupe n'existe plus. Rechargez la page."))
            if not ident:
                if len(groups) >= MOST_GROUPS:
                    raise ConfError(T("{0} groupes par page au maximum.", MOST_GROUPS))
                ident = f"groupe-{max((int(GROUP.fullmatch(n)[1]) for x in self.pages for n in x.get('groups', {})), default=0) + 1}"
                places.insert(0, ident)
            p["groups"] = groups
            group = groups[ident] = {"title": title or T("Groupe"), "named": named, "color": color, "ids": groups.get(ident, {}).get("ids", [])}
            if isinstance(data.get("ids"), list):
                ids = [i for i in dict.fromkeys(str(i) for i in data["ids"]) if not GROUP.fullmatch(i) and (p["rule"] == "all" or i in p["ids"])][:500]
                for i in ids:
                    if i not in group["ids"]:
                        self._leave(p, i)
                group["ids"] = [i for i in group["ids"] if i in ids] + [i for i in ids if i not in group["ids"]]
            self._save()
            return ident

    def place(self, page: str, ident: str, group: str) -> None:
        """Met une tuile dans un groupe de cette page, ou la sort du sien (group vide)."""
        with self.lock:
            p = self._page(page)
            groups = p.get("groups", {})
            if group and group not in groups:
                raise ConfError(T("Ce groupe n'existe plus. Rechargez la page."))
            if group and ident in groups[group]["ids"]:
                return
            self._leave(p, ident)
            if group:
                groups[group]["ids"].append(ident)
            self._save()

    def delete_group(self, page: str, ident: str) -> None:
        """Défait un groupe : ses tuiles prennent sa place sur la page."""
        with self.lock:
            p = self._page(page)
            places = self._places(p)
            if ident not in p.get("groups", {}):
                raise ConfError(T("Ce groupe n'existe plus. Rechargez la page."))
            ids = p["groups"].pop(ident)["ids"]
            p.get("sizes", {}).pop(ident, None)
            rest = [i for i in places if i not in ids]
            at = rest.index(ident) if ident in rest else 0
            places[:] = [i for i in rest[:at] + ids + rest[at:] if i != ident]
            self._save()

    def hide(self, ident: str) -> None:
        """Retire une tuile : celle d'un service est masquée, celle ajoutée à la main disparaît."""
        with self.lock:
            if self.custom.get(ident, {}).get("own"):
                del self.custom[ident]
                self.order, self.hidden = [i for i in self.order if i != ident], [i for i in self.hidden if i != ident]
                for p in self.pages:
                    self._leave(p, ident)
                    if p["rule"] == "pick":
                        p["ids"] = [i for i in p["ids"] if i != ident]
                self._forget(ident)
            elif ident not in self.hidden:
                self.hidden.append(ident)
            self._save()

    def only_there(self, ident: str) -> None:
        """Tuile ajoutée depuis une page choisie à la main : elle ne s'invite pas sur la page de base."""
        with self.lock:
            if ident not in self.hidden:
                self.hidden.append(ident)
                self._save()

    def show(self, ident: str) -> None:
        with self.lock:
            self.hidden = [i for i in self.hidden if i != ident]
            self._save()

    def silence(self, ident: str, quiet: bool) -> None:
        """Ne plus prévenir, ou de nouveau, quand ce service tombe."""
        with self.lock:
            self.custom[ident] = {**self.custom.get(ident, {}), "quiet": bool(quiet)}
            self._save()

    def edit(self, ident: str, data: dict, names: set[str]) -> str:
        """Change une tuile, ou en ajoute une (ident vide)."""
        title, color, how = clean_text(data.get("title"), 60), clean_color(data.get("color")), str(data.get("sub") or "")
        look = {"sub": how if how in (*LABELS["sub"], "text") else "", "subtext": clean_text(data.get("subtext"), 60) if how == "text" else "",
                "product": clean_text(data.get("product"), 40), "color": color}
        with self.lock:
            if ident in names:
                top = data.get("top") if data.get("top") in LABELS["top"] and not title else ""
                self.custom[ident] = {"title": title, "top": top, "direct": bool(data.get("direct")), "quiet": bool(data.get("quiet")), **look}
            else:
                old, clock = self.custom.get(ident, {}), isinstance(data.get("clock"), dict)
                if ident and (not old.get("own") or bool(old.get("clock")) != clock):
                    raise ConfError(T("Cette tuile n'existe plus. Rechargez la page."))
                if clock:
                    new = {"own": True, "title": title, "clock": clean_clock(data["clock"]), "color": color}
                else:
                    url = clean_link(data.get("url"))
                    if ident and old["url"] != url and not self.found.get(ident, {}).get("chosen"):
                        self._forget(ident)
                    new = {"own": True, "title": title or urllib.parse.urlsplit(url).hostname, "url": url, "quiet": bool(data.get("quiet")), "plain": bool(data.get("plain")), **look}
                if not ident:
                    self.last = max([self.last, *(int(i[6:]) for i in self.custom if re.fullmatch(r"perso-[0-9]+", i))]) + 1
                    ident = f"perso-{self.last}"
                self.custom[ident] = new
            self._save()
            return ident

    # -- icônes ---------------------------------------------------------------------

    def _forget(self, ident: str) -> None:
        self.found.pop(ident, None)
        if os.path.exists(self._file(ident)):
            os.unlink(self._file(ident))
        self._index()

    def _index(self) -> None:
        write_private(os.path.join(self.icons, "index.json"), json.dumps(self.found, ensure_ascii=False))

    def _keep(self, ident: str, data: bytes, product: str, chosen: bool) -> None:
        if data:
            write_private(self._file(ident), data)
        self.found[ident] = {"type": image_type(data), "product": product, "tried": time.time(), "chosen": chosen}
        self._index()

    def icon(self, ident: str) -> tuple[bytes, str]:
        with open(self._file(ident), "rb") as f:
            return f.read(), self.found[ident]["type"]

    def choose(self, ident: str, data: dict) -> None:
        """Icône voulue par l'utilisateur : image envoyée, nom dans la bibliothèque, ou nouvelle recherche."""
        product = self.found.get(ident, {}).get("product", "") or next((label for _, label, slug in PRODUCTS if slug == str(data.get("slug") or "").strip().lower().replace(" ", "-")), "")
        if data.get("image"):
            try:
                raw = base64.b64decode(str(data["image"]).partition(",")[2], validate=True)
            except ValueError:
                raise ConfError(T("Cette image n'a pas pu être lue."))
            if not image_type(raw) or len(raw) > MAX_ICON:
                raise ConfError(T("Il faut une image PNG, SVG, JPEG, WebP, GIF ou ICO de 1 Mo au maximum."))
        elif data.get("slug"):
            slug = str(data["slug"]).strip().lower().replace(" ", "-")
            if not re.fullmatch(r"[a-z0-9][a-z0-9.+-]{0,80}", slug):
                raise ConfError(T("Ce nom d'icône n'est pas valide. Exemple : home-assistant"))
            try:
                raw = from_library(slug)
            except (OSError, ValueError):
                raise ConfError(T("Pas d'icône « {0} » dans la bibliothèque, ou Internet est injoignable depuis ce serveur.", slug))
        else:
            with self.lock:
                self._forget(ident)
            return
        with self.lock:
            self._keep(ident, raw, product, True)

    @staticmethod
    def look(url: str, name: str) -> tuple[bytes, str]:
        """(image, logiciel reconnu) pour un site. L'image est vide si rien n'a été trouvé."""
        page, final = _Page(), url
        try:
            data, final = fetch(url, MAX_PAGE)
            page.feed(data.decode("utf-8", "replace"))
        except (OSError, ValueError, AssertionError):
            pass
        product, slug = recognise(page.title.strip(), name, page.hints)
        if slug:
            try:
                return from_library(slug), product
            except (OSError, ValueError):
                pass                               # pas d'Internet : on se contente de l'icône du site
        links = [href for _, href in sorted(page.icons, key=lambda x: -x[0])][:4]
        for href in [*links, "/favicon.ico"]:
            try:
                if href.startswith("data:"):
                    head, _, text = href.partition(",")
                    raw = base64.b64decode(text) if head.endswith("base64") else urllib.parse.unquote_to_bytes(text)
                else:
                    raw, _ = fetch(urllib.parse.urljoin(final, href), MAX_ICON)
                if image_type(raw):
                    return raw, product
            except (OSError, ValueError):
                continue
        return b"", product

    def search(self, tiles: list[dict]) -> None:
        """Cherche en arrière-plan les icônes qui manquent."""
        def due(t):
            if t.get("clock"):
                return False
            icon = self.found.get(t["id"])
            return not icon or (not icon["type"] and time.time() - icon["tried"] > RETRY)
        todo = [t for t in tiles if due(t)]
        with self.lock:
            if not todo or self.working:
                return
            self.working = True

        def one(t):
            raw, product = self.look(t["direct"], t["name"])
            with self.lock:
                if self.found.get(t["id"], {}).get("chosen"):         # choisie entre-temps : on n'y touche pas
                    return
                try:
                    self._keep(t["id"], raw, product, False)
                except OSError:                    # disque plein : on réessaiera demain, pas à chaque affichage de l'accueil
                    self.found[t["id"]] = {"type": "", "product": product, "tried": time.time(), "chosen": False}

        def work():
            try:
                with ThreadPoolExecutor(6) as pool:
                    list(pool.map(one, todo))
            finally:
                self.working = False
        threading.Thread(target=work, daemon=True, name="icons").start()
