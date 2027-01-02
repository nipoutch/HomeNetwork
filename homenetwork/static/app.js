/* Interface homenetwork. JavaScript sans dépendance ni étape de compilation.
 *
 * Règle importante : tout le texte passe par h() et donc par textContent. Le nom d'un bail
 * DHCP est choisi par l'appareil : il ne doit jamais être interprété comme du HTML. */
"use strict";

// ---------------------------------------------------------------- outils

const $ = (sel, root = document) => root.querySelector(sel);

/** Crée un élément : h("a", {class: "x", onclick: f}, "texte", autreElement). `icon` ajoute devant une icône d'icons.js. */
function h(tag, props, ...kids) {
  const el = document.createElement(tag);
  for (const [k, v] of Object.entries(props || {})) {
    if (v === undefined || v === null || v === false) continue;
    if (k === "icon") { el.append(icon(v)); continue; }
    if (k.startsWith("on")) { if (v) el.addEventListener(k.slice(2), v); }      // « ip && (() => …) » donne un texte vide quand il n'y a pas d'adresse
    else if (k === "class") el.className = v;
    else if (k === "value" || k === "checked" || k === "disabled" || k === "selected") el[k] = v;
    else el.setAttribute(k, v === true ? "" : v);
  }
  el.append(...kids.flat(Infinity).filter((x) => x !== null && x !== undefined && x !== false));
  return el;
}

async function api(path, data, again) {
  const open = !!state;
  let res;
  try {
    res = await fetch("/api/" + path, data === undefined ? { headers: { "X-Language": LANG } } : {
      method: "POST",
      headers: { "Content-Type": "application/json", "X-Requested-With": "homenetwork", "X-Language": LANG },
      body: JSON.stringify(data),
    });
  } catch {
    throw new Error(_("L'interface ne répond plus. Vérifiez que le service homenetwork tourne."));
  }
  const out = await res.json().catch(() => ({ error: _("Réponse inattendue du serveur ({0}).", res.status) }));
  if (res.status === 401 && out.login) {
    // Un nouveau mot de passe renouvelle la session : ce qui est parti juste avant arrive avec l'ancienne. Un second essai, avec la nouvelle.
    if (open && !again) await new Promise((done) => setTimeout(done, 700));
    if (open && !again && state) return api(path, data, true);
    if (!open || state) {                    // sinon, une autre demande a déjà ramené à la connexion
      state = null;
      configured = out.configured;
      homeOn = out.home !== false;
      enter();
    }
    throw Object.assign(new Error(_("Session expirée.")), { silent: true });
  }
  if (out.confirm) { await proveMyself(out.confirm); return api(path, data); }
  if (!res.ok) throw Object.assign(new Error(out.error), { log: out.log, code: out.code, otp: out.otp, wrong: out.wrong });
  return out;
}

/** Champ d'un code à six chiffres. Le sixième chiffre valide le formulaire. */
function codeInput() {
  const input = h("input", { class: "code6", autocomplete: "one-time-code", inputmode: "numeric", maxlength: "7", spellcheck: "false", name: "code", placeholder: "123 456" });
  input.addEventListener("input", () => { if (/^\d{6}$/.test(input.value.replace(/\s/g, ""))) input.form.requestSubmit(); });
  return input;
}

/** Le serveur veut être sûr que c'est bien vous, avant ce qui donne un accès durable ou fait sortir des secrets, si vous ne l'avez pas prouvé depuis dix minutes.
 *  `kind` : « password », ou « code » si la double authentification est active. */
function proveMyself(kind) {
  return new Promise((done, stop) => {
    const code = kind === "code", input = code ? codeInput() : h("input", { type: "password", autocomplete: "current-password" });
    let good = false;
    const d = formDialog({ title: code ? _("Confirmez avec un code") : _("Confirmez votre mot de passe"), action: _("Continuer"), body: [
      h("p", {}, _("Cette action donne accès à d'autres machines, à des comptes ou à des secrets."), " ", code ? _("Le code n'est plus demandé pendant dix minutes.") : _("Le mot de passe n'est plus demandé pendant dix minutes.")),
      field(code ? _("Code à six chiffres") : _("Mot de passe de « {0} »", state.user.name), input, code && _("Affiché par l'application de votre téléphone."))],
      save: async () => { try { await api("me/confirm", { [kind]: input.value }); good = true; } catch (e) { input.select(); throw e; } } });
    d.addEventListener("close", () => good ? done() : stop(Object.assign(new Error(_("Action non confirmée.")), { silent: true })));
    input.focus();
  });
}

/** `look` : « panne » ou « bon », pour ce que la surveillance annonce ; il reste alors plus longtemps. */
function toast(text, look = "") {
  const el = h("div", { class: "toast " + look, icon: { panne: "triangle-alert", bon: "check" }[look] }, text);
  $("#toasts").append(el);
  setTimeout(() => el.remove(), look ? 9000 : 4500);
}

/** Copie un texte. Sans HTTPS, le navigateur n'offre que l'ancienne méthode. `what` : ce qu'on dit avoir copié. */
async function copy(text, what = text) {
  try { await navigator.clipboard.writeText(text); } catch {
    const area = h("textarea", { value: text, class: "hors-ecran" });
    ([...document.querySelectorAll("dialog[open]")].pop() || document.body).append(area);      // derrière un dialogue, rien ne se sélectionne
    area.select();
    document.execCommand("copy");
    area.remove();
  }
  toast(_("Copié : {0}", what));
}

/** « 1 ligne », « 3 lignes » : le nombre, puis le mot. En français, zéro est au singulier. */
const isMany = (n) => (LANG === "fr" ? n > 1 : n !== 1);
const plural = (n, one, many) => `${n} ${isMany(n) ? many : one}`;
/** La même chose pour une phrase entière : {0} est le nombre, {1} et la suite sont `args`. */
const several = (n, one, many, ...args) => fillIn(isMany(n) ? many : one, [n, ...args]);
const ipNum = (ip) => ip.split(".").reduce((a, b) => a * 256 + +b, 0);

function duration(seconds) {
  const m = Math.max(0, Math.round(seconds / 60));
  if (m < 1) return _("moins d'une minute");
  // Espaces insécables : « 2 h 00 » ne se coupe pas en fin de ligne.
  if (m < 60) return `${m}\u00a0min`;
  if (m < 48 * 60) return _("{0} h {1}", Math.floor(m / 60), String(m % 60).padStart(2, "0"));
  return _("{0} jours", Math.floor(m / 1440));
}

const dateTime = (t) => new Date(t * 1000).toLocaleString(LOCALE, { dateStyle: "long", timeStyle: "short" });

/** Affiche un nom avec le domaine local estompé. */
function nameNode(name, domain) {
  if (domain && name.endsWith("." + domain)) return [name.slice(0, -domain.length - 1), h("span", { class: "domaine" }, "." + domain)];
  return [name];
}

/** Empêche le double clic et montre que ça travaille. */
async function busy(button, label, work) {
  const before = [...button.childNodes];
  button.disabled = true;
  button.textContent = label;
  try { return await work(); } finally { button.disabled = false; button.replaceChildren(...before); }
}

// ---------------------------------------------------------------- dialogues

function openDialog(content, large) {
  const d = h("dialog", { class: large ? "large" : "", onclose: () => d.remove() }, content);
  d.addEventListener("mousedown", (e) => { if (e.target === d) d.close(); });
  document.body.append(d);
  d.showModal();
  return d;
}

function showError(err, title = _("Ça n'a pas fonctionné")) {
  if (err.silent) return;
  const d = openDialog(h("div", { class: "contenu" },
    h("h2", {}, title), h("p", {}, err.message),
    err.log && h("pre", { class: "petit" }, err.log),
    h("div", { class: "boutons" }, h("button", { class: "btn", onclick: () => d.close() }, _("Fermer")))), !!err.log);
}

/** Demande confirmation puis exécute ; l'erreur éventuelle s'affiche dans le dialogue. */
function confirmDialog({ title, text, action, working, danger = true, options = [], run }) {
  const error = h("p", { class: "erreur", role: "alert", hidden: true });
  const boxes = options.map((o) => h("input", { type: "checkbox", checked: o.checked }));
  const ok = h("button", { class: danger ? "btn danger" : "btn fort", onclick: () => busy(ok, working, async () => {
    try { await run(...boxes.map((b) => b.checked)); d.close(); } catch (e) { error.textContent = e.message; error.hidden = false; }
  }) }, action);
  const d = openDialog(h("div", { class: "contenu" }, h("h2", {}, title), h("p", {}, text),
    boxes.map((b, i) => h("label", { class: "coche" }, b, h("span", {}, options[i].label, options[i].hint && h("small", { class: "faible" }, options[i].hint)))), error,
    h("div", { class: "boutons" }, h("button", { class: "btn", onclick: () => d.close() }, _("Annuler")), ok)));
}

// ---------------------------------------------------------------- menu du clic droit

let closeMenu = () => {};

/** Menu à l'endroit du clic. `groups` : listes séparées par un trait, faites de {label, run, danger}, {label, href, current} ou {node}. */
function openMenu(x, y, title, groups, closed = () => {}) {
  closeMenu();
  const before = document.activeElement;
  const items = groups.map((g) => g.filter(Boolean)).filter((g) => g.length);
  if (!items.length) return;                 // rien à proposer, à un compte en lecture seule par exemple
  const el = h("div", { class: "menu", role: "menu", "aria-label": title.join(", ") },
    h("p", {}, h("strong", { class: "num" }, title[0]), title[1] && h("span", {}, title[1])),
    items.map((g) => [h("hr"), g.map((i) => i.node ? i.node : i.href ? h("a", { role: "menuitem", href: i.href, class: i.mark ? "pastille" : "", title: i.mark || null, "aria-current": i.current && "page", onclick: () => closeMenu(), icon: i.icon }, i.label) : h("button", { role: "menuitem", class: i.danger ? "danger" : "", icon: i.icon, onclick: () => { closeMenu(); i.run(); } }, i.label))]));
  const outside = (e) => { if (!el.contains(e.target)) closeMenu(); };
  const key = (e) => {
    if (e.target.tagName === "SELECT" && !["Escape", "Tab"].includes(e.key)) return;      // les flèches choisissent le délai
    const all = [...el.querySelectorAll("button, a, select")], at = all.indexOf(document.activeElement);
    if (e.key === "Escape" || e.key === "Tab") closeMenu();
    else if (e.key === "ArrowDown") all[(at + 1) % all.length].focus();
    else if (e.key === "ArrowUp") all[(at + all.length - 1) % all.length].focus();
    else return;
    e.preventDefault();
  };
  closeMenu = () => {
    el.remove();
    document.removeEventListener("pointerdown", outside, true);
    document.removeEventListener("keydown", key, true);
    window.removeEventListener("resize", closeMenu);
    closeMenu = () => {};
    closed();
    if (before && before.isConnected) before.focus({ preventScroll: true });
  };
  document.body.append(el);
  el.style.left = Math.max(8, Math.min(x, innerWidth - el.offsetWidth - 8)) + "px";
  el.style.top = Math.max(8, Math.min(y, innerHeight - el.offsetHeight - 8)) + "px";
  document.addEventListener("pointerdown", outside, true);
  document.addEventListener("keydown", key, true);
  window.addEventListener("resize", closeMenu);
  el.querySelector("button, a").focus({ preventScroll: true });
}

/** Bouton du bandeau qui ouvre un menu juste en dessous ; un second clic le referme. */
function dropButton(attrs, title, groups) {
  let wasOpen = false, closedAt = -1000;          // le menu se ferme dès l'appui, juste avant que le bouton n'en soit averti
  const b = h("button", { ...attrs, "aria-haspopup": "menu", "aria-expanded": "false", onpointerdown: (e) => { wasOpen = closedAt >= e.timeStamp; }, onclick: () => {
    if (wasOpen) { wasOpen = false; return; }
    const box = b.getBoundingClientRect();
    openMenu(innerWidth, box.bottom + 4, title(), groups(), () => { closedAt = performance.now(); b.setAttribute("aria-expanded", "false"); });
    b.setAttribute("aria-expanded", "true");
    const el = $(".menu");
    el.style.left = Math.max(8, box.right - el.offsetWidth) + "px";
    if (box.bottom + el.offsetHeight + 12 > innerHeight && box.top > el.offsetHeight) el.style.top = box.top - el.offsetHeight - 6 + "px";
  } });
  return b;
}

function field(label, input, hint) {
  return h("label", { class: "champ" }, h("span", {}, label), input, hint && h("small", {}, hint));
}

/** Formulaire en dialogue : `build` renvoie {body, read} ; `save` reçoit les valeurs lues. */
function formDialog({ title, body, action, save, extra, working = _("Vérification…") }) {
  const error = h("p", { class: "erreur", role: "alert", hidden: true });
  const ok = h("button", { class: "btn fort", type: "submit" }, action);
  const form = h("form", { novalidate: true, onsubmit: (e) => {
    e.preventDefault();
    busy(ok, working, async () => {
      error.hidden = true;
      try { if (await save() !== false) d.close(); } catch (err) { if (!err.silent) { error.textContent = err.message; error.hidden = false; } }
    });
  } }, h("h2", {}, title), body, error,
    h("div", { class: "boutons" }, extra, h("button", { class: "btn", type: "button", onclick: () => d.close() }, _("Annuler")), ok));
  const d = openDialog(form);
  return d;
}

function diffNode(text) {
  return h("pre", { class: "diff" }, text.split("\n").slice(2).map((line) =>
    h("span", { class: line.startsWith("@@") ? "pos" : line.startsWith("+") ? "plus" : line.startsWith("-") ? "moins" : "" },
      line.startsWith("@@") ? "⋯" : line, "\n")));
}

// ---------------------------------------------------------------- cadre général

// Le troisième élément réserve la page aux administrateurs. L'accueil a des sous-pages : #accueil/panne.
const ICON = { accueil: "house", reseau: "network", dns: "signpost", proxy: "waypoints", reglages: "settings", fichiers: "file-text", service: "activity", notifications: "bell", assistant: "list-checks", connexions: "square-terminal", historique: "history", comptes: "users" };
const PAGES = { accueil: [_("Accueil"), pageHome], reseau: [_("Réseau"), pageNetwork], dns: ["DNS", pageDns], proxy: [_("Proxy"), pageProxies], reglages: [_("Réglages"), pageSettings],
  fichiers: [_("Fichiers"), pageFiles], service: [_("Service"), pageService], notifications: [_("Notifications"), pageNotify, true], connexions: [_("Connexions"), pageRemote, true], historique: [_("Historique"), pageHistory], comptes: [_("Comptes"), pageAccounts, true], assistant: [_("Configuration guidée"), pageGuide, true] };
const FRONT = ["accueil", "reseau"];      // hors du menu « Administration » : l'accueil s'ouvre par le nom « HomeNetwork », Réseau par son onglet
const canEdit = () => state && state.user.role === "admin";
let state = null;        // dernier /api/state
let current = null;      // page affichée
let dirty = false;       // saisie non enregistrée (réglages, fichiers)
let wanted = null;       // filtre à ouvrir en arrivant sur la page Réseau
let sheet = null;        // redessine la fiche d'adresse ouverte

let configured = true;   // faux tant qu'aucun compte n'existe
let homeOn = true;       // page d'accueil activée
let loaded = "";         // version de HomeNetwork au chargement de cette page

const pageId = () => { const id = location.hash.slice(1).split("/")[0]; return id in PAGES && (id !== "accueil" || homeOn) && (!state || !PAGES[id][2] || canEdit()) ? id : homeOn ? "accueil" : "reseau"; };
const subPage = () => decodeURIComponent(location.hash.split("/")[1] || "");

/** Sans compte : l'accueil s'affiche, toute autre page demande de se connecter. */
function enter() {
  if (pageId() !== "accueil") showLogin();
  else if (current && current.id === "accueil" && current.turn && !$("#moi")) current.turn();      // déjà sans compte : une autre feuille de l'accueil
  else showGuest();
}

function leave() {
  closeMenu();
  state = null;
  seen = NOTHING;
  faultsSeen = null;
  quit(current);
  current = null;
  dirty = false;
  document.querySelectorAll("dialog").forEach((d) => d.close());
  document.body.classList.remove("attente");
  document.body.classList.add("lecture");
  document.title = "HomeNetwork";
}

async function showGuest() {
  leave();
  const root = h("div", {}), mine = current = { id: "accueil" };
  $("#app").replaceChildren(h("header", { class: "bandeau" }, h("div", {}, brand(),
    h("div", { class: "etat" }, h("button", { class: "btn", onclick: showLogin }, _("Se connecter")), themeButton()))), h("main", { id: "page" }, root));
  try { await pageHome(root, mine); } catch (e) { if (current === mine && !e.silent) root.replaceChildren(h("p", { class: "erreur" }, e.message)); }
}

/** Le choix de la langue sur la page de connexion : pour ce navigateur, puis pour le compte qui s'y connecte. */
function languageMenu() {
  const box = h("select", { class: "langue", "aria-label": "Language" }, Object.entries(LANGS).map(([id, name]) => h("option", { value: id, selected: id === LANG, lang: id }, name)));
  box.addEventListener("change", () => { if (keep("lang", box.value) && keep("langue-choisie", "1")) location.reload(); });
  return box;
}

/** Applique la langue et les couleurs du compte, sinon celles du serveur. Vrai si la page se recharge, dans l'autre langue. */
function wear(user, look) {
  setColor(user.color || look.color);
  if (user.lang && user.lang !== LANG && keep("lang", user.lang)) { location.reload(); return true; }
  return false;
}

function showLogin() {
  leave();
  const error = h("p", { class: "erreur", role: "alert", hidden: configured !== false },
    _("Aucun compte défini. Sur le serveur, lancez « homenetwork passwd »."));
  const user = h("input", { autocomplete: "username", autocapitalize: "none", spellcheck: "false", name: "user" });
  const input = h("input", { type: "password", autocomplete: "current-password", name: "password" });
  const ok = h("button", { class: "btn fort" }, _("Se connecter"));
  const code = codeInput(), first = h("div", {}, field(_("Identifiant"), user), field(_("Mot de passe"), input));
  const reset = h("code", {}), second = h("div", { hidden: true }, field(_("Code à six chiffres"), code, _("Affiché par l'application de votre téléphone.")),
    h("p", { class: "faible petit" }, _("Téléphone perdu ? Sur le serveur, en root : "), reset));
  $("#app").replaceChildren(h("div", { class: "connexion" }, h("form", { onsubmit: (e) => {
    e.preventDefault();
    busy(ok, _("Connexion…"), async () => {
      error.hidden = true;
      try { await api("login", { user: user.value, password: input.value, code: code.value }); start(); } catch (err) {
        // Le mot de passe est bon : reste le code. Sinon, on revient au début.
        const next = err.otp || !second.hidden && !err.wrong;
        first.hidden = next;
        reset.textContent = `homenetwork otp-reset ${user.value.trim().toLowerCase()}`;
        second.hidden = !next;
        if (!err.otp) { error.textContent = err.message; error.hidden = false; }
        code.value = "";
        (next ? code : input).focus();
        if (!next) input.select();
      }
    });
  } }, h("h1", {}, brand()), first, second, error, ok,
    homeOn && h("button", { class: "btn", type: "button", onclick: () => { history.replaceState(null, "", "#accueil"); showGuest(); } }, _("Retour à l'accueil")), languageMenu())));
  user.focus();
}

/** Le nom, avec sa marque : un petit plan d'adresses. */
function brand() {
  const NS = "http://www.w3.org/2000/svg", svg = document.createElementNS(NS, "svg");
  svg.setAttribute("viewBox", "0 0 26 26");
  svg.setAttribute("aria-hidden", "true");
  for (let i = 0; i < 9; i++) {
    const cell = document.createElementNS(NS, "rect");
    for (const [k, v] of Object.entries({ x: 1 + (i % 3) * 8.5, y: 1 + Math.floor(i / 3) * 8.5, width: 7, height: 7, rx: 2, opacity: [1, 2, 3, 7].includes(i) ? .38 : 1 })) cell.setAttribute(k, v);
    svg.append(cell);
  }
  return h("span", { class: "titre" }, svg, "HomeNetwork");
}

function frame() {
  $("#app").replaceChildren(
    h("header", { class: "bandeau" }, h("div", {},
      h("a", { id: "marque" }, brand()),
      h("nav", { "aria-label": _("Pages") }, h("a", { href: "#reseau", icon: ICON.reseau }, PAGES.reseau[0])),
      h("div", { class: "etat" }, adminButton(), userButton()))),
    h("div", { id: "pannes" }), h("div", { id: "alertes" }), h("main", { id: "page" }), h("footer", { class: "pied" }, h("div", {}, h("span", { id: "version" }), outside("", "GitHub"), h("button", { type: "button", onclick: about }, _("À propos")))),
    h("div", { id: "attentes" }));
}

/** Lien vers le dépôt : son accueil, ou une page dedans. */
const outside = (path, text, look = "") => h("a", { class: look, href: `https://github.com/${state ? state.repo : ""}${path}`, target: "_blank", rel: "noreferrer" }, text);

/** Ce dont HomeNetwork a besoin, avec les versions en place et les licences : lu à l'ouverture. */
function credits() {
  const list = h("div", {}), link = (url, text) => h("a", { href: url, target: "_blank", rel: "noreferrer" }, text);
  const box = h("details", { class: "credits" }, h("summary", {}, _("Dépendances et licences")), list);
  const table = (title, rows) => [h("h3", { class: "petit" }, title), h("table", {}, h("thead", {}, h("tr", {}, [_("Nom"), _("Version"), _("Licence")].map((x) => h("th", {}, x)))),
    h("tbody", {}, rows.map((x) => h("tr", {}, h("td", {}, link(x.url, x.name)), h("td", {}, x.version || "–"), h("td", {}, x.licence)))))];
  box.addEventListener("toggle", async () => {
    if (!box.open || list.firstChild) return;
    list.append(h("p", { class: "faible petit" }, _("Lecture…")));
    try {
      const x = await api("credits");
      list.replaceChildren(...table(_("Fournies par le système"), x.installed), h("p", { class: "faible petit" }, _("Mises à jour avec lui, par apt.")),
        ...table(_("Livrées avec HomeNetwork"), x.shipped), h("p", { class: "faible petit" }, link("/static/licences.txt", _("Textes de ces licences"))));
    } catch (e) { list.replaceChildren(h("p", { class: "erreur" }, e.message)); }
  });
  return box;
}

/** « À propos » : au bas de chaque page, et à la fin du menu « Administration ». */
function about() {
  const d = openDialog(h("div", { class: "contenu apropos" }, h("h2", {}, brand()),
    h("p", {}, _("Interface web pour dnsmasq et Nginx Proxy Manager, pensée pour la maison et les petits bureaux.")),
    h("dl", { class: "faits" }, [[_("Version"), state.version], ["dnsmasq", state.dnsmasq || _("version inconnue")], [_("Machine"), state.host]].flatMap(([k, v]) => [h("dt", {}, k), h("dd", {}, v)])),
    h("p", { class: "liens" }, outside("", _("Code sur GitHub"), "btn"), outside(`/releases/tag/v${state.version}`, _("Nouveautés de la {0}", state.version), "btn"), outside(`/blob/main/README${LANG === "fr" ? ".fr" : ""}.md`, _("Mode d'emploi"), "btn")),
    h("p", { class: "faible petit" }, _("Logiciel libre, sans aucune garantie, sous "), outside("/blob/main/LICENSE", _("licence GPL version 3")), "."),
    credits(),
    h("div", { class: "boutons" }, h("button", { class: "btn fort", onclick: () => d.close() }, _("Fermer")))));
}

function adminButton() {
  const b = dropButton({ class: "btn deroule", id: "admin" }, () => [_("Administration")], () => [Object.entries(PAGES).filter(([id, [, , admin]]) => !FRONT.includes(id) && (!admin || canEdit()))
    .map(([id, [label]]) => ({ label, icon: ICON[id], href: "#" + id, current: !!current && current.id === id, mark: id === "service" && news() })),
    canEdit() ? [{ label: _("Adresses du plan"), icon: "scan-search", run: () => scopeForm().catch(showError) }, { label: _("Listes de ports"), icon: "ethernet-port", run: () => presetsDialog().catch(showError) }] : [],
    !canEdit() ? [] : homeOn ? [{ label: current && current.arranging && current.arranging() ? _("Terminer la personnalisation") : _("Personnaliser l'accueil"), icon: "layout-dashboard", run: arrangeHome },
      { label: _("Désactiver l'accueil"), icon: "house", run: () => switchHome(false).catch(showError) }]
      : [{ label: _("Activer l'accueil"), icon: "house", run: askHome }],
    [{ label: _("À propos"), icon: "info", run: about }]]);
  b.append(icon("sliders-horizontal"), _("Administration"));
  return b;
}

/** L'accueil est une option. Le désactiver se défait en un clic ; l'activer montre des services sans compte, donc on prévient. */
async function switchHome(on) {
  await api("dashboard/enabled", { on });
  await refreshState();
  if (on) location.hash = "#accueil";
  toast(on ? _("Accueil activé. Pour y revenir, cliquez sur « HomeNetwork ».") : _("Accueil désactivé. Vos tuiles sont gardées."));
}
const askHome = () => confirmDialog({ title: _("Activer l'accueil ?"), action: _("Activer"), working: "…", danger: false,
  text: _("Il montre une tuile par service, avec son état. Toute personne qui peut ouvrir HomeNetwork le voit sans compte ; les autres pages en demandent toujours un."), run: () => switchHome(true) });

/** « Personnaliser l'accueil », depuis n'importe quelle page. */
let wantArrange = false;
function arrangeHome() {
  if (current && current.arrange) return current.arrange();
  wantArrange = true;
  location.hash = "#accueil";
}

/** Nouvelles versions qui attendent, à installer page Service. */
const news = () => [state.package && `dnsmasq ${state.package.version}`, state.update && `HomeNetwork ${state.update}`].filter(Boolean).join(_(" et ")) + (state.package && state.update ? _(" sont disponibles") : state.package || state.update ? _(" est disponible") : "");

/** Le bandeau dit quelle page est ouverte, même quand elle vient du menu. */
function markPage(id) {
  document.querySelectorAll(".bandeau nav a, #marque").forEach((a) => a.hash === "#" + id ? a.setAttribute("aria-current", "page") : a.removeAttribute("aria-current"));
  const b = $("#admin"), inside = !FRONT.includes(id);
  b.classList.toggle("actif", inside);
  b.setAttribute("aria-label", inside ? _("Administration, page {0}", PAGES[id][0]) : _("Administration"));
}

const whoAmI = () => state.user.label || state.user.name;

function userButton() {
  const dark = () => document.documentElement.dataset.theme === "dark";
  return dropButton({ class: "btn deroule", id: "moi" }, () => [whoAmI(), [state.user.label && state.user.name, ROLE_TEXT[state.user.role]].filter(Boolean).join(", ")], () => [
    [{ label: _("Mon compte"), icon: "circle-user", run: () => myAccount().catch(showError) }, { label: _("Changer mon mot de passe"), icon: "key-round", run: myPassword }, { label: _("Double authentification"), icon: "shield-check", run: () => myCodes().catch(showError) }],
    [{ label: _("Langue et couleurs"), icon: "palette", run: lookForm }, { label: dark() ? _("Passer au thème clair") : _("Passer au thème sombre"), icon: dark() ? "sun" : "moon", run: () => setTheme(dark() ? "light" : "dark") }],
    [{ label: _("Se déconnecter"), icon: "log-out", run: logOut }]]);
}

/** Thèmes de couleur : identifiant (themes.css, look.py) et nom. */
const THEMES = [["orange", _("Orange")], ["bleu", _("Bleu")], ["turquoise", _("Turquoise")], ["vert", _("Vert")], ["violet", _("Violet")], ["ardoise", _("Ardoise")]];

/** Des pastilles, une par thème, essayé dès qu'on clique. */
function themePicker(change = () => {}) {
  const now = () => document.documentElement.dataset.couleur || "orange";
  const row = h("div", { class: "themes", role: "radiogroup", "aria-label": _("Couleurs") }, THEMES.map(([id, name]) => h("label", { "data-couleur": id }, h("input", { type: "radio", name: "couleur", value: id, checked: id === now(),
    onchange: () => { setColor(id); change(id); } }), h("i", { "aria-hidden": "true" }), h("span", {}, name))));
  return { row, get value() { return now(); } };
}

/** « Langue et couleurs » : pour son compte, et pour tout le monde si on administre le serveur. */
function lookForm() {
  const before = document.documentElement.dataset.couleur, theme = document.documentElement.dataset.theme, colors = themePicker();
  const lang = h("select", {}, Object.entries(LANGS).map(([id, name]) => h("option", { value: id, selected: id === LANG, lang: id }, name)));
  const mode = h("select", {}, [["dark", _("Sombre")], ["light", _("Clair")]].map(([id, name]) => h("option", { value: id, selected: id === theme }, name)));
  mode.addEventListener("change", () => setTheme(mode.value));
  const all = h("input", { type: "checkbox" });
  let saved = false;
  const d = formDialog({ title: _("Langue et couleurs"), action: _("Enregistrer"), body: [
    h("div", { class: "deux" }, field(_("Langue"), lang), field(_("Thème"), mode, _("Dans ce navigateur."))),
    h("fieldset", { class: "cases seule" }, h("legend", {}, _("Couleurs")), colors.row),
    canEdit() && h("label", { class: "coche" }, all, h("span", {}, _("Aussi par défaut sur ce serveur"), h("small", { class: "faible" }, _("Pour l'accueil, la page de connexion, les alertes, et les comptes qui n'ont rien choisi."))))],
    save: async () => {
      await api("me/look", { lang: lang.value, color: colors.value, everyone: all.checked });
      saved = true;
      if (lang.value !== LANG && keep("lang", lang.value)) location.reload(); else toast(_("Affichage enregistré."));
    } });
  d.addEventListener("close", () => { if (!saved) { setColor(before); setTheme(theme); } });
}

async function logOut() {
  if (dirty && !confirm(_("Des changements n'ont pas été enregistrés sur cette page. Se déconnecter quand même ?"))) return;
  try { await api("logout", {}); } catch (e) { return showError(e); }
  history.replaceState(null, "", "#accueil");
  if (homeOn) showGuest(); else showLogin();
}

/** Fiche du compte connecté. */
async function myAccount() {
  const me = await api("me"), label = h("input", { value: me.label, autocomplete: "name", maxlength: "40", placeholder: me.name });
  const fact = (name, value) => value && [h("dt", {}, name), h("dd", {}, value)];
  const closeOthers = h("button", { class: "lien", type: "button", onclick: async () => {
    try { await api("me/others/close", {}); d.close(); toast(_("Autres sessions fermées.")); } catch (e) { showError(e); }
  } }, me.others.length > 1 ? _("Fermer ces sessions") : _("Fermer cette session"));
  const d = formDialog({ title: _("Mon compte"), action: _("Enregistrer"), body: [
    h("dl", { class: "faits" }, fact(_("Identifiant"), me.name), fact(_("Rôle"), ROLE_TEXT[me.role]), fact(_("Créé le"), me.created && dateTime(me.created)), fact(_("Dernière connexion"), me.last && dateTime(me.last)), fact(_("Celle d'avant"), me.previous && dateTime(me.previous)),
      fact(_("Double authentification"), me.otp ? _("Active depuis le {0}", dateTime(me.otp)) : _("Inactive")),
      me.others.length > 0 && [h("dt", {}, _("Ouvert aussi sur")), h("dd", {}, me.others.map((x) => h("div", {}, _("{0}, depuis le {1}", x.ip, dateTime(x.born)))), closeOthers)]),
    field(_("Nom affiché"), label, _("Montré en haut à droite. Vous vous connectez toujours avec votre identifiant."))],
  extra: h("button", { class: "btn gauche", type: "button", onclick: () => { d.close(); myPassword(); } }, _("Changer mon mot de passe")),
  save: async () => { await api("me", { label: label.value }); await reload(); toast(_("Compte enregistré.")); } });
}

/** QR code dessiné ici : le secret ne passe par aucun site. Toujours noir sur blanc, sinon les téléphones le lisent mal. */
function qrNode(rows) {
  const NS = "http://www.w3.org/2000/svg", svg = document.createElementNS(NS, "svg"), path = document.createElementNS(NS, "path"), size = rows.length + 8;
  svg.setAttribute("viewBox", `0 0 ${size} ${size}`);
  svg.setAttribute("class", "qr");
  svg.setAttribute("role", "img");
  svg.setAttribute("aria-label", _("QR code à lire avec l'application"));
  path.setAttribute("d", rows.flatMap((row, y) => [...row.matchAll(/1+/g)].map((m) => `M${m.index + 4} ${y + 4}h${m[0].length}v1h-${m[0].length}z`)).join(""));
  svg.append(path);
  return svg;
}

/** Active ou désactive la double authentification du compte connecté. */
async function myCodes() {
  const me = await api("me"), code = codeInput(), lost = [_("Téléphone perdu ou cassé : sur le serveur, en root, "), h("code", {}, `homenetwork otp-reset ${me.name}`), "."];
  if (me.otp) {
    formDialog({ title: _("Désactiver la double authentification ?"), action: _("Désactiver"), body: [
      h("p", {}, _("Active depuis le {0}. Sans elle, le mot de passe suffira pour se connecter à ce compte. Pour changer de téléphone, désactivez-la, puis activez-la de nouveau.", dateTime(me.otp))),
      field(_("Code à six chiffres"), code, _("Affiché par l'application de votre téléphone.")), h("p", { class: "faible petit" }, lost)],
    save: async () => { try { await api("me/otp/disable", { code: code.value }); } catch (e) { code.select(); throw e; } toast(_("Double authentification désactivée.")); } });
    return code.focus();
  }
  const x = await api("me/otp/start", {});
  formDialog({ title: _("Activer la double authentification"), action: _("Activer"), body: [
    h("p", {}, _("Un code à six chiffres, qui change toutes les trente secondes, sera demandé en plus du mot de passe à chaque connexion.")),
    location.protocol === "http:" && !["localhost", "127.0.0.1"].includes(location.hostname) && h("p", { class: "avertissement" }, _("Cette page est ouverte en http:// : le secret ci-dessous passe en clair sur votre réseau. Si vous avez une adresse en https://, activez-la plutôt depuis elle.")),
    h("ol", { class: "etapes" },
      h("li", {}, _("Dans votre application (Aegis, Google Authenticator, Bitwarden…), ajoutez un compte et lisez ce QR code."),
        h("div", { class: "secret-otp" }, qrNode(x.qr), h("div", {}, h("p", { class: "petit faible" }, _("Ou tapez cette clé :")), h("p", {}, h("code", {}, x.secret.replace(/(.{4})(?=.)/g, "$1 "))),
          h("button", { class: "btn petit", type: "button", onclick: () => copy(x.secret, _("Clé")) }, _("Copier")),
          h("p", { class: "tactile" }, h("a", { class: "lien", href: x.link }, _("Ouvrir dans l'application")))))),
      h("li", {}, field(_("Donnez le code qu'elle affiche"), code))),
    h("p", { class: "faible petit" }, _("Vos autres sessions seront fermées. "), lost)],
  save: async () => { try { await api("me/otp/enable", { code: code.value }); } catch (e) { code.select(); throw e; } toast(_("Double authentification activée.")); } });
  code.focus({ preventScroll: true });
}

const LENGTH = _("12 caractères au minimum. Une phrase de quelques mots se retient bien.");
const newPassword = () => h("input", { type: "password", autocomplete: "new-password" });

function myPassword() {
  const old = h("input", { type: "password", autocomplete: "current-password" }), a = newPassword(), b = newPassword();
  formDialog({ title: _("Changer mon mot de passe"), action: _("Changer"), body: [field(_("Mot de passe actuel"), old),
    field(_("Nouveau mot de passe"), a, LENGTH), field(_("Encore une fois"), b)],
  save: async () => {
    if (a.value !== b.value) throw new Error(_("Les deux mots de passe sont différents."));
    await api("me/password", { current: old.value, password: a.value });
    toast(_("Mot de passe changé. Vos autres sessions sont fermées."));
  } });
}

function themeButton() {
  const dark = () => document.documentElement.dataset.theme === "dark", label = () => [icon(dark() ? "sun" : "moon"), dark() ? _("Thème clair") : _("Thème sombre")];
  const b = h("button", { class: "btn", onclick: () => { setTheme(dark() ? "light" : "dark"); b.replaceChildren(...label()); } }, label());
  return b;
}

async function refreshState() {
  const now = await api("state");
  if (!state) return;                        // déconnecté pendant la demande
  state = now;
  // HomeNetwork a été mis à jour depuis un autre appareil : cette page a encore l'ancienne interface. Elle attend la fin d'une saisie.
  loaded = loaded || state.version;
  if (loaded !== state.version && !dirty && !$("dialog[open]") && !(current && current.arranging && current.arranging())) return location.reload();
  const s = state.service, p = state.pending;
  homeOn = state.home;
  const mark = $("#marque");
  mark.href = homeOn ? "#accueil" : "#reseau";
  mark.title = homeOn ? _("Accueil") : "";
  mark.setAttribute("aria-label", homeOn ? _("HomeNetwork, accueil") : "HomeNetwork");
  if (!homeOn && current && current.id === "accueil") route();
  faultAlert();
  document.title = document.title.replace(/^(\(\d+\) )?.*/, "$1") + _("HomeNetwork, {0}", state.host);
  document.body.classList.toggle("lecture", !canEdit());

  // Pastille sur « Service » quand une nouvelle version de HomeNetwork ou de dnsmasq attend.
  const tab = $("#admin");
  tab.classList.toggle("pastille", !!news());
  tab.title = news() && news() + _(", page Service");
  $("#version").textContent = `HomeNetwork ${state.version}`;
  $(".pied a").href = `https://github.com/${state.repo}`;
  $("#moi").replaceChildren(h("span", { class: "avatar", "aria-hidden": "true" }, [...whoAmI()][0].toUpperCase()), h("span", { class: "qui" }, whoAmI()));

  const alerts = [], a = state.address;
  if (a && a.waiting) alerts.push(h("div", { class: "alerte bleue", role: "status" }, h("div", {},
    h("p", {}, h("strong", {}, _("Cette machine attend l'adresse {0}", a.waiting)), _(", celle de l'ancien serveur. dnsmasq démarrera tout seul dès qu'elle l'aura.")))));
  else if (!s.active) alerts.push(h("div", { class: "alerte", role: "alert" }, h("div", {},
    h("p", {}, _("dnsmasq ne tourne pas : plus de DNS ni d'attribution d'adresses sur le réseau.")),
    h("button", { class: "lien ecrit", onclick: (e) => control(e.currentTarget, "start") }, _("Démarrer")), h("a", { class: "lien", href: "#service" }, _("Page Service")))));
  if (a && a.old) alerts.push(h("div", { class: "alerte jaune", role: "status" }, h("div", {},
    h("p", {}, h("strong", {}, _("L'adresse de ce serveur a changé")), a.new ? _(" : {0} est devenue {1}. ", a.old, a.new) : _(" : il n'a plus {0}, mais {1}. ", a.old, a.own.join(_(" et "))),
      _("La configuration cite encore l'ancienne ({0}).", plural(a.lines, _("ligne"), _("lignes"))), !a.new && _(" À corriger à la main : les plages et les adresses fixes sont peut-être à revoir aussi.")),
    a.new ? h("button", { class: "btn ecrit", onclick: () => adaptAddress(a) }, _("Adapter la configuration")) : h("a", { class: "lien", href: "#reglages" }, _("Réglages")),
    h("button", { class: "lien ecrit", onclick: () => keepAddress(a) }, _("Ignorer")))));
  if (s.stale.length) alerts.push(h("div", { class: "alerte jaune" }, h("div", {},
    h("p", {}, _("{0} a changé depuis le dernier démarrage. Redémarrez dnsmasq pour en tenir compte.", s.stale.join(", "))), h("button", { class: "lien ecrit", onclick: askRestart }, _("Redémarrer")))));
  if (state.package && state.package.security) alerts.push(h("div", { class: "alerte jaune", role: "status" }, h("div", {},
    h("p", {}, h("strong", {}, _("Mise à jour de sécurité de dnsmasq")), _(" : la version {0} est disponible.", state.package.version)),
    h("a", { class: "lien", href: "#service", onclick: () => setTimeout(() => { const box = $(".volets"); if (box) box.scrollIntoView({ behavior: "smooth" }); }, 400) }, _("Voir")))));
  const fresh = state.newcomers;
  if (fresh.length) {
    const who = fresh.slice(0, 3).map((d) => `${d.name || d.mac} (${d.ip})`).join(", ") + (fresh.length > 3 ? _(" et {0} de plus", fresh.length - 3) : "");
    const ok = h("button", { class: "lien ecrit", onclick: () => known(ok, fresh.map((d) => d.mac)) }, fresh.length > 1 ? _("Je les connais") : _("Je le connais"));
    alerts.push(h("div", { class: "alerte bleue", role: "status" }, h("div", {},
      h("p", {}, h("strong", {}, several(fresh.length, _("{0} nouvel appareil sur le réseau"), _("{0} nouveaux appareils sur le réseau"))), _(" : {0}.", who)),
      h("a", { class: "lien", href: "#reseau", onclick: () => { wanted = "nouveaux"; if (current && current.show) current.show(); } }, _("Voir")), ok)));
  }
  if (state.setup === "open" && !(current && current.id === "assistant")) alerts.push(h("div", { class: "alerte bleue", role: "status" }, h("div", {},
    h("p", {}, h("strong", {}, _("La configuration guidée n'est pas terminée."))), h("a", { class: "lien", href: "#assistant" }, _("Reprendre")),
    h("button", { class: "lien", onclick: async () => { try { await api("setup", { done: true }); await refreshState(); toast(_("Elle reste dans le menu « Administration ».")); } catch (e) { showError(e); } } }, _("Ne plus proposer")))));
  renew($("#alertes"), alerts, [a, fresh]);

  const n = p.labels.length;
  document.body.classList.toggle("attente", n > 0);
  renew($("#attentes"), n ? [h("div", { class: "attentes", role: "region", "aria-label": _("Modifications en attente") }, h("div", {},
    h("p", {}, h("strong", {}, plural(n, _("modification en attente"), _("modifications en attente"))), h("br"),
      h("span", { class: "petit" }, p.labels[n - 1])),
    h("button", { class: "btn", onclick: showPending }, _("Voir")),
    h("button", { class: "btn ecrit", onclick: askDiscard }, _("Abandonner")),
    h("button", { class: "btn fort ecrit", onclick: (e) => applyPending(e.target) }, _("Appliquer et redémarrer"))))] : [], p);
}

// ---------------------------------------------------------------- ce qui change tout seul : machines, ports, pannes

/** Dernière réponse de /api/presence. Le bandeau, le plan, le tableau, la fiche, le menu et la page Notifications se dessinent tous d'après elle :
 *  ils changent ensemble, au moment où part l'alerte, et ne peuvent pas se contredire. */
const NOTHING = { now: 0, last: 0, interval: 60, hosts: {}, ports: {}, faults: {}, alerts: null, ranges: [] };
let seen = NOTHING;

/** Relit cet état : toutes les trois secondes, et dès que la page redevient visible. Hors du plan, pour les seules adresses que la page montre. */
async function pulse() {
  if (!state) return;
  if (current && current.id === "reseau") { show(await api("presence")); return; }
  const ips = new Set([...document.querySelectorAll("[data-host]")].map((el) => el.dataset.host));
  for (const f of seen.alerts || []) if (f.ip) ips.add(f.ip);
  show(await api("presence?only=" + [...ips].join(",")), ips);
}

/** Met à jour tout ce qui est à l'écran. `asked` : les adresses demandées, si ce n'est pas tout. */
function show(now, asked) {
  // Deux lectures peuvent se croiser : la plus ancienne n'efface pas la plus récente. Un écart de plus d'une minute, c'est l'horloge du serveur qui a reculé.
  if (!state || now.now < seen.now && seen.now - now.now < 60) return;
  const others = (old) => Object.fromEntries(Object.entries(old).filter(([ip]) => !asked.has(ip)));
  seen = asked ? { ...now, hosts: { ...others(seen.hosts), ...now.hosts }, ports: { ...others(seen.ports), ...now.ports } } : now;
  faultAlert();
  refreshLive();
}

/** Redessine, d'après la dernière lecture, les voyants et les textes vivants de la page, puis ce qu'elle a en propre. */
function refreshLive() {
  document.querySelectorAll("[data-host]").forEach(dress);
  if (current && current.live) current.live();
}

/** Une machine, en mots : en ligne, ou hors ligne. */
function hostText(ip) {
  const p = seen.hosts[ip];
  if (p) return p.state !== "up" ? _("hors ligne depuis {0}", duration(seen.now - p.since)) : p.ms === null ? _("en ligne, ignore le ping") : _("en ligne, répond en {0} ms", p.ms);
  return !watched(seen.ranges, ip) ? _("hors du plan, donc pas vérifiée") : seen.last ? _("jamais vue en ligne") : _("pas encore vérifiée");
}

const portName = (p) => (p.name ? `${p.name} (${p.port})` : _("port {0}", p.port));
const portWord = (p) => ({ open: _("ouvert"), closed: _("fermé"), silent: _("sans réponse") })[p.state] || _("pas encore testé");
/** « ouvert, 1.2 ms », « fermé depuis 4 min ». */
const portText = (p) => (p.down ? _("{0} depuis {1}", portWord(p), duration(seen.now - p.down)) : portWord(p) + (p.state && p.ms !== null ? _(", {0} ms", p.ms) : ""));
/** La même chose, avec ce qu'il faut en comprendre. */
function portWhy(ip, p) {
  if (!p.down) return p.state ? _("{0} depuis {1}", portWord(p), duration(seen.now - p.since)) : portWord(p);
  const here = (seen.hosts[ip] || {}).state === "up";
  return portText(p) + ". " + (p.state === "closed" ? _("La machine est en ligne, mais refuse la connexion : le service est sans doute arrêté.")
    : here ? _("La machine est en ligne, mais ce port ne répond pas : service bloqué, ou pare-feu.") : _("La machine ne répond pas non plus."));
}
const portsText = (list) => list.map((p) => `${portName(p)} ${portWord(p)}`).join(", ");
/** Ce qui ne va pas à cette adresse, parmi ce qui est surveillé. Vide si tout va bien. */
const faultWords = (ip) => (seen.faults[ip] === "machine" ? hostText(ip) : seen.faults[ip] ? portsText((seen.ports[ip] || []).filter((p) => p.down)) : "");

/** Un élément vivant : `data-host` dit de quelle machine il parle, `data-door` de quel port, `data-say` que c'est un texte, et lequel. Sans lui, c'est un voyant. */
function alive(tag, cls, ip, port, say) {
  const el = h(tag, { class: cls, "data-host": ip, "data-door": port || null, "data-say": say || null });
  dress(el);
  return el;
}
const hostPoint = (ip, more = "") => alive("i", "point " + more, ip);
const portPoint = (ip, port, more = "") => alive("i", "point " + more, ip, port);
const SAY = { host: (ip) => hostText(ip), fault: (ip) => faultWords(ip), port: (ip, p) => portText(p), why: (ip, p) => portWhy(ip, p) };

function dress(el) {
  const { host: ip, door: port, say, busy: waiting } = el.dataset, p = port && ((seen.ports[ip] || []).find((x) => x.port === +port) || { port: +port, name: "", state: "", ms: null, down: 0 });
  if (waiting) return;                       // un test est en cours : son résultat suit
  if (say) {
    const text = SAY[say](ip, p);
    if (el.textContent !== text) el.textContent = text;
    if (say === "fault" && el.parentNode) el.parentNode.hidden = !text;
    return;
  }
  const look = port ? { open: "up", closed: "ferme", silent: "ferme" }[p.state] : (seen.hosts[ip] || {}).state;
  el.classList.remove("up", "lost", "down", "ferme", "essai");
  if (look) el.classList.add(look);
  if (el.closest(".case, .bulle")) { el.removeAttribute("title"); return; }       // sur le plan, l'infobulle dit tout
  el.title = port ? portWhy(ip, p) : [hostText(ip), portsText(seen.ports[ip] || [])].filter(Boolean).join(", ");
  el.setAttribute("role", "img");
  el.setAttribute("aria-label", el.title);
}

/** Ce qui est touché, et en un mot ce qui se passe. */
const faultWhat = (f) => (f.kind === "port" ? [_("{0} de {1}", portName({ name: f.service, port: f.port }), f.name), portWord(f)] : f.kind === "machine" ? [f.name, _("hors ligne")]
  : f.kind === "amont" ? [_("DNS d'Internet"), _("sans réponse")] : f.kind === "dnsmasq" ? ["dnsmasq", _("sans réponse")] : [f.name, _("en panne")]);
/** Ce qui n'est pas une panne, mais un avertissement. */
const MEASURES = { disque: _("Disque presque plein"), memoire: _("Mémoire presque pleine"), plage: _("Plage DHCP presque pleine"), dhcp: _("Un autre serveur DHCP répond") };
let faultsSeen = null;       // pannes de la lecture précédente : id → panne
/** Pannes masquées sur ce navigateur. Une panne finie en sort : si elle revient, elle est de nouveau montrée. */
const hiddenFaults = () => { try { return JSON.parse(kept("pannes-masquees")) || []; } catch { return []; } };
const hideFaults = (list) => { keep("pannes-masquees", JSON.stringify([...new Set([...hiddenFaults(), ...list.map((f) => f.id)])])); faultAlert(); refreshLive(); };

/** Le bandeau rouge, sur toutes les pages : les pannes confirmées, celles dont part aussi l'alerte. Un message le double quand on a fait défiler la page, et annonce la fin d'une panne. */
function faultAlert() {
  const box = $("#pannes");
  if (!box || !seen.alerts) return;          // HomeNetwork vient de démarrer : il ne sait pas encore
  // dnsmasq arrêté a déjà son bandeau, avec un bouton pour le démarrer. Sur l'accueil, la tuile d'un service dit déjà qu'il est en panne.
  const faults = seen.alerts.filter((f) => !(f.kind === "dnsmasq" && !state.service.active) && !(f.kind === "service" && pageId() === "accueil"));
  const now = new Map(seen.alerts.map((f) => [f.id, f])), old = hiddenFaults(), quiet = old.filter((id) => now.has(id));
  const shown = faults.filter((f) => !quiet.includes(f.id)), red = shown.filter((f) => !MEASURES[f.kind]), yellow = shown.filter((f) => MEASURES[f.kind]);
  if (quiet.length !== old.length) keep("pannes-masquees", JSON.stringify(quiet));
  if (faultsSeen) {
    for (const f of red) if (!faultsSeen.has(f.id) && scrollY > 120) toast(_("{0} : {1}", ...faultWhat(f)), "panne");
    // Une panne qui disparaît n'est pas forcément finie : on a pu cesser de la surveiller, ou la machine entière a pu s'éteindre.
    for (const f of faultsSeen.values()) {
      const back = f.kind === "port" ? (seen.ports[f.ip] || []).some((p) => p.port === f.port && p.state === "open") : f.kind === "machine" && (seen.hosts[f.ip] || {}).state === "up";
      if (!now.has(f.id) && back) toast(f.kind === "port" ? _("{0} répond de nouveau", faultWhat(f)[0]) : _("{0} est de nouveau en ligne", f.name), "bon");
    }
    if (current && current.id === "accueil" && current.refresh && [...now.keys()].join() !== [...faultsSeen.keys()].join()) current.refresh().catch(() => {});      // les tuiles suivent
  }
  faultsSeen = now;
  const where = { service: homeOn ? "#accueil/panne" : "#proxy", proxy: "#proxy", amont: "#reglages", dnsmasq: "#service" };
  const pill = (f) => {
    const [what, word] = faultWhat(f), text = _("{0}, {1} depuis {2}", what, word, duration(f.for)), more = { class: "lien", title: f.why || null };
    return f.ip ? h("button", { ...more, onclick: () => openSheet(f.ip) }, text) : h("a", { ...more, href: where[f.kind] || "#reseau" }, text);
  };
  const hide = (list) => h("button", { class: "lien", title: _("Jusqu'à la fin de cette panne, sur ce navigateur"), onclick: () => hideFaults(list) }, _("Masquer"));
  renew(box, [red.length && h("div", { class: "alerte panne", role: "alert" }, h("div", {}, icon("triangle-alert"),
    h("p", {}, h("strong", {}, several(red.length, _("{0} panne en cours"), _("{0} pannes en cours")))),
    h("div", { class: "puces" }, red.slice(0, 6).map(pill), red.length > 6 && h("span", {}, _("et {0} de plus", red.length - 6))),
    pageId() !== "reseau" && red.some((f) => f.ip) && h("a", { class: "lien", href: "#reseau" }, _("Voir sur le plan")), hide(red))),
  ...yellow.map((f) => h("div", { class: "alerte jaune", role: "status" }, h("div", {}, h("p", {}, h("strong", {}, MEASURES[f.kind]), f.why && _(" : {0}.", f.why)),
    canEdit() && h("a", { class: "lien", href: "#notifications" }, _("Notifications")), hide([f]))))].filter(Boolean), shown.map((f) => f.id));
  document.title = (red.length ? `(${red.length}) ` : "") + _("HomeNetwork, {0}", state.host);
}

/** Remplace le contenu d'un bandeau, seulement s'il a changé : l'état se relit toutes les dix secondes, et un bouton ne doit pas disparaître sous la souris. */
function renew(box, nodes, facts) {
  const now = nodes.map((x) => x.outerHTML).join("") + JSON.stringify(facts);
  if (box.shown === now) return;
  box.shown = now;
  box.replaceChildren(...nodes);
}

/** L'adresse du serveur a changé : met en attente son remplacement partout, et rappelle ce que HomeNetwork ne peut pas faire. */
function adaptAddress(a) {
  const error = h("p", { class: "erreur", role: "alert", hidden: true });
  const ok = h("button", { class: "btn fort", onclick: () => busy(ok, "…", async () => {
    try { await api("address-moved/adapt", { old: a.old, new: a.new }); d.close(); toast(_("Changement mis en attente.")); await reload(); } catch (e) { error.textContent = e.message; error.hidden = false; }
  }) }, _("Adapter"));
  const d = openDialog(h("div", { class: "contenu" }, h("h2", {}, _("Adapter la configuration à {0} ?", a.new)),
    h("p", {}, several(a.lines, _("{0} ligne passera de {1} à {2}."), _("{0} lignes passeront de {1} à {2}."), a.old, a.new), " ", _("Rien ne change sur le réseau avant « Appliquer et redémarrer ».")),
    a.in_range && h("p", { class: "avertissement" }, _("{0} est dans une plage distribuée par le DHCP : un autre appareil pourrait la recevoir. Réduisez la plage, page Réglages.", a.new)),
    h("p", {}, _("Ensuite, de votre côté :")),
    h("ul", { class: "liste" },
      h("li", {}, _("Les appareils demandent encore leur DNS à {0} : coupez et rallumez leur réseau.", a.old)),
      h("li", {}, _("Changez l'adresse sur les appareils et serveurs réglés à la main sur {0}.", a.old)),
      a.proxied.length > 0 && h("li", {}, _("Nginx Proxy Manager envoie encore vers {0} : {1}.", a.old, a.proxied.join(", "))),
      a.tiles.length > 0 && h("li", {}, _("Page d'accueil, tuiles à corriger : {0}.", a.tiles.join(", "))),
      a.keys && h("li", {}, _("Les machines qui n'acceptent vos clés SSH que depuis {0} refuseront ce serveur : page Connexions, « Voir le script ».", a.old))), error,
    h("div", { class: "boutons" }, h("button", { class: "btn", onclick: () => d.close() }, _("Annuler")), ok)));
}

function keepAddress(a) {
  confirmDialog({ title: _("Garder {0} dans la configuration ?", a.old), danger: false, action: _("Garder"), working: "…",
    text: _("HomeNetwork ne le signalera plus. À choisir si cette adresse appartient maintenant à une autre machine."),
    run: async () => { await api("address-moved/keep", {}); await reload(); } });
}

/** Après une action : met à jour le bandeau, la page et la fiche ouverte. */
async function reload() {
  await Promise.all([refreshState(), pulse()]);
  if (current && current.refresh) await current.refresh();
  if (sheet) await sheet();
}

/** Ces appareils sont connus : on cesse de les signaler. */
const known = (button, macs) => busy(button, "…", async () => {
  try { await api("devices/known", { macs }); await reload(); } catch (e) { showError(e); }
});

async function control(button, action) {
  const words = { start: [_("Démarrage…"), _("dnsmasq a démarré.")], stop: [_("Arrêt…"), _("dnsmasq est arrêté.")], restart: [_("Redémarrage…"), _("dnsmasq a redémarré.")] }[action];
  await busy(button, words[0], async () => {
    try { await api("service/" + action, {}); toast(words[1]); } catch (e) { showError(e); }
    await reload().catch(() => {});
  });
}

function askRestart() {
  const waiting = state.pending.labels.length;
  confirmDialog({ title: _("Redémarrer dnsmasq ?"), danger: false, action: _("Redémarrer"), working: _("Redémarrage…"),
    text: _("Le DNS et le DHCP sont coupés pendant environ une seconde.") +
      (waiting ? _(" Vos modifications en attente ne seront pas prises en compte : pour cela, utilisez « Appliquer et redémarrer ».") : ""),
    run: async () => { await api("service/restart", {}); toast(_("dnsmasq a redémarré.")); await reload(); } });
}

function askDiscard() {
  const n = state.pending.labels.length;
  confirmDialog({ title: _("Abandonner {0} ?", plural(n, _("modification"), _("modifications"))), action: _("Abandonner"), working: "…",
    text: _("Elles n'ont pas été appliquées et seront perdues. La configuration en service ne change pas."),
    run: async () => { await api("pending/discard", {}); toast(_("Modifications abandonnées.")); dirty = false; await reload(); } });
}

async function applyPending(button) {
  await busy(button, _("Redémarrage…"), async () => {
    try {
      await api("pending/apply", {});
      document.querySelectorAll("dialog").forEach((d) => d.close());
      toast(_("Appliqué. dnsmasq a redémarré avec la nouvelle configuration."));
    } catch (e) { showError(e, _("Modifications non appliquées")); }
    await reload().catch(() => {});
  });
}

async function showPending() {
  const p = await api("pending");
  const apply = h("button", { class: "btn fort ecrit", onclick: () => applyPending(apply) }, _("Appliquer et redémarrer"));
  const d = openDialog(h("div", { class: "contenu" }, h("h2", {}, _("Modifications en attente")),
    h("ul", { class: "liste" }, p.labels.map((l) => h("li", {}, l))),
    p.files.map((f) => [h("h3", { class: "petit mono" }, f.file), diffNode(f.diff)]),
    h("div", { class: "boutons" }, h("button", { class: "btn", onclick: () => d.close() }, _("Fermer")), apply)), true);
}

async function route() {
  if (!state) { enter(); return; }
  const id = pageId();
  if (dirty && current && current.id !== id) {
    if (!confirm(_("Des changements n'ont pas été enregistrés sur cette page. La quitter quand même ?"))) { wantArrange = false; location.hash = current.id; return; }
  }
  if (current && current.id === id) { if (current.turn) current.turn(); return; }
  dirty = false;
  quit(current);
  $("#page").style.maxWidth = "";
  markPage(id);
  const root = h("div", {});
  $("#page").replaceChildren(root);
  current = { id };
  const mine = current;
  faultAlert();                              // ce que le bandeau montre dépend un peu de la page
  try { await PAGES[id][1](root, mine); } catch (e) { if (current === mine && !e.silent) root.replaceChildren(h("p", { class: "erreur" }, e.message)); }
  window.scrollTo(0, 0);
}

/** Ce qu'il faut arrêter en quittant une page. Si elle l'est déjà (la réponse du serveur est arrivée après), c'est fait tout de suite. */
function onLeave(page, undo) {
  if (page.left) undo(); else (page.undo = page.undo || []).push(undo);
}
function quit(page) {
  if (!page) return;
  page.left = true;
  for (const undo of page.undo || []) undo();
  page.undo = [];
}

/** Rafraîchit la page à intervalle régulier, et dès qu'elle redevient visible, sauf pendant une saisie dans un dialogue. */
const wakers = new Set();
function every(page, seconds, work) {
  let at = Date.now();
  const run = () => { if (!document.hidden && !$("dialog[open]")) { at = Date.now(); work().catch(() => {}); } };
  const t = setInterval(run, seconds * 1000), waker = () => { if (Date.now() - at >= seconds * 1000) run(); };
  wakers.add(waker);
  onLeave(page, () => { clearInterval(t); wakers.delete(waker); });
}

// ---------------------------------------------------------------- configuration guidée

const UPSTREAM = [["cloudflare", "Cloudflare", _("Rapide, s'engage à ne pas garder d'historique nominatif."), ["1.1.1.1", "1.0.0.1"]], ["quad9", "Quad9", _("Bloque en plus les sites malveillants connus."), ["9.9.9.9", "149.112.112.112"]],
  ["box", _("Votre box"), _("Les serveurs de votre fournisseur d'accès.")], ["autre", _("Un autre"), ""]];
/** Étapes, dans l'ordre : identifiant, titre, et si elle n'existe qu'en mode avancé. */
const STEPS = [["ecoute", _("Écoute"), true], ["noms", _("Noms et Internet")], ["dhcp", _("Adresses (DHCP)")], ["surveillance", _("Plan du réseau"), true], ["proxy", _("Reverse proxy")], ["accueil", _("Page d'accueil")],
  ["alertes", _("Notifications"), true], ["compte", _("Votre compte")], ["fin", _("Mise en service")]];

/** L'assistant. Chaque étape enregistre ce qu'elle montre, puis passe à la suivante ; tout se saute, une étape ou l'ensemble. L'étape ouverte est dans l'adresse : #assistant/dhcp. */
async function pageGuide(root, page) {
  let f, turn = 0;
  const go = (id) => { location.hash = "#assistant" + (id ? "/" + id : ""); };
  const steps = () => STEPS.filter(([, , more]) => !more || f.progress.mode === "avance");
  const expert = () => f.progress.mode === "avance";
  const read = async () => { f = await api("setup"); };
  const away = async (said) => { await api("setup", { done: true }); await refreshState(); location.hash = homeOn ? "#accueil" : "#reseau"; toast(said); };
  const quitAll = () => confirmDialog({ title: _("Quitter la configuration guidée ?"), danger: false, action: _("Quitter"), working: "…",
    text: _("Ce qui est déjà fait est gardé, et elle ne sera plus proposée. Vous la retrouverez dans le menu « Administration »."), run: () => away(_("Configuration guidée fermée.")) });

  const text = (value, more) => h("input", { value: value || "", autocomplete: "off", autocapitalize: "none", spellcheck: "false", ...more });
  /** Des choix dont un seul est retenu. `list` : valeur, titre, explication. `change` : appelé à chaque choix. */
  const pick = (name, list, value, change = () => {}) => {
    const boxes = list.map(([v]) => h("input", { type: "radio", name, value: v, checked: v === value, onchange: () => change(v) }));
    return { get value() { return (boxes.find((b) => b.checked) || {}).value || ""; }, node: h("div", { class: "reponses", role: "radiogroup" }, list.map(([, title, hint], i) => h("label", { class: "coche" }, boxes[i], h("span", {}, title, hint && h("small", { class: "faible" }, hint))))) };
  };
  const tick = (checked, title, hint) => { const box = h("input", { type: "checkbox", checked }); return { get checked() { return box.checked; }, box, node: h("label", { class: "coche" }, box, h("span", {}, title, hint && h("small", { class: "faible" }, hint))) }; };
  const note = (...words) => h("p", { class: "avertissement bleu" }, words);

  // Chaque étape rend son titre, une phrase, son contenu, et ce que fait « Continuer ».
  const draw = {
    ecoute() {
      const now = f.interfaces, all = tick(!now.length, _("Toutes les interfaces"), _("Le choix habituel sur une machine qui n'a qu'une carte réseau."));
      const cards = f.cards.map((c) => [c.name, tick(now.includes(c.name), c.name, c.addresses.filter((a) => !a.includes(":")).map((a) => a.split("/")[0]).join(", ") || _("sans adresse"))]);
      all.box.addEventListener("change", () => { if (all.checked) cards.forEach(([, c]) => { c.box.checked = false; }); });
      cards.forEach(([, c]) => c.box.addEventListener("change", () => { all.box.checked = !cards.some(([, x]) => x.checked); }));
      return { title: _("Où dnsmasq doit-il répondre ?"), lead: _("Limitez-le à une carte réseau si cette machine en a plusieurs, par exemple une vers Internet."),
        body: [h("div", { class: "reponses" }, all.node, cards.map(([, c]) => c.node)), f.addresses.length > 0 && note(_("Des adresses d'écoute précises sont aussi réglées ({0}) : page Réglages.", f.addresses.join(", ")))],
        save: () => api("setup/ecoute", { interfaces: cards.filter(([, c]) => c.checked).map(([n]) => n) }) };
    },
    noms() {
      const domain = text(f.domain || _("maison.lan")), box = f.card.gateway, offers = UPSTREAM.filter(([id]) => id !== "box" || box);
      const known = (id) => (id === "box" ? [box] : UPSTREAM.find((u) => u[0] === id)[3] || []);
      const now = !f.servers.length ? "cloudflare" : (offers.find(([id]) => id !== "autre" && known(id).join() === f.servers.join()) || ["autre"])[0];
      const own = text(now === "autre" ? f.servers.join(", ") : "", { placeholder: "1.1.1.1, 9.9.9.9", "aria-label": _("Adresses des serveurs DNS, séparées par une virgule") }), row = h("div", { class: "sous-choix", hidden: now !== "autre" }, own);
      const who = pick("dns", offers.map(([id, name, hint]) => [id, name, [hint, known(id).join(_(" et "))].filter(Boolean).join(" ")]), now, (v) => { row.hidden = v !== "autre"; if (v === "autre") own.focus(); });
      const rebind = tick(f.rebind, _("Refuser les réponses d'Internet qui mènent à une adresse locale"), _("Protège d'une attaque par le navigateur (« DNS rebinding »). Gêne un domaine public qui pointe exprès vers votre réseau."));
      const cache = text(f.cache, { inputmode: "numeric", placeholder: "150" }), own2 = f.hosts.used && f.hosts.names.length > 0;
      const adopt = tick(false, _("Reprendre les noms de {0} dans dnsmasq", f.hosts.path), own2 && _("{0}{1}. Le fichier ne sera plus lu, ni modifié.", f.hosts.names.map((x) => x.names[0]).slice(0, 4).join(", "), f.hosts.names.length > 4 ? "…" : ""));
      return { title: _("Comment s'appelle votre réseau ?"), lead: _("Vos machines auront un nom, comme imprimante.maison.lan. Pour le reste d'Internet, dnsmasq demande à un autre serveur DNS."),
        body: [field(_("Domaine local"), domain, _("Votre propre domaine si vous en avez un, sinon « maison.lan » convient. Pas de « .local ».")), h("fieldset", { class: "cases seule" }, h("legend", {}, _("Qui interroger pour Internet")), who.node, row),
          expert() && h("fieldset", { class: "cases seule" }, h("legend", {}, _("Options avancées")), rebind.node, own2 && adopt.node, field(_("Nombre de noms gardés en cache"), cache, _("Vide : 150.")))],
        save: async () => {
          const servers = who.value === "autre" ? own.value.split(/[\s,;]+/).filter(Boolean) : known(who.value);
          await api("setup/noms", { domain: domain.value, servers, ...(expert() ? { rebind: rebind.checked, cache: cache.value } : {}) });
          if (expert() && own2 && adopt.checked) await api("settings/hosts", { used: false });
        } };
    },
    dhcp() {
      if (!f.own) return { title: _("Distribuer les adresses"), lead: _("Cette machine n'a pas d'adresse IPv4 : réglez d'abord son réseau, puis revenez à cette étape."), body: [], save: async () => {} , skip: true };
      // Déjà en service sans DHCP : on ne propose pas de l'activer d'office.
      const d = f.dhcp, begun = "dhcp" in f.progress.steps, blank = Boolean(state.setup), start = text(d.start || f.proposed.start, { inputmode: "decimal" }), end = text(d.end || f.proposed.end, { inputmode: "decimal" }), router = text(d.router || f.card.gateway, { inputmode: "decimal" });
      const lease = h("select", {}, [...new Set(["1h", "12h", "24h", "7d", d.lease || "12h"])].map((v) => h("option", { value: v, selected: v === (d.lease || "12h") }, { "1h": "1 heure", "12h": "12 heures", "24h": "1 jour", "7d": "7 jours" }[v] || v)));
      const second = text(d.second, { inputmode: "decimal", placeholder: _("aucun") }), order = tick(d.sequential, _("Donner les adresses dans l'ordre"), _("Sinon, chaque appareil a une adresse tirée de sa carte réseau, qui change moins."));
      const details = h("div", { class: "champs", hidden: !d.on && !(!begun && blank) }, h("div", { class: "deux" }, field(_("Première adresse"), start), field(_("Dernière adresse"), end)), field(_("Passerelle"), router, _("L'adresse de votre box ou de votre routeur.")),
        expert() && [h("div", { class: "deux" }, field(_("Durée d'un bail"), lease), field(_("Second serveur DNS"), second)), h("p", { class: "faible petit" }, _("Un appareil peut choisir le second à tout moment : s'il est sur Internet, vos noms locaux ne marcheront pas toujours.")), order.node],
        d.others > 0 && note(several(d.others, _("{0} autre plage est gardée telle quelle : page Réglages."), _("{0} autres plages sont gardées telles quelles : page Réglages."))));
      const on = pick("dhcp", [["oui", _("Oui, ce serveur distribue les adresses"), _("Vous voyez chaque appareil par son nom, et vous choisissez les adresses fixes. Il faudra couper le DHCP de la box, à la dernière étape.")],
        ["non", _("Non, la box continue"), _("HomeNetwork ne fait que le DNS. Indiquez alors l'adresse de ce serveur comme DNS dans la box.")]], d.on || !begun && blank ? "oui" : "non", (v) => { details.hidden = v !== "oui"; });
      return { title: _("Qui distribue les adresses ?"), lead: _("Ce serveur a l'adresse {0}, sur le réseau {1}. Elle doit être fixe.", f.own, f.network), body: [on.node, details],
        save: () => api("setup/dhcp", { on: on.value === "oui", start: start.value, end: end.value, router: router.value, ...(expert() ? { lease: lease.value, second: second.value, sequential: order.checked } : { lease: d.lease, second: d.second }) }) };
    },
    surveillance() {
      const blank = state.setup && !("surveillance" in f.progress.steps), fine = h("button", { class: "lien", type: "button", onclick: () => scopeForm().catch(showError) }, _("Choisir les adresses en détail"));
      const scope = pick("scope", [f.whole && ["reseau", _("Tout le réseau"), _("{0} : aussi les appareils à adresse fixe, comme la box ou un NAS.", f.network)], ["plage", _("Seulement la plage du DHCP"), _("Celle de l'étape d'avant.")], ["garder", _("Ne rien changer"), _("Ce qui est réglé aujourd'hui.")]].filter(Boolean), blank && f.whole ? "reseau" : "garder");
      return { title: _("Quelles adresses afficher sur le plan ?"), lead: _("HomeNetwork vérifie chaque minute qui est en ligne, et signale les appareils inconnus."), body: [scope.node, h("p", {}, fine)],
        save: async () => {
          if (scope.value === "garder") return;
          const now = await api("presence/scope"), list = scope.value === "reseau" ? [f.network] : now.pools.map((p) => `${p.first}-${p.last}`);
          if (!list.length) throw new Error(_("Aucune plage DHCP n'est réglée. Choisissez tout le réseau, ou passez cette étape."));
          await api("presence/scope", { scope: list });
        } };
    },
    proxy() {
      const p = f.proxies[0], done = p && p.connected;
      const ip = text(p && p.ip, { inputmode: "decimal", placeholder: "192.168.1.10" }), url = text(p && p.url), email = text("", { inputmode: "email" }), password = text("", { class: "secret" }), code = text("", { inputmode: "numeric" }), name = text(p ? p.target : "reverse");
      const codeRow = field(_("Code de double authentification"), code), sync = () => { url.placeholder = `http://${ip.value.trim() || "192.168.1.10"}:81`; };
      codeRow.hidden = true;
      ip.addEventListener("input", sync);
      sync();
      const details = h("div", { class: "champs", hidden: !done && !(p && p.ip) }, field(_("Adresse IP de Nginx Proxy Manager"), ip), expert() && field(_("Nom DNS du reverse proxy"), name, _("Vos services pointeront vers ce nom.")),
        done ? note(_("Déjà relié à {0}.", p.url)) : [h("div", { class: "deux" }, field(_("E-mail du compte NPM"), email), field(_("Mot de passe"), password)), codeRow, expert() && field(_("Adresse d'administration"), url),
          h("p", { class: "faible petit" }, _("Le mot de passe ne sert qu'une fois et n'est jamais enregistré. Sans e-mail ni mot de passe, HomeNetwork ne gère que le DNS."))]);
      const use = pick("npm", [["non", _("Non, ou je ne sais pas"), _("Vous pourrez l'ajouter plus tard, page Proxy.")], ["oui", _("Oui, j'utilise Nginx Proxy Manager"), _("Vos services s'affichent dans HomeNetwork, qui peut en publier de nouveaux.")]], done || p && p.ip ? "oui" : "non", (v) => { details.hidden = v !== "oui"; });
      return { title: _("Avez-vous un reverse proxy ?"), lead: _("Il donne une adresse simple à vos services, comme photos.maison.lan, sans numéro de port."), body: [use.node, details],
        save: async () => {
          if (use.value !== "oui") return;
          if (!ip.value.trim()) throw new Error(_("Indiquez l'adresse IP de Nginx Proxy Manager."));
          try {
            await api("proxies", { id: p ? p.id : undefined, label: p ? p.label : "NPM", target: name.value, ip: ip.value, url: done ? p.url : url.value.trim() || (password.value ? url.placeholder : ""), email: email.value, password: password.value, code: code.value });
          } catch (e) { if (e.code) { codeRow.hidden = false; code.value = ""; code.focus(); } throw e; }
        } };
    },
    accueil() {
      const on = pick("accueil", [["oui", _("Oui, l'afficher"), _("Toute personne qui peut ouvrir HomeNetwork la voit sans compte. Les autres pages en demandent toujours un.")], ["non", _("Non"), _("HomeNetwork s'ouvre sur le plan du réseau.")]], f.home ? "oui" : "non");
      return { title: _("Voulez-vous une page d'accueil ?"), lead: _("Une tuile par service, avec son état : pratique pour toute la maison."), body: [on.node], save: async () => { await api("dashboard/enabled", { on: on.value === "oui" }); await refreshState(); } };
    },
    alertes() {
      const x = alertFields(f.alerts);
      return { title: _("Voulez-vous être prévenu ?"), lead: _("Une panne, un appareil inconnu, une mise à jour : HomeNetwork vous l'envoie par ntfy, par e-mail ou à un webhook. Sans case cochée, vous ne recevrez rien."), body: x.nodes, save: x.save };
    },
    compte() {
      const on = h("button", { class: "btn", type: "button", icon: "shield-check", onclick: async () => {
        try { await myCodes(); $("dialog[open]").addEventListener("close", async () => { const was = f.otp; await read().catch(() => {}); if (f.otp !== was && !page.left) show(); }); } catch (e) { showError(e); }
      } }, _("Activer la double authentification"));
      return { title: _("Protégez votre compte"), lead: _("HomeNetwork commande tout le réseau : un mot de passe volé ne doit pas suffire."),
        body: f.otp ? [note(_("La double authentification est active sur votre compte."))] : [h("p", {}, _("Un code à six chiffres, donné par une application de votre téléphone (Aegis, Google Authenticator, Bitwarden…), sera demandé à chaque connexion.")), h("div", {}, on),
          h("p", { class: "faible petit" }, _("Facultatif, mais conseillé. Vous pouvez aussi l'activer plus tard, dans le menu à votre nom."))], save: async () => {} };
    },
    fin() { return finish(); },
  };

  /** Dernière étape : ce qui attend, un autre serveur DHCP répond-il encore, puis la mise en service. */
  function finish() {
    const labels = state.pending.labels, serves = f.dhcp.on && labels.length > 0, check = h("div", { role: "status" });
    let clear = !serves;
    const again = h("button", { class: "btn", type: "button", onclick: () => probe() }, _("Vérifier de nouveau"));
    const probe = () => busy(again, _("Vérification…"), async () => {
      check.replaceChildren(h("p", { class: "faible" }, _("Recherche d'un autre serveur DHCP, trois secondes…")));
      try {
        const { found } = await api("setup/rivals", {});
        clear = !found.length;
        check.replaceChildren(found.length ? h("p", { class: "avertissement" }, h("strong", {}, _("{0} distribue encore des adresses.", found.map((x) => x.server).join(_(" et ")))), _(" Désactivez son serveur DHCP, dans l'interface de la box le plus souvent, puis vérifiez de nouveau. Deux serveurs sur un même réseau se gênent."))
          : h("p", { class: "avertissement bon" }, _("Aucun autre serveur DHCP ne répond : vous pouvez mettre en service.")));
      } catch (e) { clear = false; if (!e.silent) check.replaceChildren(h("p", { class: "avertissement" }, _("{0} Vérifiez vous-même que le DHCP de la box est coupé.", e.message))); }
    });
    if (serves) probe();
    const apply = async () => {
      await api("pending/apply", {});
      await refreshState();
      const r = await api("dns/query", { name: "example.com" }).catch((e) => ({ error: e.message }));
      done(r.answers && r.answers.length ? "" : r.error || _("dnsmasq tourne, mais n'a pas trouvé example.com : vérifiez l'accès à Internet et le serveur DNS choisi."));
    };
    return { title: labels.length ? _("Tout est prêt") : _("Rien à mettre en service"), lead: labels.length ? _("Rien n'a encore changé sur votre réseau. Voici ce qui sera mis en service :") : _("Aucun réglage de dnsmasq n'attend. Le reste est déjà enregistré."),
      body: [labels.length > 0 && [h("ul", { class: "liste" }, labels.map((l) => h("li", {}, l))), h("div", {}, h("button", { class: "lien", type: "button", onclick: () => showPending().catch(showError) }, _("Voir le détail des fichiers")))],
        serves && [check, h("div", {}, again)], labels.length > 0 && h("p", { class: "faible petit" }, _("Le DNS et le DHCP sont coupés une seconde. Si dnsmasq refuse de démarrer, l'ancienne configuration est remise."))],
      action: labels.length ? _("Mettre en service") : _("Terminer"), last: true,
      save: () => (!labels.length ? away(_("Configuration terminée.")) : clear ? apply() : new Promise((ok, no) => {
        // La question remplace l'erreur : on peut continuer, mais en le sachant.
        confirmDialog({ title: _("Mettre en service quand même ?"), action: _("Mettre en service"), working: _("Redémarrage…"), text: _("Un autre serveur DHCP répond peut-être encore : certains appareils recevraient de lui une adresse et un autre DNS."), run: async () => { await apply(); ok(); } });
        $("dialog:last-of-type").addEventListener("close", () => no(Object.assign(new Error(""), { silent: true })));
      })) };
  }

  function done(problem) {
    api("setup", { step: "fin", how: "fait", done: true }).then(refreshState).catch(() => {});
    const link = (href, label, hint) => h("li", {}, h("a", { class: "lien", href }, label), h("span", { class: "faible" }, hint));
    root.replaceChildren(h("div", { class: "guide seul" }, h("section", { class: "carte" }, h("h1", {}, problem ? _("En service, avec un point à voir") : _("C'est en service")), problem ? h("p", { class: "avertissement" }, problem) : h("p", { class: "avertissement bon" }, _("dnsmasq a redémarré et répond aux demandes.")),
      f.dhcp.on ? h("p", {}, _("Coupez puis rallumez le Wi-Fi d'un téléphone : il doit apparaître sur le plan du réseau.")) : h("p", {}, f.own ? _("Dans votre box, indiquez {0} comme serveur DNS.", f.own) : _("Dans votre box, indiquez l'adresse de ce serveur comme serveur DNS.")),
      h("ul", { class: "suites" }, link("#reseau", _("Plan du réseau"), _("Voir les appareils et leur donner une adresse fixe.")), link("#dns", _("Noms"), _("Donner un nom à vos machines.")), link("#service", _("Sauvegarde"), _("Exporter la configuration, à garder ailleurs que sur ce serveur."))))));
  }

  /** Tout premier écran : la langue, dans la langue du moment (l'anglais sur une installation neuve). La page se recharge ensuite. */
  function language() {
    const choose = async (id) => {
      try { await api("me/look", { lang: id, everyone: true }); await api("setup", { lang: true }); } catch (e) { return showError(e); }
      if (id !== LANG && keep("lang", id)) { history.replaceState(null, "", "#assistant"); location.reload(); } else { await read(); if (subPage()) go(""); else show(); }
    };
    root.replaceChildren(h("div", { class: "guide seul" }, h("div", { class: "accueil-guide" }, h("h1", {}, _("Bienvenue dans HomeNetwork")),
      h("p", {}, _("Choisissez votre langue. Vous pourrez en changer dans le menu à votre nom."))),
      h("div", { class: "langues" }, Object.entries(LANGS).map(([id, name]) => h("button", { type: "button", class: "carte", lang: id, "aria-current": id === LANG && "true", onclick: () => choose(id) }, h("strong", {}, name))))));
  }

  function welcome() {
    const card = (mode, name, lead, list) => h("button", { type: "button", class: "carte mode", onclick: async () => {
      try { await api("setup", { mode }); await read(); const next = steps().find(([id]) => !(id in f.progress.steps)); go((next || steps()[0])[0]); } catch (e) { showError(e); }
    } }, h("strong", {}, name), h("span", {}, lead), h("span", { class: "faible petit" }, list));
    const count = (more) => plural(STEPS.filter(([, , m]) => more || !m).length, _("étape"), _("étapes")), begun = Object.keys(f.progress.steps).length > 0;
    root.replaceChildren(h("div", { class: "guide seul" }, h("div", { class: "accueil-guide" }, h("h1", {}, _("Bienvenue dans HomeNetwork")),
      h("p", {}, begun ? _("La configuration est commencée : elle reprend où vous en étiez.") : _("Réglons l'essentiel ensemble. Rien ne change sur votre réseau avant la dernière étape, et chaque étape peut être passée."))),
      h("div", { class: "modes" }, card("simple", _("Simple"), _("Pour la maison : les bons réglages sont proposés."), _("{0}. Noms, adresses, reverse proxy, accueil, compte.", count(false))), card("avance", _("Avancé"), _("Pour choisir chaque détail."), _("{0}. En plus : interfaces, durée des baux, cache, surveillance, alertes.", count(true)))),
      h("fieldset", { class: "cases seule" }, h("legend", {}, _("Couleurs")), themePicker((color) => api("me/look", { color, everyone: true }).catch(showError)).row),
      h("div", { class: "outils serre" }, h("button", { class: "lien", type: "button", onclick: () => go("langue") }, _("Changer de langue")), h("button", { class: "lien", type: "button", onclick: () => configBox().importForm() }, _("J'ai déjà un export : l'importer")), h("button", { class: "lien", type: "button", onclick: quitAll }, _("Tout passer")))));
  }

  function show() {
    const id = subPage(), list = steps(), at = list.findIndex(([x]) => x === id), mine = ++turn;
    document.body.classList.toggle("guidee", !page.left);
    if (at < 0) return !f.progress.lang || id === "langue" ? language() : welcome();
    const s = draw[id](), error = h("p", { class: "erreur", role: "alert", hidden: true }), next = list[at + 1], marks = f.progress.steps;
    const leaveStep = async (how) => { await api("setup", { step: id, how }); await read(); if (mine === turn && !page.left && next) go(next[0]); };
    const ok = h("button", { class: "btn fort", type: "submit" }, s.action || _("Continuer"));
    root.replaceChildren(h("div", { class: "guide" },
      h("ol", { class: "avancee", "aria-label": _("Étapes") }, list.map(([x, label], i) => h("li", { class: x === id ? "ici" : marks[x] || "" }, h("a", { href: `#assistant/${x}`, "aria-current": x === id && "step" }, h("i", { "aria-hidden": "true" }, marks[x] === "fait" ? "✓" : i + 1), h("span", {}, label, marks[x] === "passe" && h("small", {}, _("passée"))))))),
      h("form", { class: "carte", novalidate: true, onsubmit: (e) => {
        e.preventDefault();
        busy(ok, _("Un instant…"), async () => {
          error.hidden = true;
          try { await s.save(); if (!s.last) { await refreshState(); await leaveStep(s.skip ? "passe" : "fait"); } } catch (err) { if (!err.silent) { error.textContent = err.message; error.hidden = false; } }
        });
      } }, h("p", { class: "faible petit" }, expert() ? _("Étape {0} sur {1}, mode avancé", at + 1, list.length) : _("Étape {0} sur {1}, mode simple", at + 1, list.length)), h("h1", {}, s.title), h("p", { class: "chapo" }, s.lead), s.body, error,
        h("div", { class: "boutons" }, h("button", { class: "btn gauche", type: "button", onclick: () => go(at ? list[at - 1][0] : "") }, _("Retour")),
          !s.last && h("button", { class: "btn", type: "button", onclick: () => leaveStep("passe").catch(showError) }, _("Passer cette étape")), ok)),
      h("div", { class: "outils serre" }, h("button", { class: "lien", type: "button", onclick: async () => { try { await api("setup", { mode: expert() ? "simple" : "avance" }); await read(); if (steps().some(([x]) => x === id)) show(); else go(steps()[0][0]); } catch (e) { showError(e); } } }, expert() ? _("Revenir au mode simple") : _("Passer au mode avancé")),
        h("button", { class: "lien", type: "button", onclick: quitAll }, s.last ? _("Terminer sans mettre en service") : _("Passer tout le reste")))));
    window.scrollTo(0, 0);
  }

  onLeave(page, () => document.body.classList.remove("guidee"));
  await read();
  page.turn = () => read().then(() => { if (!page.left) show(); }).catch(showError);
  show();
}

// ---------------------------------------------------------------- page Accueil

/** Teintes proposées pour le fond d'une tuile ou d'un groupe, définies dans app.css : elles suivent le thème clair ou sombre. */
const COLORS = [["", _("Aucune")], ["rouge", _("Rouge")], ["orange", _("Orange")], ["ambre", _("Ambre")], ["vert", _("Vert")], ["turquoise", _("Turquoise")], ["bleu", _("Bleu")], ["indigo", _("Indigo")], ["violet", _("Violet")], ["rose", _("Rose")], ["gris", _("Gris")]];

/** Met la couleur de fond. Une couleur libre est rendue telle quelle : le texte passe en blanc ou en noir, le plus lisible des deux. */
function paint(el, color) {
  if (!color) return el;
  el.classList.add("teinte");
  if (!color.startsWith("#")) { el.dataset.teinte = color; return el; }
  const [r, g, b] = [1, 3, 5].map((i) => { const v = parseInt(color.slice(i, i + 2), 16) / 255; return v <= .04045 ? v / 12.92 : ((v + .055) / 1.055) ** 2.4; });
  const light = .2126 * r + .7152 * g + .0722 * b, white = 1.05 / (light + .05), black = (light + .05) / .05;
  el.classList.add("libre", white >= black ? "sombre" : "claire");
  el.classList.toggle("franche", Math.max(white, black) >= 7);         // assez de contraste pour adoucir la deuxième ligne
  el.style.setProperty("--dessous", color);
  return el;
}

/** Choix d'une couleur : des pastilles, et une couleur libre. */
let colorRows = 0;
function colorChoice(now = "") {
  const name = `couleur-${++colorRows}`, own = now.startsWith("#");
  const free = h("input", { type: "color", value: own ? now : "#2f6f9f", "aria-label": _("Autre couleur"), title: _("Autre couleur") });
  const dot = (value, label, checked, node) => h("label", { class: "pastille-couleur", title: label }, h("input", { type: "radio", name, value, checked, "aria-label": label }), node);
  const row = h("fieldset", { class: "couleurs" }, h("legend", {}, _("Couleur de fond")),
    COLORS.map(([value, label]) => dot(value, label, value === now, value ? paint(h("span", {}), value) : h("span", { class: "sans" }))), dot("#", _("Autre couleur"), own, h("span", { class: "autre" }, free)));
  const pick = () => { row.querySelector("input[value='#']").checked = true; };
  free.addEventListener("click", pick);
  free.addEventListener("input", pick);
  return { row, value: () => { const x = row.querySelector("input[type=radio]:checked").value; return x === "#" ? free.value : x; } };
}

/** Formats de date proposés. « iso » s'écrit comme en Suède. */
const DATES = { complete: { weekday: "long", day: "numeric", month: "long", year: "numeric" }, day: { weekday: "long", day: "numeric", month: "long" }, long: { day: "numeric", month: "long", year: "numeric" },
  short: { day: "numeric", month: "short", year: "numeric" }, digits: { day: "2-digit", month: "2-digit", year: "numeric" }, iso: { day: "2-digit", month: "2-digit", year: "numeric" } };
const ZONES = [["Europe/Paris", _("Paris")], ["Europe/London", _("Londres")], ["America/New_York", _("New York")], ["America/Toronto", _("Montréal, Toronto")], ["America/Los_Angeles", _("Los Angeles")], ["America/Martinique", _("Martinique")],
  ["America/Guadeloupe", _("Guadeloupe")], ["Indian/Reunion", _("La Réunion")], ["Asia/Dubai", _("Dubaï")], ["Asia/Shanghai", _("Pékin, Shanghai")], ["Asia/Tokyo", _("Tokyo")], ["Pacific/Noumea", _("Nouméa")], ["Pacific/Tahiti", _("Tahiti")], ["UTC", "UTC"]];

/** Met une date en forme. Un fuseau que ce navigateur ne connaît pas est ignoré. */
function inZone(when, language, options, zone) {
  try { return new Intl.DateTimeFormat(language, { ...options, timeZone: zone || undefined }).format(when); } catch { return new Intl.DateTimeFormat(language, options).format(when); }
}
const dateText = (when, format, zone) => inZone(when, format === "iso" ? "sv-SE" : LOCALE, DATES[format], zone).replace(/(^|\s)1 (?=\p{L})/u, LANG === "fr" ? "$11er " : "$&");

/** Numéro de la semaine, comme sur les calendriers français : la première est celle du premier jeudi de l'année. */
function weekNumber(when, zone) {
  const d = new Date(dateText(when, "iso", zone) + "T00:00:00Z");
  d.setUTCDate(d.getUTCDate() + 4 - (d.getUTCDay() || 7));
  return Math.ceil(((d - Date.UTC(d.getUTCFullYear(), 0, 1)) / 86400000 + 1) / 7);
}

/** L'heure et la date d'une tuile. `tick` les met à jour ; la taille des lettres suit celle de la tuile (`--lettres`, dans app.css). */
function clockFace(t) {
  const c = t.clock, time = c.show !== "date" && h("strong", { class: "heure" }), day = c.show !== "time" && h("span", { class: "jour" }), label = t.renamed && h("span", { class: "lieu" }, t.title);
  const el = h("span", { class: `horloge${time ? "" : " sans-heure"}`, role: "img" }, time, day, label);
  const put = (node, text) => { if (node.textContent !== text) { node.textContent = text; node.style.setProperty("--lettres", text.length); } };
  el.tick = () => {
    const now = new Date();
    if (time) put(time, inZone(now, LOCALE, { hour: "2-digit", minute: "2-digit", ...(c.seconds && { second: "2-digit" }), ...(c.hours === "12" ? { hour12: true } : { hourCycle: "h23" }) }, c.zone));
    if (day) put(day, dateText(now, c.date, c.zone) + (c.week ? _(", semaine {0}", weekNumber(now, c.zone)) : ""));
    el.setAttribute("aria-label", [label && t.title, time && time.textContent, day && day.textContent].filter(Boolean).join(", "));
  };
  el.tick();
  return el;
}

async function pageHome(root, page) {
  let data, editing = wantArrange && canEdit(), drag = null;
  wantArrange = false;
  // Les outils de la page affichée sont à côté de son onglet ; ceux des tuiles, dans une barre en bas. Rien de tout cela hors de « Personnaliser l'accueil ».
  const grid = h("div", { class: "grille" }), tools = h("div", { class: "outils ecrit" }), bar = h("div", { class: "rangement ecrit", role: "region", "aria-label": _("Personnaliser l'accueil") }), tabs = h("nav", { class: "choix onglets", "aria-label": _("Pages de l'accueil") });
  const pager = h("div", { class: "choix feuilles", role: "group", "aria-label": _("Suite des tuiles") });
  let leaf = 0, shownPage = null, tried = null;      // feuille affichée quand les lignes sont limitées ; disposition à l'essai
  const GAP = 14.4, LOW = 82;                        // écart entre les tuiles ; hauteur d'une ligne automatique, en pixels
  const TIGHT = 10, HEAD = 30;                       // dans un groupe : écart et marge ; hauteur du titre, plus haut pour un doigt pendant qu'on range
  const GRIP = matchMedia("(pointer: coarse)").matches ? 44 : HEAD;
  const small = () => innerWidth <= 760;
  const rowHeight = () => (tried || data.grid).height || LOW;
  const probe = h("div", { class: "grille sonde", "aria-hidden": "true" }), pen = document.createElement("canvas").getContext("2d");      // pour mesurer un texte
  /** Largeur de chaque colonne. Mesurée sur une grille vide : une tuile trop large en ajouterait à la vraie. */
  const tracks = () => getComputedStyle(probe).gridTemplateColumns.split(" ").map(parseFloat);
  /** « Ajouter » : un menu, car il y a quatre sortes de tuiles. */
  const adder = dropButton({ class: "btn deroule" }, () => [_("Ajouter")], () => [[{ label: _("Un service de votre réseau"), icon: "server", run: () => tileForm(null, true) }, { label: _("Un lien vers un site"), icon: "link", run: () => tileForm(null, false) },
    { label: _("L'heure et la date"), icon: "clock", run: () => clockForm() }], [{ label: _("Un groupe de tuiles"), icon: "group", run: () => groupForm() }]]);
  adder.append(icon("plus"), _("Ajouter"));
  root.append(h("h1", { class: "hors-vue" }, _("Accueil")), h("div", { class: "haut" }, tabs, tools), probe, grid, pager, bar);
  page.arrange = () => { editing = !editing; if (data) draw(); };
  page.arranging = () => editing;
  // Rien de neuf : on ne redessine pas, pour ne déranger ni une tuile survolée ni le clavier. Une réponse plus vieille que le dernier geste est relue une fois celui-ci enregistré.
  let known = "", gestures = 0, late = false;
  page.refresh = async () => {
    const before = gestures, fresh = await api("dashboard"), text = JSON.stringify(fresh);
    if (drag || before !== gestures) { late = true; return; }
    if (text === known) return;
    known = text; data = fresh; draw();
  };
  const touched = () => { gestures++; known = ""; };      // si l'enregistrement échoue, le prochain rafraîchissement remet ce que le serveur connaît
  const catchUp = async () => { if (late && !drag) { late = false; await page.refresh(); } };
  page.turn = () => { if (data) draw(); };      // pas encore de réponse : le premier affichage suivra
  const sheetNow = () => data.pages.find((p) => p.id === subPage()) || data.pages[0];
  const link = (p) => "#accueil/" + encodeURIComponent(p.id);
  await page.refresh();
  every(page, 3, async () => { if (!editing && (data.working || data.reading)) await page.refresh(); });
  every(page, 15, async () => { if (!editing) await page.refresh(); });
  // Seule la largeur compte : sur un téléphone, la barre d'adresse change la hauteur à chaque défilement.
  let wide = innerWidth;
  const resized = () => { if (innerWidth === wide || drag) return; wide = innerWidth; if (data.grid.rows || Object.keys(sheetNow().sizes).length || Object.keys(sheetNow().groups).length) draw(); };
  window.addEventListener("resize", resized);
  // Les horloges changent toutes au même instant, au début de chaque seconde.
  let beat = 0;
  const tock = () => { grid.querySelectorAll(".horloge").forEach((x) => x.tick()); beat = setTimeout(tock, 1005 - Date.now() % 1000); };
  tock();
  onLeave(page, () => { clearTimeout(beat); window.removeEventListener("resize", resized); });
  document.fonts.ready.then(() => { if (!page.left && !drag) refit(); });      // les premières mesures ont pu se faire avec une autre police

  /** Taille de la grille. Sur un téléphone, la feuille de style garde une seule colonne et ignore le reste. */
  function shape() {
    const g = tried || data.grid;
    const set = (name, value) => (value ? root.style.setProperty(name, value) : root.style.removeProperty(name));
    const wide = g.columns && g.width ? g.columns * g.width + (g.columns - 1) * GAP : 0;
    // Avec un nombre de colonnes seul, elles se partagent la largeur ; trop étroites pour l'écran, il y en a moins.
    set("--colonnes", g.width ? `repeat(auto-fill, min(100%, ${g.width}px))`
      : g.columns ? `repeat(auto-fill, minmax(max(min(100%, 8rem), calc((100% - ${(g.columns - 1) * GAP}px) / ${g.columns} - .1px)), 1fr))` : "");
    set("--largeur", wide && `${wide + 1}px`);
    set("--hauteur", g.height && `${g.height}px`);
    root.parentNode.style.maxWidth = wide > 1500 ? `${wide + 60}px` : "";
  }

  /** Range des tuiles comme la feuille de style (« dense ») : chacune prend la première place où elle tient. Renvoie des feuilles de `rows` lignes. */
  function pack(items, columns, rows = Infinity) {
    const leaves = [];
    for (const [id, w, k] of items) {
      for (let n = 0, done = false; !done; n++) {
        const l = leaves[n] || (leaves[n] = { taken: new Set(), list: [], height: 0 });
        for (let y = 0; y <= rows - k && !done; y++) for (let x = 0; x <= columns - w && !done; x++) {
          const cells = Array.from({ length: w * k }, (x0, i) => (y + Math.floor(i / w)) * columns + x + (i % w));
          if (cells.some((c) => l.taken.has(c))) continue;
          cells.forEach((c) => l.taken.add(c));
          l.list.push(id);
          l.height = Math.max(l.height, y + k);
          done = true;
        }
      }
    }
    return leaves;
  }

  /** Lignes qu'occupent les tuiles d'un groupe large de `w` colonnes. */
  function linesIn(p, id, w) { return Math.max(1, ...pack(p.groups[id].tiles.map((t) => { const [a, b] = p.sizes[t] || [1, 1]; return [t, Math.min(a, w), b]; }), w).map((l) => l.height)); }
  /** Ce qu'un groupe prend sur sa hauteur pour lui-même : ses marges, et son titre. */
  function trim(p, id) { return 2 * TIGHT + (editing ? GRIP : p.groups[id].named ? HEAD : 0); }

  /** Place voulue par une tuile, ramenée à ce que la grille peut donner. Un groupe prend au moins celle qu'il faut à ses tuiles, un peu tassées si on l'a réduit. */
  function sizeOf(p, id, columns) {
    const { rows } = tried || data.grid, group = p.groups[id];
    let [w, k] = p.sizes[id] || (group ? [2, 0] : [1, 1]);
    w = Math.min(w, columns);
    if (group) {
      const lines = linesIn(p, id, w), low = rowHeight() * (k ? .68 : .75);
      k = Math.max(k, Math.ceil((trim(p, id) + lines * low + (lines - 1) * TIGHT + GAP) / (rowHeight() + GAP) - .02));
    }
    return [w, rows ? Math.min(k, rows) : k];
  }

  /** Donne sa taille à un groupe, puis à ses tuiles, qui s'en partagent la hauteur. */
  function fitGroup(el, p, [w, k]) {
    const id = el.tileId, lines = linesIn(p, id, w), room = k * rowHeight() + (k - 1) * GAP - trim(p, id), cell = Math.max(44, (room - (lines - 1) * TIGHT) / lines);
    el.inside.classList.toggle("deborde", !small() && lines * cell + (lines - 1) * TIGHT > room + 2);      // lignes limitées par « Disposition » : le groupe défile
    el.style.gridColumn = `span ${w}`;
    el.style.gridRow = `span ${k}`;
    el.style.setProperty("--dedans", w);
    el.style.setProperty("--ligne", `${Math.floor(Math.min(cell, rowHeight() * .68))}px`);
    for (const t of el.inside.children) { const [a, b] = p.sizes[t.tileId] || [1, 1]; fit(t, [Math.min(a, w), b], { height: cell, gap: TIGHT }); }
  }

  /** Remet chaque tuile et chaque groupe à sa taille. */
  function refit() {
    const p = sheetNow(), columns = tracks().length;
    for (const el of grid.children) if (el.tileId) { const size = sizeOf(p, el.tileId, columns); if (el.inside) fitGroup(el, p, size); else fit(el, size); }
    squeeze();
  }

  /** Une adresse un peu trop longue pour sa ligne est écrite un peu plus petit, plutôt que coupée. Au-delà d'un cinquième, elle passe à la ligne ou finit par « … ». */
  function squeeze() {
    const rows = [...grid.querySelectorAll(".sous")];
    rows.forEach((el) => { el.style.fontSize = ""; });
    const todo = rows.map((el) => {
      const style = getComputedStyle(el), room = el.parentNode.clientWidth;
      pen.font = `${style.fontWeight} ${style.fontSize} ${style.fontFamily}`;
      return [el, parseFloat(style.fontSize), room / pen.measureText(el.textContent).width];
    });
    for (const [el, size, part] of todo) if (part < 1 && part >= .8) el.style.fontSize = `${(size * part * .99).toFixed(2)}px`;
  }

  /** Donne sa taille à une tuile. Au-delà de 140 px de haut, l'icône passe au-dessus du nom. `cell` : la hauteur d'une ligne, dans un groupe. */
  function fit(el, [w, k], cell) {
    const fixed = !!cell || !!(tried || data.grid).height || k > 1, high = k * (cell ? cell.height : rowHeight()) + (k - 1) * (cell ? cell.gap : GAP);
    el.style.gridColumn = w > 1 ? `span ${w}` : "";
    el.style.gridRow = k > 1 ? `span ${k}` : "";
    el.classList.toggle("reglee", fixed);
    el.classList.toggle("debout", fixed && high >= 140);
    el.classList.toggle("mince", fixed && high < 62);
    if (!fixed) return;
    const icon = high < 140 ? Math.min(64, high - (cell ? 18 : 28)) : Math.min(220, Math.max(40, high - 100));
    // Lignes de texte qui tiennent : une pour le titre, deux s'il y a de la place, le reste pour l'adresse. Au-delà, le texte finit par « … » au lieu d'être coupé.
    const lines = Math.floor((high < 140 ? high - 16 : high - icon - 30) / 22), head = lines >= 4 ? 2 : 1;
    el.style.setProperty("--icone", `${icon}px`);
    el.style.setProperty("--titre", head);
    el.style.setProperty("--lignes", Math.max(1, Math.min(3, lines - head)));
  }

  /** Tuiles de la feuille affichée. En mode « Personnaliser », toutes, pour pouvoir les déplacer d'une feuille à l'autre. */
  function leafOf(p) {
    const { rows } = tried || data.grid, columns = tracks().length;
    if (shownPage !== p.id) { shownPage = p.id; leaf = 0; }
    pager.hidden = true;
    const shown = editing ? p.tiles : p.tiles.filter((id) => !p.groups[id] || p.groups[id].tiles.length);      // un groupe vide ne se voit que pour le remplir
    if (!rows || editing || small() || !shown.length) { pager.replaceChildren(); return shown; }
    const leaves = pack(shown.map((id) => [id, ...sizeOf(p, id, columns)]), columns, rows);
    leaf = Math.min(leaf, leaves.length - 1);
    pager.hidden = leaves.length < 2;
    pager.replaceChildren(...leaves.map((x0, i) => h("button", { "aria-pressed": String(i === leaf), "aria-label": _("Tuiles, partie {0} sur {1}", i + 1, leaves.length), onclick: () => { leaf = i; draw(); } }, String(i + 1))));
    return leaves[leaf].list;
  }

  function draw() {
    const p = sheetNow(), auto = p.rule === "down" || p.rule === "text", byId = new Map(data.tiles.map((t) => [t.id, t]));
    tabs.hidden = data.pages.length < 2 && !editing;
    tabs.replaceChildren(...data.pages.map((x) => h("a", { href: link(x), "aria-current": x === p && "page" }, x.title,
      x.rule === "down" && x.tiles.length > 0 && h("span", { class: "compte" }, String(x.tiles.length)))));
    const btn = (look, text, run, sign) => h("button", { class: look, onclick: run, icon: sign }, text);
    tools.hidden = bar.hidden = !editing;
    tools.replaceChildren(btn("lien", _("Régler cette page"), () => pageForm(p)), btn("lien", _("Ajouter une page"), () => pageForm()));
    bar.replaceChildren(...[h("p", {}, auto ? _("Le contenu de cette page est automatique : « Régler cette page » change la règle.")
      : _("Faites glisser une tuile pour la déplacer{0}, ou son coin en bas à droite pour l'agrandir. Au clavier : les flèches.", Object.keys(p.groups).length ? _(", même d'un groupe à l'autre") : "")),
      !auto && adder, p.rule === "all" && data.hidden.length > 0 && btn("btn", _("Tuiles retirées ({0})", data.hidden.length), hiddenDialog),
      btn("btn", _("Disposition"), () => gridForm(data.grid, data.labels, { preview: (g) => { tried = g; editing = !g; draw(); }, done: page.refresh })), btn("btn fort", _("Terminé"), page.arrange)].filter(Boolean));
    grid.classList.toggle("edition", editing);
    grid.classList.toggle("fixe", auto);
    shape();
    const leaves = leafOf(p);
    grid.replaceChildren(...leaves.map((id) => (p.groups[id] ? groupNode(id, p, byId) : Object.assign(tile(byId.get(id), p, auto), { tileId: id }))));
    refit();
    if (!leaves.length) grid.append(h("div", { class: "cadre vide" }, emptyText(p), p.rule === "all" && state && !data.linked && h("div", {}, h("a", { class: "btn ecrit", href: "#proxy" }, _("Relier Nginx Proxy Manager")))));
  }

  /** Toutes les tuiles d'une page, celles des groupes comprises. */
  function everyTile(p) { return p.tiles.flatMap((id) => (p.groups[id] ? p.groups[id].tiles : [id])); }

  /** Un cadre qui rassemble des tuiles. Son titre est facultatif, mais toujours là pendant qu'on range : c'est par lui qu'on le déplace. */
  function groupNode(id, p, byId) {
    const g = p.groups[id], inside = h("div", { class: "dedans" }, g.tiles.map((t) => Object.assign(tile(byId.get(t), p, false), { tileId: t })));
    const el = paint(h("section", { class: "groupe", "aria-label": g.title || _("Groupe") },
      editing ? h("div", { class: "tete", tabindex: "0", role: "button", "aria-label": _("Déplacer le groupe {0}", g.title), onpointerdown: (e) => grab(e, el), onkeydown: (e) => nudge(e, el) }, h("strong", {}, g.title), !g.named && h("span", { class: "faible petit" }, _("titre masqué")))
        : g.named && h("h2", { class: "tete" }, g.title), inside,
      editing && [h("div", { class: "gestes" }, h("button", { class: "modifier", title: _("Modifier"), "aria-label": _("Modifier le groupe {0}", g.title), onclick: () => groupForm(id) }, "✎"),
        h("button", { class: "retirer", title: _("Défaire le groupe"), "aria-label": _("Défaire le groupe {0}", g.title), onclick: () => ungroup(id) }, "×")),
      h("button", { class: "coin", title: _("Glisser pour changer la taille"), "aria-label": _("Taille du groupe {0}", g.title), onpointerdown: (e) => stretch(e, el), onkeydown: (e) => stretchByKey(e, el) })]), g.color);
    el.tileId = id;
    el.inside = inside;
    return el;
  }

  const ungroup = (id) => change("group-delete", { id, page: sheetNow().id }).then(() => toast(_("Groupe défait. Ses tuiles restent sur la page."))).catch(showError);

  function emptyText(p) {
    if (data.reading) return _("Lecture de Nginx Proxy Manager…");
    if (p.rule === "down") return data.tiles.length ? _("Tous les services répondent.") : _("Aucun service à surveiller pour l'instant.");
    if (!state) return _("Aucun service à afficher pour l'instant.");
    if (p.rule === "text") return _("Aucun service ne contient {0}.", p.words.map((w) => _("« {0} »", w)).join(_(" ou ")));
    if (p.rule === "pick") return _("Aucun service choisi. Menu « Administration », « Personnaliser l'accueil », puis « Régler cette page ».");
    return data.problem || (data.linked ? _("Aucune tuile. Menu « Administration », « Personnaliser l'accueil » permet d'en ajouter.") : _("Reliez Nginx Proxy Manager pour voir vos services ici, ou ajoutez des tuiles : menu « Administration », « Personnaliser l'accueil »."));
  }

  function picture(t) {
    return t.icon ? h("img", { class: "icone", src: t.icon, alt: "", draggable: "false" }) : h("span", { class: "icone lettre", "aria-hidden": "true" }, [...t.title][0].toUpperCase());
  }

  function tile(t, p, auto) {
    const main = t.first === "direct" ? t.direct : t.proxy;
    // Une adresse trop longue passe à la ligne après un point, pas au milieu d'un mot.
    const dotted = (text) => (/^[^\s.]+(\.[^\s.]+)+$/.test(text) ? text.split(".").flatMap((x, i, all) => (i < all.length - 1 ? [x + ".", h("wbr")] : [x])) : text);
    const under = t.state === "down" ? t.why : t.sub;
    const body = t.clock ? clockFace(t) : [picture(t), h("span", { class: "nom" }, h("strong", { title: t.title }, dotted(t.title)), under && h("span", { class: "sous" + (t.state === "down" ? " panne" : ""), title: under }, dotted(under)))];
    if (t.clock && !editing) return paint(h("article", { class: "tuile" }, h("div", { class: "principal" }, body)), t.color);
    const dot = t.state && h("i", { class: "point " + t.state, title: t.why, role: "img", "aria-label": t.why });
    const shell = t.ssh && h("button", { class: "ssh", title: _("Terminal SSH {0}@{1}", t.ssh.user, t.ssh.host), "aria-label": _("Terminal SSH sur la machine de {0}", t.title), onclick: () => openShell(t.ssh.host) }, ">_");
    if (!editing) return paint(h("article", { class: "tuile" + (shell ? " avec-ssh" : "") }, h("a", { class: "principal", href: main, target: "_blank", rel: "noreferrer" }, body), dot, shell), t.color);
    const el = paint(h("article", { class: "tuile" }, auto ? h("div", { class: "principal" }, body) : h("div", { class: "principal", tabindex: "0", role: "button", "aria-label": _("Déplacer {0}", t.title),
      onpointerdown: (e) => grab(e, el), onkeydown: (e) => nudge(e, el) }, body), dot,
    h("div", { class: "gestes" }, h("button", { class: "modifier", title: _("Modifier"), "aria-label": _("Modifier {0}", t.title), onclick: () => tileForm(t) }, "✎"),
      !auto && h("button", { class: "retirer", title: _("Retirer"), "aria-label": _("Retirer {0}", t.title), onclick: () => remove(t, p) }, "×")),
    !auto && h("button", { class: "coin", title: _("Glisser pour changer la taille"), "aria-label": _("Taille de {0}", t.title), onpointerdown: (e) => stretch(e, el), onkeydown: (e) => stretchByKey(e, el) })), t.color);
    return el;
  }

  const within = (box) => [...box.children].map((x) => x.tileId);
  const ids = () => [...grid.children].map((x) => (x.inside ? `${x.tileId}[${within(x.inside)}]` : x.tileId));
  /** Reprend dans la page l'ordre affiché : les tuiles, les groupes, et ce qu'ils contiennent. */
  function sync() {
    const p = sheetNow();
    touched();
    p.tiles = within(grid);
    for (const x of grid.children) if (x.inside) p.groups[x.tileId].tiles = within(x.inside);
  }
  async function saveOrder() {
    const p = sheetNow();
    sync();
    try { await api("dashboard/order", { ids: p.tiles, page: p.id, groups: Object.fromEntries(Object.entries(p.groups).map(([id, g]) => [id, g.tiles])) }); await catchUp(); } catch (e) { showError(e); }
  }

  /** Change la grille, puis fait glisser les autres tuiles de leur ancienne place à la nouvelle. */
  function glide(change, except) {
    const calm = matchMedia("(prefers-reduced-motion: reduce)").matches, all = [...grid.querySelectorAll(".tuile, .groupe")];
    // Une tuile rangée dans un groupe se mesure depuis lui : il glisse déjà pour elle.
    const spot = (x) => { const a = x.getBoundingClientRect(), g = x.parentNode.closest(".groupe"), b = g && g !== x ? g.getBoundingClientRect() : { left: 0, top: 0 }; return { left: a.left - b.left, top: a.top - b.top }; };
    const from = new Map(all.map((x) => [x, spot(x)]));
    change();
    all.forEach((x) => x.getAnimations().forEach((a) => a.cancel()));
    const to = new Map(all.map((x) => [x, spot(x)]));
    for (const x of all) {
      const a = from.get(x), b = to.get(x);
      if (!calm && x !== except && (a.left !== b.left || a.top !== b.top)) x.animate([{ transform: `translate(${a.left - b.left}px, ${a.top - b.top}px)` }, { transform: "none" }], { duration: 160, easing: "ease-out" });
    }
  }

  /** Suit le pointeur jusqu'à ce qu'on le relâche, même s'il sort de la poignée. Au bord de l'écran, la page défile. */
  function follow(e, el, move, end) {
    const id = e.pointerId;
    drag = el;
    const onMove = (m) => {
      if (m.pointerId !== id) return;
      if (m.clientY < 80) scrollBy(0, -12); else if (m.clientY > innerHeight - 80) scrollBy(0, 12);
      move(m);
    };
    const onEnd = (m) => {
      if (m.pointerId !== id) return;
      document.removeEventListener("pointermove", onMove);
      document.removeEventListener("pointerup", onEnd);
      document.removeEventListener("pointercancel", onEnd);
      drag = null;
      end();
    };
    document.addEventListener("pointermove", onMove);
    document.addEventListener("pointerup", onEnd);
    document.addEventListener("pointercancel", onEnd);
  }

  /** Déplacer, à la souris comme au doigt : la tuile suit le pointeur, les autres lui font de la place. */
  function grab(e, el) {
    if (e.button || drag) return;
    const before = ids().join(), box = el.getBoundingClientRect(), x0 = e.clientX, y0 = e.clientY;
    let copy = null, last = null, at = null, when = 0, timer = 0, latest = null;
    /** Met la tuile là où est le pointeur. Après un échange, on laisse les tuiles se poser et le pointeur avancer : sinon deux
        tailles différentes s'échangeraient sans fin. Un geste rapide est repris ensuite, ou au relâchement (« now »). */
    const settle = (now) => {
      clearTimeout(timer);
      const m = latest, rest = 180 - (performance.now() - when);
      if (now) for (const x of grid.querySelectorAll(".tuile, .groupe")) x.getAnimations().forEach((a) => a.finish());
      // Ce qu'il y a sous le pointeur : une tuile, sinon le groupe qui l'entoure. Un groupe ne va pas dans un autre : il ne voit que la page.
      const over = document.elementsFromPoint(m.clientX, m.clientY).map((x) => (el.inside ? [...grid.children].find((c) => c.contains(x)) : x.closest(".tuile, .groupe"))).find((x) => x && grid.contains(x));
      if (over === el) last = null;
      if (at && Math.hypot(m.clientX - at[0], m.clientY - at[1]) < 12) return;
      if (rest > 0 && !now) { timer = setTimeout(settle, rest); return; }
      const past = (box) => { const end = box.lastChild.getBoundingClientRect(); return m.clientY > end.bottom || (m.clientY > end.top && m.clientX > end.right); };
      let place, home = el.parentNode;
      if (over && over !== el && over !== last) {
        if (over.inside && !el.inside) {                                  // le cadre d'un groupe : on y entre, ou on y va à la fin
          if (home !== over.inside || el !== over.inside.lastChild && past(over.inside)) { home = over.inside; place = null; }
        } else if (over.parentNode === home) {
          const list = [...home.children];
          place = list.indexOf(el) < list.indexOf(over) ? over.nextSibling : over;
        } else {
          const box = over.getBoundingClientRect();
          home = over.parentNode;
          place = m.clientX < box.left + box.width / 2 ? over : over.nextSibling;
        }
      } else if (!over && grid.lastChild !== el && past(grid)) { home = grid; place = null; }
      else if (!over && home !== grid) { place = home.closest(".groupe").nextSibling; home = grid; }      // sortie du groupe : juste après lui
      if (place === undefined) return;
      last = over && !over.inside ? over : null;
      at = [m.clientX, m.clientY];
      when = performance.now();
      glide(() => { home.insertBefore(el, place); sync(); refit(); }, el);
    };
    follow(e, el, (m) => {
      if (!copy) {
        if (Math.hypot(m.clientX - x0, m.clientY - y0) < 5) return;
        copy = el.cloneNode(true);
        copy.classList.add("volante");
        for (const [k, v] of [["left", box.left], ["top", box.top], ["width", box.width], ["height", box.height]]) copy.style[k] = v + "px";
        root.append(copy);
        el.classList.add("saisie");
      }
      copy.style.transform = `translate(${m.clientX - x0}px, ${m.clientY - y0}px)`;
      latest = m;
      settle();
    }, () => {
      if (copy) { settle(true); copy.remove(); }
      el.classList.remove("saisie");
      if (ids().join() !== before) saveOrder();
    });
  }

  function setSize(el, size) {
    const p = sheetNow();
    touched();
    glide(() => { p.sizes[el.tileId] = size; refit(); }, el);
  }

  async function saveSize(el) {
    const p = sheetNow(), [width, height] = p.sizes[el.tileId];
    try { await api("dashboard/resize", { id: el.tileId, page: p.id, width, height }); await catchUp(); } catch (e) { showError(e); }
  }

  /** Colonnes, et place prise, là où se trouve une tuile : la page, ou un groupe. */
  const columnsAt = (el) => (el.parentNode === grid ? tracks() : getComputedStyle(el.parentNode).gridTemplateColumns.split(" ").map(parseFloat));
  const takenBy = (el, columns) => { if (el.parentNode === grid) return sizeOf(sheetNow(), el.tileId, columns); const [w, k] = sheetNow().sizes[el.tileId] || [1, 1]; return [Math.min(w, columns), k]; };

  /** Bornes d'une tuile : la largeur de la grille, et ses lignes si elles sont limitées. */
  const bounded = (w, k, columns) => [Math.max(1, Math.min(w, columns)), Math.max(1, Math.min(k, (tried || data.grid).rows || 8))];

  /** Redimensionner par le coin : un cadre suit le pointeur, la tuile prend le nombre de cases le plus proche. */
  function stretch(e, el) {
    if (e.button || drag) return;
    e.preventDefault();
    const box = el.getBoundingClientRect(), x0 = e.clientX, y0 = e.clientY + scrollY, columns = columnsAt(el), start = takenBy(el, columns.length), gap = el.parentNode === grid ? GAP : TIGHT;
    // Dans un groupe, les lignes se partagent la hauteur : l'unité est celle qu'on voit.
    const unitX = columns[0] + gap, unitY = gap === TIGHT ? (box.height + gap) / start[1] : (data.grid.height || Math.max(LOW, start[1] === 1 ? box.height : 0)) + gap, frame = h("i", { class: "gabarit" });
    let now = start;
    el.append(frame);
    el.classList.add("etiree");
    follow(e, el, (m) => {
      const width = Math.max(40, box.width + m.clientX - x0), height = Math.max(40, box.height + m.clientY + scrollY - y0);
      frame.style.width = width + "px";
      frame.style.height = height + "px";
      const next = bounded(Math.round((width + gap) / unitX), Math.round((height + gap) / unitY), columns.length);
      if (next.join() !== now.join()) { now = next; setSize(el, now); }
    }, () => {
      frame.remove();
      el.classList.remove("etiree");
      if (now.join() !== start.join()) saveSize(el);
    });
  }

  function stretchByKey(e, el) {
    const step = { ArrowRight: [1, 0], ArrowLeft: [-1, 0], ArrowDown: [0, 1], ArrowUp: [0, -1] }[e.key];
    if (!step) return;
    e.preventDefault();
    const columns = columnsAt(el).length, now = takenBy(el, columns), next = bounded(now[0] + step[0], now[1] + step[1], columns);
    if (next.join() === now.join()) return;
    setSize(el, next);
    saveSize(el);
  }

  function nudge(e, el) {
    const back = e.key === "ArrowLeft" || e.key === "ArrowUp", next = e.key === "ArrowRight" || e.key === "ArrowDown";
    const to = back ? el.previousElementSibling : next ? el.nextElementSibling : null;
    if (!back && !next) return;
    e.preventDefault();
    if (!to) return;
    el.parentNode.insertBefore(el, back ? to : to.nextSibling);
    el.firstChild.focus();
    saveOrder();
  }

  const change = async (action, more) => { const res = await api("dashboard/" + action, more); await page.refresh(); return res; };

  function remove(t, p) {
    const elsewhere = data.pages.some((x) => x !== p && x.rule !== "down" && everyTile(x).includes(t.id));
    if (p.rule === "pick" && (!t.own || elsewhere)) return change("unpick", { id: t.id, page: p.id }).then(() => toast(_("{0} retiré de la page {1}.", t.title, p.title))).catch(showError);
    if (!t.own) return change("hide", { id: t.id }).then(() => toast(_("{0} retiré de la page {1}. Le service, lui, ne change pas.", t.title, p.title))).catch(showError);
    confirmDialog({ title: _("Supprimer la tuile {0} ?", t.title), text: _("Elle a été ajoutée à la main : il faudra la recréer pour la retrouver."), action: _("Supprimer"), working: "…", run: () => change("hide", { id: t.id }) });
  }

  function hiddenDialog() {
    const d = openDialog(h("div", { class: "contenu" }, h("h2", {}, _("Tuiles retirées")), h("ul", { class: "lignes" }, data.hidden.map((t) => h("li", {}, h("div", {}, t.title),
      h("div", {}, h("button", { class: "lien", onclick: async () => { d.close(); await change("show", { id: t.id }).catch(showError); } }, _("Remettre")),
        t.own && h("button", { class: "lien danger", onclick: async () => { d.close(); await change("hide", { id: t.id }).catch(showError); } }, _("Supprimer")))))),
    h("div", { class: "boutons" }, h("button", { class: "btn", onclick: () => d.close() }, _("Fermer")))));
  }

  /** Titre, règle et place d'une page. Sans « p », en ajoute une. */
  function pageForm(p) {
    const title = h("input", { value: p ? p.title : "", autocomplete: "off", maxlength: "30" });
    const rule = h("select", {}, [["down", _("Les services qui ne répondent pas")], ["pick", _("Les services que je choisis")], ["text", _("Les services qui contiennent un mot")]].map(([v, text]) => h("option", { value: v, selected: p ? p.rule === v : v === "pick" }, text)));
    const all = [...data.tiles, ...data.hidden].sort((a, b) => a.title.localeCompare(b.title, LANG));
    const boxes = all.map((t) => { const c = h("input", { type: "checkbox", checked: !!p && p.rule === "pick" && everyTile(p).includes(t.id) }); return { t, c, row: h("label", { class: "coche" }, c, h("span", {}, t.title, t.product && t.product.toLowerCase() !== t.title.toLowerCase() && h("small", { class: "faible" }, t.product))) }; });
    const words = h("input", { value: p ? p.words.join(", ") : "", autocomplete: "off", spellcheck: "false", placeholder: "proxmox, 192.168.1.84" });
    const pickRow = h("fieldset", { class: "cases longue" }, h("legend", {}, _("Services")), boxes.map((b) => b.row)), wordRow = field(_("Mots"), words, _("Séparés par des virgules. Cherchés dans le titre, le logiciel et l'adresse. Un nouveau service qui correspond s'ajoute tout seul."));
    const rest = data.pages.filter((x) => x !== p), at = p ? data.pages.indexOf(p) : rest.length;
    const place = h("select", {}, [...Array(rest.length + 1).keys()].map((i) => h("option", { value: i, selected: i === at }, i ? _("Après {0}", rest[i - 1].title) : _("En premier"))));
    const sync = () => { const v = p && p.base ? "" : rule.value; pickRow.hidden = v !== "pick"; wordRow.hidden = v !== "text"; };
    rule.addEventListener("change", sync);
    sync();
    const d = formDialog({ title: p ? _("Page {0}", p.title) : _("Ajouter une page"), action: p ? _("Enregistrer") : _("Ajouter"), body: [field(_("Titre"), title),
      !(p && p.base) && field(_("Montrer"), rule), pickRow, wordRow, rest.length > 0 && field(_("Place"), place, _("La première page est celle qui s'ouvre avec l'accueil."))],
      extra: p && !p.base && h("button", { class: "btn danger gauche", type: "button", onclick: async () => { try { await change("page-delete", { id: p.id }); d.close(); toast(_("Page {0} supprimée. Ses services restent sur les autres pages.", p.title)); } catch (e) { showError(e); } } }, _("Supprimer la page")),
      save: async () => {
        // Garde l'ordre déjà choisi sur la page ; les nouveaux services arrivent à la fin.
        const on = boxes.filter((b) => b.c.checked).map((b) => b.t.id), before = p && p.rule === "pick" ? everyTile(p).filter((id) => on.includes(id)) : [];
        const res = await change("page", { id: p ? p.id : "", title: title.value, rule: rule.value, ids: [...before, ...on.filter((id) => !before.includes(id))], words: words.value.split(","), place: +place.value });
        location.hash = "#accueil/" + encodeURIComponent(res.id);
      } });
    title.focus();
  }

  /** Groupe d'une tuile : le choix, s'il y a des groupes sur la page, et ce qu'il faut envoyer. */
  function groupChoice(t) {
    const p = sheetNow(), all = Object.entries(p.groups);
    if (!all.length) return { row: null, value: () => undefined };
    const select = h("select", {}, h("option", { value: "" }, _("Aucun")), all.map(([id, g]) => h("option", { value: id, selected: !!t && g.tiles.includes(t.id) }, g.title)));
    return { row: field(_("Groupe"), select), value: () => select.value };
  }
  const whereTo = (t, group) => ({ page: sheetNow().id, pick: !t && sheetNow().rule === "pick", group: group.value() });

  /** Titre, tuiles et place d'un groupe. Sans `id`, en ajoute un en tête de page. */
  function groupForm(id) {
    const p = sheetNow(), g = id && p.groups[id], byId = new Map(data.tiles.map((t) => [t.id, t]));
    const title = h("input", { value: g ? g.title : "", autocomplete: "off", maxlength: "40", placeholder: _("Multimédia") }), named = h("input", { type: "checkbox", checked: !g || g.named });
    const color = colorChoice(g ? g.color : "");
    const boxes = everyTile(p).map((x) => {
      const t = byId.get(x), other = Object.entries(p.groups).find(([n, o]) => n !== id && o.tiles.includes(x)), c = h("input", { type: "checkbox", checked: !!g && g.tiles.includes(x) });
      return { x, c, row: h("label", { class: "coche" }, c, h("span", {}, t.title, other && h("small", { class: "faible" }, _("dans {0}", other[1].title)))) };
    });
    const d = formDialog({ title: g ? _("Groupe {0}", g.title) : _("Ajouter un groupe"), action: g ? _("Enregistrer") : _("Ajouter"), working: "…", body: [field(_("Titre"), title),
      h("label", { class: "coche" }, named, h("span", {}, _("Afficher le titre"))), color.row,
      h("fieldset", { class: "cases longue" }, h("legend", {}, _("Tuiles")), boxes.map((b) => b.row)),
      h("p", { class: "faible petit" }, _("Vous pourrez aussi y faire glisser des tuiles, le déplacer par son titre et changer sa taille par son coin."))],
      extra: g && h("button", { class: "btn danger gauche", type: "button", onclick: () => { d.close(); ungroup(id); } }, _("Défaire le groupe")),
      save: async () => { await change("group", { id: id || "", page: p.id, title: title.value, named: named.checked, color: color.value(), ids: boxes.filter((b) => b.c.checked).map((b) => b.x) }); if (!id) scrollTo({ top: 0, behavior: "smooth" }); } });
    title.focus();
  }

  /** Une tuile « heure et date ». L'aperçu suit les réglages. */
  function clockForm(t) {
    const c = t ? t.clock : { show: "both", hours: "24", date: "complete", zone: "", seconds: false, week: false }, now = new Date();
    const pick = (options, value) => h("select", {}, options.map(([v, text]) => h("option", { value: v, selected: v === value }, text)));
    const show = pick([["both", _("L'heure et la date")], ["time", _("L'heure")], ["date", _("La date")]], c.show), hours = pick([["24", "24 heures"], ["12", _("12 heures (AM, PM)")]], c.hours);
    const day = pick(Object.keys(DATES).map((v) => [v, dateText(now, v, "")]), c.date), check = (on, text) => { const x = h("input", { type: "checkbox", checked: on }); return [x, h("label", { class: "coche" }, x, h("span", {}, text))]; };
    const [seconds, secondsRow] = check(c.seconds, _("Afficher les secondes")), [week, weekRow] = check(c.week, _("Afficher le numéro de la semaine"));
    const title = h("input", { value: t && t.renamed ? t.title : "", autocomplete: "off", maxlength: "60", placeholder: _("Facultatif, par exemple Tokyo") }), group = groupChoice(t), color = colorChoice(t ? t.color : "");
    const known = new Set(ZONES.map(([v]) => v)), regions = new Map();
    for (const z of Intl.supportedValuesOf ? Intl.supportedValuesOf("timeZone") : []) if (z.includes("/") && !known.has(z)) { const [r, ...city] = z.split("/"); if (!regions.has(r)) regions.set(r, []); regions.get(r).push([z, city.join(", ").replace(/_/g, " ")]); }
    const option = ([v, text]) => h("option", { value: v, selected: v === c.zone }, text);
    const zone = h("select", {}, option(["", _("Celui de l'appareil qui affiche la page")]), h("optgroup", { label: _("Courants") }, ZONES.map(option)), [...regions].map(([r, list]) => h("optgroup", { label: r }, list.map(option))));
    if (c.zone && zone.value !== c.zone) { zone.append(option([c.zone, c.zone])); zone.value = c.zone; }
    const value = () => ({ show: show.value, hours: hours.value, date: day.value, zone: zone.value, seconds: seconds.checked, week: week.checked });
    const sample = h("div", {}), hoursRow = field(_("Format de l'heure"), hours), dayRow = field(_("Format de la date"), day);
    const sync = () => {
      hoursRow.hidden = secondsRow.hidden = show.value === "date";
      dayRow.hidden = weekRow.hidden = show.value === "time";
      sample.replaceChildren(paint(h("div", { class: "tuile apercu", "aria-hidden": "true" }, h("div", { class: "principal" }, clockFace({ title: title.value.trim(), renamed: !!title.value.trim(), clock: value() }))), color.value()));
    };
    const d = formDialog({ title: t ? _("Heure et date") : _("Ajouter l'heure et la date"), action: t ? _("Enregistrer") : _("Ajouter"), working: "…", body: [sample, field(_("Afficher"), show), hoursRow, secondsRow, dayRow, weekRow, field(_("Fuseau horaire"), zone), field(_("Titre"), title), color.row, group.row],
      save: async () => { await change("tile", { id: t ? t.id : "", title: title.value, clock: value(), color: color.value(), ...whereTo(t, group) }); } });
    d.addEventListener("input", sync);
    sync();
    const run = setInterval(() => (d.isConnected ? sample.querySelector(".horloge").tick() : clearInterval(run)), 500);
  }

  /** Ce qu'affiche une tuile : son titre et la ligne du dessous. Chaque choix montre ce qu'il donnerait. */
  function labelChoice(t, title) {
    const look = t ? t.look : { top: "", sub: "", subtext: "", product: "", names: {}, found: "" }, { names } = look, proxied = !!t && !t.own;
    const say = (kind) => (kind === "product" ? (names.product ? _("Produit : {0}", names.product) : t ? _("Produit : non reconnu, à préciser") : _("Produit, s'il est reconnu")) : proxied ? `${LABELS[kind]} : ${names[kind]}` : names.fqdn ? _("Adresse : {0}", names.fqdn) : _("Adresse du site"));
    const pick = (now, options) => h("select", {}, options.map(([value, label]) => h("option", { value, selected: value === now }, label)));
    const usual = (line) => { const x = LABELS[data.labels[line]]; return ["", _("Comme les autres tuiles ({0})", x[0].toLowerCase() + x.slice(1))]; };
    const top = proxied && pick(t.renamed ? "text" : look.top, [usual("top"), ...["dns", "fqdn", "product"].map((k) => [k, say(k)]), ["text", _("Autre texte")]]);
    const sub = pick(look.sub, [usual("sub"), ["auto", LABELS.auto], proxied && ["dns", say("dns")], ["fqdn", say("fqdn")], ["product", say("product")], ["none", LABELS.none], ["text", _("Autre texte")]].filter(Boolean));
    const other = h("input", { value: look.subtext, autocomplete: "off", maxlength: "60", placeholder: _("Au grenier") }), product = h("input", { value: look.product, autocomplete: "off", maxlength: "40", placeholder: look.found || "Immich" });
    const titleRow = proxied && field(_("Titre"), title), otherRow = field(_("Texte sous le titre"), other), productRow = field(_("Nom du produit"), product, look.found || !t ? _("Vide : celui que HomeNetwork reconnaît.") : _("HomeNetwork ne l'a pas reconnu : écrivez-le ici."));
    const sync = () => {
      if (top) titleRow.hidden = top.value !== "text";
      otherRow.hidden = sub.value !== "text";
      productRow.hidden = ![top && (top.value || data.labels.top), sub.value || data.labels.sub].includes("product");
    };
    for (const x of [top, sub]) if (x) x.addEventListener("change", sync);
    sync();
    return { rows: [top && [field(_("Titre de la tuile"), top), titleRow], field(_("Sous le titre"), sub), otherRow, productRow],
      value: () => {
        if (top && top.value === "text" && !title.value.trim()) throw new Error(_("Écrivez le titre de la tuile, ou choisissez-en un autre."));
        return { title: !top || top.value === "text" ? title.value : "", top: top && top.value !== "text" ? top.value : "", sub: sub.value, subtext: other.value, product: product.value };
      } };
  }

  /** Tuile qui ouvre une adresse. `check` : surveiller ce site, ou n'en faire qu'un lien. */
  function tileForm(t, check = !t || t.watched) {
    if (t && t.clock) return clockForm(t);
    const input = (value, more) => h("input", { value: value || "", autocomplete: "off", spellcheck: "false", ...more });
    const title = input(t && (t.own || t.renamed) ? t.title : "", { placeholder: t ? t.name : "" }), color = colorChoice(t ? t.color : ""), text = labelChoice(t, title), url = input(t && t.own ? t.direct : "", { placeholder: check ? "http://192.168.1.1" : "https://exemple.fr", inputmode: "url" });
    const first = h("select", {}, h("option", { value: "" }, _("Par le reverse proxy")), h("option", { value: "1", selected: !!t && t.first === "direct" }, _("Directement, sans le reverse proxy")));
    const kind = h("select", {}, [["", t && t.icon ? _("Garder l'icône actuelle") : _("Chercher automatiquement")], t && ["search", _("Chercher de nouveau")], ["file", _("Envoyer une image")], ["slug", _("Choisir dans la bibliothèque")]]
      .filter(Boolean).map(([v, text]) => h("option", { value: v }, text)));
    const file = h("input", { type: "file", accept: "image/png,image/svg+xml,image/jpeg,image/webp,image/gif,image/x-icon,.ico" }), slug = input("", { placeholder: "home-assistant" });
    const alarm = h("input", { type: "checkbox", checked: !t || !t.quiet }), watched = h("input", { type: "checkbox", checked: check }), group = groupChoice(t);
    const alarmRow = h("label", { class: "coche" }, alarm, h("span", {}, _("M'alerter si ce service tombe en panne"), h("small", { class: "faible" }, _("À décocher pour une machine que vous éteignez. Les alertes se règlent dans la page Service."))));
    const fileRow = field(_("Image"), file, _("PNG, SVG, JPEG, WebP, GIF ou ICO, 1 Mo au maximum.")), slugRow = field(_("Nom de l'icône"), slug, _("En anglais, avec des tirets. Les noms sont listés sur dashboardicons.com."));
    const sync = () => { fileRow.hidden = kind.value !== "file"; slugRow.hidden = kind.value !== "slug"; alarmRow.hidden = !watched.checked; };
    kind.addEventListener("change", sync);
    watched.addEventListener("change", sync);
    sync();
    formDialog({ title: t ? _("Tuile {0}", t.title) : check ? _("Ajouter un service") : _("Ajouter un lien"), action: t ? _("Enregistrer") : _("Ajouter"), body: [
      t && !t.own ? [text.rows, field(_("Ouvrir"), first)] : [field(_("Titre"), title), field(_("Adresse"), url), text.rows], field(_("Icône"), kind), fileRow, slugRow, color.row, group.row,
      (!t || t.own) && h("label", { class: "coche" }, watched, h("span", {}, _("Vérifier chaque minute que ce site répond"), h("small", { class: "faible" }, _("Sans cela, la tuile est un simple lien, sans voyant ni alerte.")))), alarmRow],
      save: async () => {
        let icon;
        if (kind.value === "search") icon = {};
        if (kind.value === "slug") { if (!slug.value.trim()) throw new Error(_("Indiquez le nom de l'icône.")); icon = { slug: slug.value }; }
        if (kind.value === "file") {
          if (!file.files[0]) throw new Error(_("Choisissez une image."));
          icon = { image: await new Promise((ok, no) => { const r = new FileReader(); r.onload = () => ok(r.result); r.onerror = () => no(new Error(_("Cette image n'a pas pu être lue."))); r.readAsDataURL(file.files[0]); }) };
        }
        const link = url.value.trim(), full = !link || link.includes("://") || watched.checked ? link : "https://" + link;      // un site d'Internet est en https
        await change("tile", { id: t ? t.id : "", ...text.value(), url: full, color: color.value(), plain: !watched.checked, direct: first.value === "1", quiet: !alarm.checked, icon, ...whereTo(t, group) });
        setTimeout(() => page.refresh().catch(() => {}), 2500);      // le temps de trouver l'icône
      } });
    title.focus();
  }
}

// ---------------------------------------------------------------- tableau triable

function sortable(columns, sort, onSort) {
  return h("thead", {}, h("tr", {}, columns.map(([key, label]) => key
    ? h("th", { "aria-sort": sort.key === key && (sort.dir > 0 ? "ascending" : "descending") },
      h("button", { onclick: () => { sort.dir = sort.key === key ? -sort.dir : 1; sort.key = key; onSort(); } }, label))
    : h("th", {}, label))));
}

function choice(options, get, set) {
  const el = h("div", { class: "choix", role: "group" });
  const draw = () => el.replaceChildren(...options().map(([id, label]) =>
    h("button", { "aria-pressed": String(get() === id), onclick: () => { set(id); draw(); } }, label)));
  el.draw = draw;
  return el;
}

// ---------------------------------------------------------------- page Réseau

const watched = (ranges, ip) => { const n = ipNum(ip); return ranges.some(([a, b]) => n >= a && n <= b); };

/** Anneau d'avancement autour d'un bouton rond. Un passage ne sait pas d'avance quand il finira : l'anneau avance au rythme du précédent,
 *  attend un peu avant le tour complet, et ne se ferme, en vert, que lorsque c'est vraiment fini. */
function ring() {
  const NS = "http://www.w3.org/2000/svg", el = document.createElementNS(NS, "svg"), arc = document.createElementNS(NS, "circle"), NEAR = 6;
  el.setAttribute("viewBox", "0 0 44 44");
  el.setAttribute("class", "anneau");
  el.setAttribute("aria-hidden", "true");
  for (const [k, v] of Object.entries({ cx: 22, cy: 22, r: 20, pathLength: 100 })) arc.setAttribute(k, v);
  el.append(arc);
  const still = matchMedia("(prefers-reduced-motion: reduce)");
  let move = null, on = false;
  const left = (part) => Math.max(NEAR, 100 - 100 * part);
  const go = (from, to, ms) => { if (move) move.cancel(); arc.style.strokeDashoffset = to; move = arc.animate([{ strokeDashoffset: from }, { strokeDashoffset: to }], { duration: ms }); return move; };
  return { el,
    run: (elapsed, total) => {
      if (still.matches) { arc.style.strokeDashoffset = left(elapsed / total); el.classList.add("court"); el.classList.remove("fini"); on = true; return; }
      if (on) return;
      on = true;
      el.classList.remove("fini");
      el.classList.add("court");
      go(left(elapsed / total), NEAR, Math.max(200, 1000 * (total - elapsed)));
    },
    end: () => {
      if (!on) return;
      on = false;
      const from = parseFloat(getComputedStyle(arc).strokeDashoffset), done = () => { if (!on) el.classList.remove("court"); };
      el.classList.add("fini");
      if (still.matches) { arc.style.strokeDashoffset = 0; done(); } else go(from, 0, 260).finished.then(done, () => {});
    } };
}

async function pageNetwork(root, page) {
  let net, block = null, filter = "tous";
  const sort = { key: "ip", dir: 1 };
  const KIND_TEXT = { fixe: _("fixe"), dynamique: _("dynamique"), "hors DHCP": _("hors DHCP"), parti: _("parti"), ignore: _("ignoré") };
  const KINDS = { tous: () => true, baux: (d) => d.lease, fixes: (d) => d.reservation, hors: (d) => d.kind === "hors DHCP", nouveaux: (d) => d.new.length };
  const search = h("input", { type: "search", placeholder: _("Nom, adresse, MAC"), "aria-label": _("Filtrer les appareils"), oninput: () => drawTable() });
  const map = h("div", {}), about = new Map(), table = h("div", { class: "cadre" });
  const kinds = choice(() => {
    const c = (f) => net.devices.filter(f).length;
    const extra = [["hors", _("Hors DHCP")], ["nouveaux", _("Nouveaux")]].filter(([id]) => id === filter || c(KINDS[id]));
    return [["tous", _("Tous {0}", net.devices.length)], ["baux", _("Baux en cours {0}", c(KINDS.baux))], ["fixes", _("Baux fixes {0}", c(KINDS.fixes))],
      ...extra.map(([id, label]) => [id, `${label} ${c(KINDS[id])}`])];
  }, () => filter, (v) => { filter = v; drawTable(); });

  page.refresh = async () => { const [fresh, now] = await Promise.all([api("network"), api("presence")]); net = fresh; show(now); draw(); };
  page.show = () => {
    if (!wanted) return;
    filter = wanted; wanted = null; search.value = "";
    kinds.draw(); drawTable();
    table.scrollIntoView({ block: "center" });
  };
  const [first, now] = await Promise.all([api("network"), api("presence")]);
  net = first;
  show(now);
  const status = presenceBar(), tip = hint();
  root.append(h("h1", { class: "hors-vue" }, _("Réseau")), map, status, h("div", { class: "outils" }, search, kinds,
    h("button", { class: "btn fort", icon: "plus", onclick: () => reservationForm(net, {}) }, _("Ajouter un bail fixe"))), table);
  kinds.draw();
  page.live = live;
  draw();
  if (wanted) requestAnimationFrame(page.show);
  every(page, 15, page.refresh);
  onLeave(page, () => tip.stop());
  function draw() { drawMap(); kinds.draw(); drawTable(); refreshLive(); }

  /** Ce que cette page a en propre : les cases rouges du plan, la barre de vérification, l'infobulle. */
  function live() {
    const quiet = hiddenFaults();
    for (const cell of map.querySelectorAll(".plan .case[data-ip]")) {
      const ip = cell.dataset.ip, bad = seen.faults[ip], ids = bad === "machine" ? ["machine:" + ip] : (seen.ports[ip] || []).filter((p) => p.down).map((p) => `port:${ip}:${p.port}`);
      cell.classList.toggle("port-ferme", bad === "port");
      cell.classList.toggle("hors-ligne", bad === "machine");
      cell.classList.toggle("vue", !!bad && ids.every((id) => quiet.includes(id)));          // une panne masquée reste rouge, mais ne bat plus
      if (bad) cell.setAttribute("aria-description", faultWords(ip)); else cell.removeAttribute("aria-description");
    }
    for (const b of map.querySelectorAll(".blocs [data-from]")) b.classList.toggle("pastille", Object.keys(seen.faults).some((ip) => ipNum(ip) >= +b.dataset.from && ipNum(ip) <= +b.dataset.to));
    status.draw();
    tip.draw();
  }

  /** Sous le plan : les légendes à gauche, la vérification à droite. */
  function presenceBar() {
    const LABELS = { 0: _("à la demande"), 10: _("toutes les 10 s"), 30: _("toutes les 30 s"), 60: _("toutes les minutes"),
      120: _("toutes les 2 min"), 300: _("toutes les 5 min"), 600: _("toutes les 10 min"), 1800: _("toutes les 30 min") };
    const text = h("span", {}), select = h("select", { "aria-label": _("Fréquence de la vérification"), title: _("Fréquence de la vérification du plan. Ce que vous surveillez est testé chaque minute dans tous les cas."), disabled: !canEdit(), onchange: async () => {
      try { show(await api("presence/interval", { interval: +select.value })); } catch (e) { showError(e); }
      status.draw();
    } }, Object.entries(LABELS).map(([v, l]) => h("option", { value: v }, l)));
    let asked = false, soon = null;
    const progress = ring();
    const now = h("button", { class: "btn rond", icon: "rotate-cw", title: _("Vérifier maintenant"), "aria-label": _("Vérifier maintenant"), onclick: async () => {
      if (asked) return;
      asked = true; turn();
      try { show(await api("presence/scan", {})); await reload(); } catch (e) { showError(e); }
      asked = false; status.draw();
    } });
    now.append(progress.el);
    // La flèche tourne pendant chaque passage, demandé ou automatique, et finit toujours son tour.
    const still = matchMedia("(prefers-reduced-motion: reduce)");
    const turn = () => {
      const on = asked || seen.busy;
      now.setAttribute("aria-busy", String(on));
      if (on) now.classList.add("tourne"); else if (still.matches) now.classList.remove("tourne");
      if (on) progress.run(asked ? 0 : seen.elapsed, seen.took); else progress.end();
    };
    now.addEventListener("animationiteration", () => { if (now.getAttribute("aria-busy") !== "true") now.classList.remove("tourne"); });
    const key = (kind, cls, label) => h("span", {}, h("i", { class: kind + " " + cls }), label), group = (title, ...keys) => h("div", { class: "legende" }, h("strong", {}, title), keys);
    const el = h("div", { class: "sousplan" },
      h("div", { class: "legendes" },
        group(_("Case : l'adresse"), key("case", "fixe", _("bail fixe, utilisé")), key("case", "reserve", _("bail fixe, pas utilisé en ce moment")), key("case", "dynamique", _("bail dynamique")),
          key("case", "plage", _("libre, dans la plage automatique")), key("case", "connu", _("connue, sans bail DHCP"))),
        group(_("Barrette : la machine"), key("point", "up", _("en ligne")), key("point", "lost", _("hors ligne depuis moins de 10 min")), key("point", "down", _("hors ligne depuis plus longtemps"))),
        group(_("Case rouge : une panne sur ce que vous surveillez"), key("case", "port-ferme", _("la machine est en ligne, mais un port est fermé ou sans réponse")), key("case", "hors-ligne", _("la machine entière est hors ligne")))),
      h("div", { class: "presence" }, text, select, now));
    el.draw = () => {
      el.hidden = !net.views.length;
      if (document.activeElement !== select) select.value = String(seen.interval);
      const age = seen.now - seen.last;
      text.textContent = seen.error || (seen.last ? _("Vérifié il y a {0}", age < 60 ? `${Math.max(0, Math.round(age))} s` : duration(age)) : _("Pas encore vérifié"));
      text.classList.toggle("avert", !!seen.error);
      turn();
      // Un passage dure quelques secondes : on relit plus vite pour en montrer la fin.
      clearTimeout(soon);
      if (seen.busy && !asked) soon = setTimeout(() => { if (el.isConnected) pulse().catch(() => {}); }, 1000);
    };
    return el;
  }

  /** Ce qu'on sait d'une adresse, au curseur, quand on reste une demi-seconde sur sa case. Au clavier, dès qu'on y arrive. */
  function hint() {
    const WAIT = 500, box = h("div", { class: "bulle", role: "tooltip", hidden: true });
    let ip = null, timer = null, at = null;
    const place = () => {
      const w = box.offsetWidth, tall = box.offsetHeight;
      box.style.left = Math.max(8, Math.min(at.x + 14, innerWidth - w - 8)) + "px";
      box.style.top = (at.y + 20 + tall > innerHeight - 8 ? Math.max(8, at.y - tall - 12) : at.y + 20) + "px";
    };
    const fill = () => {
      const [name, text] = about.get(ip) || [];
      if (text === undefined) return hide();
      const open = portsText(seen.ports[ip] || []);
      box.replaceChildren(h("p", {}, h("strong", { class: "num" }, ip), name && h("span", {}, name)), h("p", {}, text),
        h("p", {}, seen.hosts[ip] && hostPoint(ip, "devant"), hostText(ip)), ...(open ? [h("p", {}, _("Ports surveillés : {0}.", open))] : []));
    };
    const show = () => { box.hidden = false; fill(); if (!box.hidden) place(); };
    const hide = () => { clearTimeout(timer); ip = null; box.hidden = true; };
    const over = (e) => { const c = e.target.closest(".plan .case"); return c ? c.dataset.ip : null; };
    map.addEventListener("pointermove", (e) => {
      if (e.pointerType === "touch") return;
      const next = over(e);
      if (next !== ip) { hide(); ip = next; if (ip) timer = setTimeout(show, WAIT); }
      at = { x: e.clientX, y: e.clientY };
      if (!box.hidden) place();
    });
    map.addEventListener("pointerleave", hide);
    map.addEventListener("pointerdown", hide);
    map.addEventListener("focusin", (e) => {
      if (!e.target.matches(".plan .case:focus-visible")) return;
      const r = e.target.getBoundingClientRect();
      hide(); ip = over(e); at = { x: r.left - 14, y: r.bottom - 12 }; show();
    });
    map.addEventListener("focusout", hide);
    map.addEventListener("keydown", (e) => { if (["Escape", "Enter", " "].includes(e.key)) hide(); });
    addEventListener("scroll", hide, { passive: true });
    document.body.append(box);
    return { draw: () => { if (!box.hidden) fill(); }, stop: () => { hide(); box.remove(); removeEventListener("scroll", hide); } };
  }

  // Plan d'adressage : une case par adresse, la couleur dit qui l'occupe.
  function drawMap() {
    about.clear();
    if (!net.views.length) {
      map.replaceChildren(h("div", { class: "cadre vide" }, h("p", {}, _("Aucune plage DHCP n'est configurée : dnsmasq n'attribue pas d'adresses.")),
        h("p", {}, h("a", { class: "btn", href: "#reglages" }, _("Définir une plage")), " ", h("button", { class: "btn ecrit", onclick: () => scopeForm().catch(showError) }, _("Choisir les adresses à afficher")))), h("br"));
      return;
    }
    const label = (a) => [24, 16, 8, 0].map((s) => Math.floor(a / 2 ** s) % 256).join(".");
    const pools = net.networks.flatMap((n) => n.pools).map((p) => p.map(ipNum));
    // Un plan montre 256 adresses au plus : un réseau plus grand en demande plusieurs.
    const blocks = [];
    for (const v of net.views) {
      const from = ipNum(v.first), to = ipNum(v.last);
      for (let a = from - (from % 256); a <= to && blocks.length < 64; a += 256) {
        const first = Math.max(a, from), last = Math.min(a + 255, to), whole = last - first === 255;
        blocks.push({ a, first, last, id: `${first}-${last}`, edges: v.edges, title: whole ? `${label(a)}/24` : from === first && to === last ? v.label.replace("-", " – ") : `${label(first)} – ${label(last)}` });
      }
    }
    if (!blocks.some((b) => b.id === block)) {
      // On ouvre sur le bloc qui contient la plage dynamique.
      block = (pools[0] && blocks.find((b) => pools[0][0] >= b.first && pools[0][0] <= b.last) || blocks[0]).id;
    }
    const { a: origin, first, last, edges, title } = blocks.find((b) => b.id === block);
    const byIp = new Map();
    for (const d of net.devices) if (d.ip && !d.ip.includes(":") && !d.gone) byIp.set(d.ip, d);
    // Un appareil dont on vient de fixer l'adresse occupe encore l'ancienne jusqu'au renouvellement.
    for (const d of net.devices) if (d.lease && !byIp.has(d.lease.ip)) byIp.set(d.lease.ip, d);

    const cells = [];
    // La première adresse utilisable est en haut à gauche ; l'adresse du réseau et celle de diffusion n'ont pas de case.
    let top = first, end = last;
    while (top < end && edges.includes(label(top))) top++;
    while (end > top && edges.includes(label(end))) end--;
    for (let i = top - origin; i <= end - origin; i++) {
      const num = origin + i, ip = label(num), d = byIp.get(ip), names = net.dns[ip] || [];
      const pool = pools.some((p) => num >= p[0] && num <= p[1]);
      let cls = "", text, who = "";
      if (edges.includes(ip)) cls = "bord";
      else if (d && d.ip !== ip) { cls = "dynamique"; who = d.name || d.macs[0]; text = _("utilise encore cette adresse, passera sur {0}", d.ip); }
      else if (d && d.kind === "hors DHCP") { cls = "connu"; who = d.name || d.macs[0]; text = _("sans bail DHCP"); }
      else if (d && d.reservation) { cls = d.lease && d.lease.ip === ip ? "fixe" : "reserve"; who = d.name || d.macs[0]; text = cls === "fixe" ? _("bail fixe, utilisé") : _("bail fixe, pas utilisé en ce moment"); }
      else if (d) { cls = "dynamique"; who = d.name || d.macs[0]; text = _("bail dynamique"); }
      else if (net.own.includes(ip)) { cls = "connu"; text = _("ce serveur"); }
      else if (net.gateway === ip) { cls = "connu"; text = _("passerelle"); }
      else if (names.length) { cls = "connu"; who = names.join(", "); text = _("déclaré dans le DNS"); }
      else if (pool) { cls = "plage"; text = _("libre, dans la plage automatique"); }
      else text = _("libre");
      if (d && d.new.length) text += _(", nouvel appareil");
      if (d && d.ip === ip && d.reservation && d.reservation.pending) cls += " attente";
      if (cls !== "bord") about.set(ip, [who, text]);
      const cell = h("button", { class: "case " + cls, tabindex: "-1", "aria-label": [ip, who, text].filter(Boolean).join(", "), "data-ip": ip,
        onclick: () => {
          if (d || names.length || !canEdit() || net.own.includes(ip) || net.gateway === ip) openSheet(ip);
          else reservationForm(net, { ip });
        }, oncontextmenu: (e) => addressMenu(e, ip) }, String(i), cls !== "bord" && hostPoint(ip));
      cells.push(cell);
    }
    const grid = h("div", { class: "plan", role: "group", "aria-label": _("Plan d'adressage {0}", title) }, cells);
    // Une seule tabulation entre dans la grille, puis les flèches se déplacent de case en case.
    const visible = cells.filter((c) => !c.classList.contains("bord"));
    if (visible[0]) visible[0].tabIndex = 0;
    grid.addEventListener("keydown", (e) => {
      const width = getComputedStyle(grid).gridTemplateColumns.split(" ").length;
      const step = { ArrowRight: 1, ArrowLeft: -1, ArrowDown: width, ArrowUp: -width }[e.key];
      const at = cells.indexOf(document.activeElement);
      const to = cells[at + step];
      if (!step || !to || to.classList.contains("bord")) return;
      e.preventDefault();
      cells[at].tabIndex = -1; to.tabIndex = 0; to.focus();
    });
    map.replaceChildren(
      ...(blocks.length > 1 ? [h("div", { class: "blocs" }, blocks.map((b) => h("button", { class: b.id === block ? "btn fort" : "btn", "data-from": String(b.first), "data-to": String(b.last), onclick: () => { block = b.id; drawMap(); refreshLive(); } }, b.title)))] : []),
      grid);
  }

  function drawTable() {
    const q = search.value.trim().toLowerCase();
    const rows = net.devices.filter((d) => KINDS[filter](d) &&
      (!q || [d.ip, d.name, ...d.names, ...d.services, ...d.macs, d.reservation && d.reservation.note, ...(d.reservation ? d.reservation.sets : [])].some((x) => x && x.toLowerCase().includes(q))));
    const val = { ip: (d) => (d.ip.includes(":") || !d.ip ? Infinity : ipNum(d.ip)), name: (d) => d.name || "\uffff", mac: (d) => d.macs[0] || "",
      lease: (d) => (d.lease ? d.lease.expires || Infinity : -1) }[sort.key];
    rows.sort((a, b) => sort.dir * (val(a) > val(b) ? 1 : val(a) < val(b) ? -1 : 0));
    if (!rows.length) {
      table.replaceChildren(h("p", { class: "vide" }, q || filter !== "tous" ? _("Aucun appareil ne correspond.") : _("Aucun bail pour l'instant. Les appareils apparaîtront ici dès qu'ils demanderont une adresse.")));
      return;
    }
    table.replaceChildren(h("table", {}, sortable([["ip", _("Adresse")], ["name", _("Nom")], ["mac", "MAC"], ["lease", _("Bail")], [null, ""]], sort, drawTable),
      h("tbody", {}, rows.map(row))));
    refreshLive();
  }

  function row(d) {
    const r = d.reservation, l = d.lease;
    const p = seen.hosts[d.ip], here = p && p.state === "up" && d.kind !== "parti";
    const left = l ? (l.expires ? _("expire dans {0}", duration(l.expires - Date.now() / 1000)) : _("sans expiration"))
      : d.seen && (here ? _("adresse non attribuée par dnsmasq") : _("vu il y a {0}", duration(seen.now - d.seen)));
    const extra = [...(r ? r.sets : []), r && r.note].filter(Boolean).join(", ");
    const open = d.ip && !d.ip.includes(":") && !d.gone;
    const more = h("button", { class: "btn plus", title: _("Actions"), "aria-label": _("Actions pour {0}", d.name || d.ip || d.macs[0]), onclick: (e) => {
      const box = e.currentTarget.getBoundingClientRect();
      deviceMenu(d, box.left, box.bottom);
    } }, "⋯");
    const ack = d.new.length > 0 && h("button", { class: "lien", onclick: () => known(ack, d.new) }, _("Je le connais"));
    return h("tr", { "data-ip": d.ip, onmouseenter: () => point(d.ip, true), onmouseleave: () => point(d.ip, false),
      oncontextmenu: (e) => { e.preventDefault(); deviceMenu(d, e.clientX, e.clientY); } },
      h("td", { class: "ip" }, d.ip && !d.ip.includes(":") && d.kind !== "parti" && hostPoint(d.lease ? d.lease.ip : d.ip),
        open ? h("button", { class: "lien adresse", onclick: () => openSheet(d.ip) }, d.ip) : d.ip || h("span", { class: "domaine" }, _("automatique"))),
      h("td", {}, d.name || h("span", { class: "faible" }, _("sans nom")), r && r.pending && h("span", { class: "marque attente" }, _("en attente")),
        d.new.length > 0 && h("span", { class: "marque nouveau" }, _("nouveau")),
        d.names.length > 0 && h("span", { class: "sous" }, _("DNS : {0}", d.names.join(", "))),
        d.services.length > 0 && h("span", { class: "sous" }, d.services.length > 1 ? _("Services : {0}", d.services.join(", ")) : _("Service : {0}", d.services[0])),
        extra && h("span", { class: "sous" }, extra),
        open && h("span", { class: "panne", hidden: true }, icon("triangle-alert"), alive("span", "", d.ip, 0, "fault")),
        d.warn.map((w) => h("span", { class: "avert" }, w))),
      h("td", {}, h("span", { class: "mono" }, d.macs.join(", ")), d.random && h("span", { class: "sous",
        title: _("Générée par un logiciel et non par un fabricant : téléphone en « adresse privée », machine virtuelle ou conteneur.") }, _("MAC aléatoire"))),
      h("td", {}, h("span", { class: "marque m-" + d.kind }, KIND_TEXT[d.kind]), " ",
        h("span", { class: "faible petit" }, left || _("pas de bail en cours"))),
      h("td", { class: "actions" }, ack, net.ssh[d.ip] && !d.gone && h("button", { class: "lien", title: _("Terminal SSH sur {0}", net.ssh[d.ip]), onclick: () => openShell(net.ssh[d.ip]) }, "SSH"),
        r ? h("button", { class: "lien", onclick: () => reservationForm(net, { reservation: r }) }, _("Modifier"))
          : d.macs.length > 0 && h("button", { class: "lien", onclick: () => fixAddress(net, d) }, _("Fixer l'adresse")),
        d.forget && h("button", { class: "lien danger", onclick: () => (d.gone ? forgetDevice(d) : forgetAddress(d.ip)) }, _("Supprimer")), more));
  }

  /** Les lignes sans adresse (bail fixe en attente d'un appareil, visiteur reparti) n'ont pas de fiche. */
  function deviceMenu(d, x, y) {
    if (d.ip && !d.ip.includes(":") && !d.gone) return addressMenu(x, y, d.ip);
    openMenu(x, y, [d.name || _("sans nom"), d.macs.join(", ")], deviceActions(net, d));
  }

  function point(ip, on) {
    const c = ip && map.querySelector(`[data-ip="${CSS.escape(ip)}"]`);
    if (c) c.classList.toggle("vise", on);
  }
}

/** Adresses affichées dans le plan et vérifiées : des plages « de… à… », sans lien avec ce que le DHCP distribue. */
async function scopeForm() {
  const now = await api("presence/scope");
  let rows = now.now.map((r) => ({ ...r }));
  const box = h("div", {}), total = h("p", { class: "petit faible", "aria-live": "polite" });
  const isIp = (x) => /^\d{1,3}(\.\d{1,3}){3}$/.test(x) && x.split(".").every((n) => n < 256);
  // « 99 » suffit comme dernière adresse : le début est celui de la première.
  const tidy = (r) => { const first = r.first.trim(), last = r.last.trim(); return { first, last: /^\.?\d{1,3}$/.test(last) && isIp(first) ? first.replace(/\d+$/, last.replace(".", "")) : last }; };
  const size = (r) => { const { first, last } = tidy(r); return isIp(first) && isIp(last) ? Math.max(0, ipNum(last) - ipNum(first) + 1) : 0; };
  const count = () => { const n = rows.reduce((sum, r) => sum + size(r), 0); total.textContent = several(n, _("{0} adresse, {1} au maximum."), _("{0} adresses, {1} au maximum."), now.most); };
  const input = (r, key, label) => h("input", { value: r[key], "aria-label": label, placeholder: key === "first" ? "192.168.1.1" : "192.168.1.254", autocomplete: "off", inputmode: "decimal",
    oninput: (e) => { r[key] = e.target.value; count(); }, onchange: (e) => { Object.assign(r, tidy(r)); e.target.value = r[key]; } });
  const draw = () => {
    box.replaceChildren(...rows.map((r, i) => h("div", { class: "ligne plage-ip" }, h("span", {}, _("De")), input(r, "first", _("Première adresse")), h("span", {}, _("à")), input(r, "last", _("Dernière adresse")),
      h("button", { class: "lien danger", type: "button", onclick: () => { rows.splice(i, 1); draw(); } }, _("Retirer")))));
    count();
  };
  // Un choix tout prêt remplace ce qu'il recouvre : passer du réseau entier à une partie se fait en un clic.
  const put = (r) => { rows = rows.filter((x) => size(x) && (ipNum(x.last) < ipNum(r.first) || ipNum(x.first) > ipNum(r.last))); rows.push({ first: r.first, last: r.last }); draw(); };
  const tail = (ip) => "." + ip.split(".").pop();
  const ready = (text, r) => h("button", { class: "lien", type: "button", onclick: () => put(r) }, text);
  draw();
  formDialog({ title: _("Adresses du plan"), action: _("Enregistrer"), body: [
    h("p", {}, _("Le plan montre ces adresses, et HomeNetwork vérifie qui y est en ligne. C'est indépendant du DHCP : les plages qu'il distribue ne changent pas.")),
    box, total, h("div", { class: "prets" }, h("span", { class: "petit faible" }, _("Choisir d'un clic")),
      now.whole.map((n) => ready(_("Tout le réseau {0}{1}", n.cidr, n.card ? ` (${n.card})` : ""), n)),
      now.pools.map((p) => ready(_("Seulement la plage DHCP, {0} à {1}", p.first, tail(p.last)), p)),
      h("button", { class: "lien", type: "button", onclick: () => { rows.push({ first: "", last: "" }); draw(); box.lastChild.querySelector("input").focus(); } }, _("Ajouter une autre plage")))],
  save: async () => {
    const scope = rows.map(tidy).filter((r) => r.first || r.last).map((r) => (r.first.includes("/") ? r.first : `${r.first}-${r.last || r.first}`));
    if (!scope.length) throw new Error(_("Indiquez au moins une plage d'adresses."));
    await api("presence/scope", { scope });
    await reload();
    toast(_("Adresses du plan enregistrées."));
  } });
}

// ---------------------------------------------------------------- fiche d'une adresse : DHCP, DNS et reverse proxy

const fixAddress = (net, d) => reservationForm(net, { mac: d.macs[0], ip: d.gone ? "" : d.ip,
  name: d.name === "passerelle" ? "" : d.name.split(/[.,]/)[0] });

function dropLease(d) {
  confirmDialog({ title: _("Supprimer le bail de {0} ?", d.name || d.lease.ip), action: _("Supprimer le bail"), working: _("Suppression…"),
    text: _("dnsmasq oublie que {0} est prise et redémarre (environ une seconde). L'appareil, lui, garde cette adresse ", d.lease.ip) +
      _("jusqu'à son prochain renouvellement ou sa reconnexion au réseau."),
    run: async () => { await api("leases/delete", { ips: [d.lease.ip] }); toast(_("Bail de {0} supprimé.", d.lease.ip)); await reload(); } });
}

/** Un appareil déjà reparti, sans adresse à libérer. */
function forgetDevice(d) {
  confirmDialog({ title: _("Oublier {0} ?", d.name || d.macs[0]), action: _("Oublier"), working: "…", text: _("Cet appareil n'est plus sur le réseau. S'il revient, il sera signalé comme nouveau."),
    run: async () => { await api("devices/forget", { macs: d.macs }); toast(_("Appareil oublié.")); await reload(); } });
}

let forgetting = false;
/** Supprime une adresse où rien ne répond. Le serveur dit ce qu'il en reste : une machine au carnet, des noms DNS, des services publiés. */
async function forgetAddress(ip) {
  if (forgetting) return;                  // un double clic n'ouvre pas deux fois la question
  forgetting = true;
  let a;
  try { a = await api("address/" + ip); } catch (e) { return showError(e); } finally { forgetting = false; }
  if (!a.leftovers) return showError(new Error(_("{0} sert encore, ou répond de nouveau. Rechargez la page.", ip)));
  show(a.presence);
  const { device, names, services, kept } = a.leftovers, ports = a.presence.ports[ip] || [], many = services.length > 1;
  const short = (list) => list.map((n) => shortName(n, a.net.domain)).join(", "), called = services.map((v) => v.short).join(", ");
  const npm = services.some((v) => v.npm), direct = services.some((v) => v.direct), alone = !device && !names.length;        // plus que des services : les retirer est tout l'objet de la question
  const options = [device && names.length && ["names", { label: _("Retirer aussi du DNS : {0}", short(names.map((r) => r.name))), hint: _("À appliquer ensuite, comme toute modification de dnsmasq."), checked: true }],
    ports.length && ["ports", { label: _("Ne plus surveiller ses ports : {0}", ports.map((p) => p.port).join(", ")), checked: true }],
    !alone && services.length && ["services", { label: many ? _("Retirer aussi les services {0}", called) : _("Retirer aussi le service {0}", called), checked: false,
      hint: `${npm ? _("Du DNS et de NPM. Dans NPM, c'est immédiat et sans retour en arrière.") : _("Du DNS, à appliquer ensuite.")}${direct ? _(" Sinon, l'adresse reste affichée.") : ""}` }]].filter(Boolean);
  confirmDialog({ title: _("Supprimer {0} ?", ip), action: _("Supprimer"), working: "…", options: options.map(([, o]) => o),
    text: [device ? _("Cette machine n'a ni bail ni réservation ({0}).", hostText(ip)) + " " + (direct || kept.length ? _("HomeNetwork l'oublie.") : _("HomeNetwork l'oublie, et son adresse redevient libre.")) + " " + _("Si elle répond de nouveau, elle sera signalée comme un nouvel appareil.")
      : _("Rien ne répond à cette adresse, qui n'a ni bail ni réservation."),
    !device && names.length && _("Elle est connue par le DNS : {0}.", short(names.map((r) => r.name))) + " " + (names.length > 1 ? _("Ces noms seront retirés quand vous appliquerez les modifications.") : _("Ce nom sera retiré quand vous appliquerez les modifications.")),
    alone && (many ? _("Les services {0}, qui y mènent, partent avec elle. Leurs noms DNS disparaîtront quand vous appliquerez les modifications.", called) : _("Le service {0}, qui y mène, part avec elle. Ses noms DNS disparaîtront quand vous appliquerez les modifications.", called)),
    alone && npm && (many ? _("Leurs hôtes dans NPM sont supprimés tout de suite, sans retour en arrière.") : _("Son hôte dans NPM est supprimé tout de suite, sans retour en arrière.")),
    kept.length > 0 && _("Reste dans le DNS : {0}, qui sert encore ailleurs.", short(kept))].filter(Boolean).join(" "),
    run: async (...checked) => {
      const want = (key) => { const i = options.findIndex(([k]) => k === key); return i >= 0 && checked[i]; };
      await api("address/forget", { ip, names: !device || want("names") ? names.map((r) => r.name) : [], services: alone || want("services") ? services.map((v) => v.name) : [], ports: want("ports") });
      toast(_("{0} supprimée.", ip));
      await reload();
    } });
}
function dropReservation(d) {
  confirmDialog({ title: _("Retirer le bail fixe de {0} ?", d.name || d.ip), action: _("Retirer"), working: "…",
    text: _("L'appareil recevra une adresse de la plage automatique à son prochain renouvellement, une fois la modification appliquée."),
    run: async () => { await api("reservations/delete", { ids: [d.reservation.id] }); await reload(); } });
}

/** Actions sur la machine elle-même, en deux groupes : DHCP, puis divers. */
function deviceActions(net, d) {
  const edit = canEdit();
  return [edit ? [
    d.reservation ? { label: _("Modifier le bail fixe"), run: () => reservationForm(net, { reservation: d.reservation }) }
      : d.macs.length && { label: _("Fixer l'adresse"), run: () => fixAddress(net, d) },
    d.lease && { label: _("Supprimer le bail"), danger: true, run: () => dropLease(d) },
    d.reservation && { label: _("Retirer le bail fixe"), danger: true, run: () => dropReservation(d) },
    d.forget && { label: _("Supprimer cette entrée"), danger: true, run: () => (d.gone ? forgetDevice(d) : forgetAddress(d.ip)) }] : [], [
    edit && d.new.length && { label: _("Je connais cet appareil"), run: () => known(h("button"), d.new) },
    d.macs.length && { label: _("Copier l'adresse MAC"), run: () => copy(d.macs[0]) }]];
}

const canPublish = (data) => data.domain && data.proxies.some((p) => p.ip);

/** Menu d'une adresse. Appelé par un clic droit (événement) ou à une position donnée. */
const openShell = (host) => window.open("/terminal#" + encodeURIComponent(host), "_blank");

const plainInput = (value, more) => h("input", { value, autocomplete: "off", autocapitalize: "none", spellcheck: "false", ...more });

/** Champs d'un identifiant. « k » : identifiant existant. values() renvoie ce qu'il faut envoyer. */
function loginFields(k, keys = []) {
  const user = plainInput(k ? k.user : "root"), name = plainInput(k ? k.name : "", { placeholder: _("Par exemple : Tous les LXC") });
  const pass = h("input", { type: "password", autocomplete: "new-password", placeholder: k && k.saved ? _("Enregistré, laissez vide pour le garder") : "" }), erase = h("input", { type: "checkbox" });
  const key = h("select", {}, h("option", { value: "" }, _("Aucune")), keys.map((x) => h("option", { value: x.id, selected: !!k && k.key === x.id }, x.name)));
  return { user, rows: [field(_("Nom (facultatif)"), name, _("Pour s'y retrouver quand il y en a plusieurs.")), field(_("Compte"), user),
    keys.length > 0 && field(_("Clé SSH (facultatif)"), key, _("Elle doit être installée sur la machine pour ce compte. Le mot de passe devient alors inutile.")),
    field(_("Mot de passe (facultatif)"), pass, k && k.saved ? _("Gardé sur ce serveur, jamais réaffiché.") : _("Gardé sur ce serveur, lisible par root seulement, jamais réaffiché. Laissez vide pour le saisir à chaque connexion.")),
    k && k.saved && h("label", { class: "coche" }, erase, h("span", {}, _("Effacer le mot de passe enregistré"), h("small", { class: "faible" }, _("Il sera demandé dans le terminal."))))].filter(Boolean),
  values: () => ({ name: name.value, user: user.value, key: key.value, password: pass.value ? pass.value : k && k.saved && !erase.checked ? undefined : "" }) };
}

const loginText = (k) => `${k.name}${k.name.toLowerCase() === k.user.toLowerCase() ? "" : _(", compte {0}", k.user)}${k.key ? _(", par clé") : k.saved ? "" : _(", mot de passe demandé")}`;

/** Choix d'un identifiant existant, ou saisie d'un nouveau dans le même formulaire. */
function loginPicker(logins, chosen, keys) {
  const list = h("select", {}, logins.map((k) => h("option", { value: k.id, selected: k.id === chosen }, loginText(k))), h("option", { value: "new" }, _("Nouvel identifiant…")));
  const fresh = loginFields(null, keys), box = h("div", { class: "saisies" }, fresh.rows), sync = () => { box.hidden = list.value !== "new"; };
  list.addEventListener("change", sync);
  sync();
  return { rows: [logins.length > 0 && field(_("Identifiant"), list), box], values: () => ({ login: list.value, ...(list.value === "new" ? fresh.values() : {}) }) };
}

/** Connexion SSH d'une machine. « x » : connexion existante, sinon « ssh » propose les noms qui mènent à elle. */
function sshForm(ssh, x) {
  const names = [...new Set([x && x.host, ssh.suggested, ...ssh.names].filter(Boolean))];
  const host = h("select", {}, names.map((n) => h("option", { value: n }, n))), port = plainInput(x ? x.port : 22, { inputmode: "numeric" }), login = loginPicker(ssh.logins, x && x.login, ssh.keys);
  formDialog({ title: x ? _("Connexion SSH à {0}", x.host) : _("Ajouter une connexion SSH"), action: _("Enregistrer"), body: [
    field(_("Se connecter à"), host, _("De préférence le nom en .ip : le nom du service, lui, mène au reverse proxy.")), ...login.rows, field(_("Port"), port)],
    save: async () => {
      await api("ssh/save", { host: host.value, old: x ? x.host : "", port: port.value, ...login.values() });
      toast(_("Connexion SSH enregistrée."));
      await reload();
    } });
}

function dropShell(x) {
  confirmDialog({ title: _("Oublier la connexion SSH à {0} ?", x.host), action: _("Oublier"), working: "…", text: _("Rien ne change sur la machine, et l'identifiant « {0} » reste enregistré.", x.name),
    run: async () => { await api("ssh/delete", { host: x.host }); toast(_("Connexion SSH oubliée.")); await reload(); } });
}

async function addressMenu(x, y, ip) {
  if (x instanceof Event) { x.preventDefault(); ip = y; [x, y] = [x.clientX, x.clientY]; }
  let a;
  try { a = await api("address/" + ip); } catch (e) { return showError(e); }
  const d = a.device, edit = canEdit(), free = !d && !a.own && !a.router;
  const [dhcp, misc] = d ? deviceActions(a.net, d) : [[edit && free && { label: _("Réserver cette adresse"), run: () => reservationForm(a.net, { ip }) },
    a.leftovers && { label: _("Supprimer cette entrée"), danger: true, run: () => forgetAddress(ip) }], []];
  const mine = a.records.filter((r) => !r.readonly).slice(0, 4), here = a.net.proxies.filter((p) => p.ip === ip);
  openMenu(x, y, [ip, d ? d.name || d.macs[0] : a.own ? _("ce serveur") : a.router ? _("passerelle") : _("libre")], [
    [{ label: _("Ouvrir la fiche"), run: () => openSheet(ip) }], dhcp,
    edit ? [{ label: _("Ajouter un nom DNS"), run: () => recordForm(a.net, { fields: { ip } }) },
      ...mine.map((r) => ({ label: _("Modifier le nom {0}", shortName(r.name, a.net.domain)), run: () => recordForm(a.net, { record: r }) }))] : [],
    edit && canPublish(a.net) ? [{ label: _("Publier un service (reverse proxy)"), run: () => serviceForm(a.net, { ip }) },
      ...a.services.slice(0, 4).map((v) => ({ label: _("Modifier le service {0}", v.short), run: () => serviceForm(a.net, { service: v }) }))] : [],
    edit ? here.map((p) => ({ label: _("Paramètres du reverse proxy {0}", p.label), run: () => proxyForm(a.net, p) })) : [],
    a.ssh && !a.router ? a.ssh.list.length ? a.ssh.list.map((x) => ({ label: _("Terminal SSH {0}@{1}", x.user, shortName(x.host, a.net.domain)), run: () => openShell(x.host) }))
      : [{ label: _("Ajouter une connexion SSH"), run: () => sshForm(a.ssh) }] : [],
    [...misc, { label: _("Copier l'adresse IP"), run: () => copy(ip) }],
    ...(ip.includes(":") ? [] : portItems(ip, a.presence.ports[ip] || [], a))]);
}

// ---------------------------------------------------------------- notifications

/** Une cloche qu'on allume ou qu'on éteint. `set` enregistre ; en cas d'échec, elle revient comme avant. */
function bell(on, label, set, props = {}) {
  const b = h("button", { type: "button", ...props, class: "cloche " + (props.class || ""), onclick: async () => {
    if (b.disabled) return;
    const to = b.getAttribute("aria-pressed") !== "true";
    b.disabled = true;
    try { await set(to); b.turn(to); } catch (e) { closeMenu(); showError(e); }
    b.disabled = false;
    b.focus();
  } });
  b.turn = (v) => { b.setAttribute("aria-pressed", String(v)); b.title = v ? _("{0} : notifications activées", label) : _("{0} : sans notification", label); b.setAttribute("aria-label", _("Me prévenir pour {0}", label)); b.replaceChildren(icon(v ? "bell-ring" : "bell-off")); };
  b.turn(on);
  return b;
}

const WAITS = [0, 2, 5, 10, 15, 30, 60, 180, 720];       // minutes ; le serveur accepte tout nombre jusqu'à un jour
const waitSpan = (m) => (!m ? _("tout de suite") : m % 60 ? duration(m * 60) : _("{0} h", m / 60));
const waitText = (m) => (m ? _("après {0}", waitSpan(m)) : waitSpan(m));
const waitOptions = (m) => [...new Set([...WAITS, m])].filter((x) => x !== undefined).sort((a, b) => a - b).map((x) => h("option", { value: String(x), selected: x === m }, x ? waitText(x) : _("dès que la panne est confirmée")));

/** L'horloge à côté d'une cloche : au bout de combien de temps prévenir. `a.waits` porte tous les délais ; sans le sien, un port suit sa machine (`up`), puis le réglage commun. */
function delay(a, key, up, data, label, props = {}) {
  const text = h("span", {}), box = h("select", { "aria-label": _("Délai avant l'alerte pour {0}", label), onchange: async () => {
    try { a.waits = (await api("alerts/wait", { ...data, minutes: box.value === "" ? null : +box.value })).waits; } catch (e) { closeMenu(); showError(e); }
    document.querySelectorAll(".delai").forEach((x) => x.draw());
  } });
  const el = h("span", { ...props, class: "delai " + (props.class || "") }, icon("clock"), text, box);
  el.draw = () => {
    const own = a.waits[key], near = up && up in a.waits, rest = near ? a.waits[up] : a.waits[""] || 0;
    box.replaceChildren(h("option", { value: "", selected: own === undefined }, near ? _("Comme la machine ({0})", waitText(rest)) : _("Réglage commun ({0})", waitText(rest))), ...waitOptions(own));
    if (own === undefined) box.value = "";
    text.textContent = own === undefined ? "" : own ? waitSpan(own) : "0\u00a0min";
    el.classList.toggle("propre", own !== undefined);
    el.title = _("Alerte pour {0} : {1}", label, waitText(own === undefined ? rest : own));
  };
  el.draw();
  return el;
}

/** La cloche et l'horloge d'une machine (port 0) ou d'un de ses ports, d'après la réponse de /api/address. */
function ringer(ip, a, port, label, props) {
  const mine = port ? a.bell.ports.includes(port) : a.bell.machine, key = "machine:" + ip;
  const turn = async (on) => { const x = await api("alerts/bell", { ip, port, on }); Object.assign(a.bell, x.bell || { machine: false, ports: [] }); };
  return [bell(mine, label, turn, props), port ? delay(a, `port:${ip}:${port}`, key, { ip, port }, label) : delay(a, key, "", { ip }, label, { class: (a.presence.ports[ip] || []).length ? "toujours" : "" })];
}

const CHANNEL_ICON = { ntfy: "send", mail: "mail", webhook: "webhook" };
const CHANNEL_ABOUT = { ntfy: () => _("Une notification sur le téléphone, par votre propre serveur."), mail: () => _("Par le serveur d'envoi de votre fournisseur, ou le vôtre."), webhook: () => _("Pour n8n ou un autre outil, qui en fait ce que vous voulez.") };

/** Page Notifications, dans l'ordre où l'on se pose les questions : par où, pour quoi, et pour quelles machines. Tout s'enregistre au clic. */
async function pageNotify(root, page) {
  const where = h("div", { class: "canaux" }), what = h("div", {}), when = h("div", {}), who = h("div", {});
  let a;
  const ready = () => Object.keys(CHANNEL_TITLE).map((id) => [id, a.channels[id]]).filter(([, c]) => c.set);
  const post = async (path, data) => { Object.assign(a, await api("alerts/" + path, data)); drawWhere(); };
  root.append(h("div", { class: "entete" }, h("div", {}, h("h1", {}, _("Notifications")), h("p", {}, _("Choisissez par où vous prévenir, pour quoi, et pour quelles machines. Chaque changement s'enregistre aussitôt.")))),
    h("section", { class: "suite premier" }, h("h2", {}, _("Par où")), where),
    h("section", { class: "suite" }, h("h2", {}, _("Pour quoi")), what),
    h("section", { class: "suite" }, h("h2", {}, _("Au bout de combien de temps")), when),
    h("section", { class: "suite" }, h("h2", {}, _("Pour quelles machines")), who));

  function setup(id) {
    const f = alertFields(a, id);
    formDialog({ title: CHANNEL_TITLE[id](), action: _("Enregistrer"), body: f.nodes, save: async () => { await f.save(); toast(_("Notifications enregistrées.")); await page.refresh(); } });
  }

  function drawWhere() {
    where.replaceChildren(...Object.entries(CHANNEL_TITLE).map(([id, title]) => {
      const c = a.channels[id];
      const power = c.set && h("input", { type: "checkbox", class: "levier", role: "switch", checked: c.on, "aria-label": _("Envoyer par {0}", title()), onchange: async () => {
        try { await post("channel", { channel: id, on: power.checked }); drawWhat(); } catch (e) { power.checked = !power.checked; showError(e); }
      } });
      const state = !c.set ? h("p", { class: "faible" }, CHANNEL_ABOUT[id]()) : !c.on ? h("p", {}, h("span", { class: "marque attente" }, _("coupé")), " ", _("Rien ne part par ce canal. Ses réglages sont gardés."))
        : h("p", {}, c.sent ? _("{0}, dernier envoi le {1}.", c.server, dateTime(c.sent)) : _("{0}, aucun envoi pour l'instant.", c.server));
      return h("section", { class: "maj canal-carte" + (c.set && !c.on ? " coupe" : ""), "data-canal": id }, h("header", {}, h("h3", { icon: CHANNEL_ICON[id] }, title()), power), state,
        c.on && c.error && h("p", { class: "avertissement" }, (c.waiting ? several(c.waiting, _("{0} message attend de partir."), _("{0} messages attendent de partir.")) + " " : "") + c.error),
        h("div", { class: "outils" }, h("button", { class: c.set ? "btn" : "btn fort", onclick: () => setup(id) }, c.set ? _("Modifier") : _("Configurer"))));
    }), ...(a.broken ? [h("p", { class: "erreur" }, a.broken)] : []));
  }

  /** Une ligne par événement, une colonne par canal réglé. */
  function drawWhat() {
    const ways = ready();
    if (!ways.length) { what.replaceChildren(h("p", { class: "vide" }, _("Configurez d'abord un canal ci-dessus : ce tableau vous laissera choisir ce qu'il reçoit."))); return; }
    const cell = (k, [id, c]) => {
      const box = h("input", { type: "checkbox", checked: !a.off[id].includes(k.id), "aria-label": `${k.label}, ${CHANNEL_TITLE[id]()}`, onchange: async () => {
        try { await post("route", { kind: k.id, channel: id, on: box.checked }); } catch (e) { box.checked = !box.checked; showError(e); }
      } });
      return h("td", { class: "croix" + (c.on ? "" : " coupe") }, h("label", {}, box, h("span", {}, CHANNEL_TITLE[id]())));
    };
    what.replaceChildren(h("div", { class: "cadre quoi" }, h("table", {}, h("thead", {}, h("tr", {}, h("th", {}, _("Événement")), ways.map(([id, c]) => h("th", { class: "croix" + (c.on ? "" : " coupe") }, CHANNEL_TITLE[id](), !c.on && h("span", { class: "sous" }, _("coupé")))))),
      a.groups.map((x) => h("tbody", {}, h("tr", { class: "rubrique" }, h("th", { colspan: String(ways.length + 1), scope: "rowgroup" }, x.title)), x.kinds.map((k) => {
        const m = tellMeasure(h("span", { class: "sous mesure", "data-mesure": k.id }), a.measures[k.id]);
        return h("tr", { "data-sorte": k.id }, h("td", {}, k.label, k.hint && h("span", { class: "sous" }, k.hint), m), ways.map((w) => cell(k, w)));
      }))))));
  }

  /** Le délai commun. */
  function drawWhen() {
    const box = h("select", { onchange: async () => {
      try { a.waits = (await api("alerts/wait", { minutes: +box.value })).waits; drawWho(); } catch (e) { showError(e); }
      drawWhen();
    } }, waitOptions(a.waits[""] || 0));
    when.replaceChildren(h("div", { class: "delai-commun" }, field(_("Annoncer une panne"), box,
      _("Chaque test se fait une fois par minute. S'il échoue, un second essai quinze secondes plus tard confirme la panne : le bandeau rouge s'affiche, et l'alerte part. Avec un délai, seule l'alerte attend ; une coupure plus courte n'est pas annoncée, son retour non plus.")),
    h("p", { class: "faible petit" }, _("Vaut pour les machines, les ports, les services, les reverse proxies et les serveurs DNS d'Internet. Un arrêt de dnsmasq est toujours annoncé tout de suite. Pour faire une exception, utilisez l'horloge à côté d'une cloche."))));
  }

  function tellMeasure(el, m) {
    el.hidden = !m;
    if (m) el.replaceChildren(h("i", { class: "point " + (m.ok ? "up" : "ferme") }), _("En ce moment : {0}.", m.text));
    return el;
  }
  const serviceLook = (s) => (!s || s.ok === null || s.ok === undefined ? "" : s.ok ? "up" : "ferme");

  function drawWho() {
    const ring = (data, label, x) => bell(x.on, label, async (v) => { await api("alerts/bell", { ...data, on: v }); x.on = v; });
    const pill = (data, label, x, point) => h("span", { class: "puce" }, point, h("span", {}, label), ring(data, label, x),
      data.service ? delay(a, "tile:" + data.service, "", data, label) : data.port ? delay(a, `port:${data.ip}:${data.port}`, "machine:" + data.ip, data, label) : delay(a, "machine:" + data.ip, "", data, label, { class: x.ports.length ? "toujours" : "" }));
    const other = h("select", { "aria-label": _("Ajouter une machine"), onchange: async () => { try { await api("alerts/bell", { ip: other.value, on: true }); await page.refresh(); } catch (e) { showError(e); } } },
      h("option", { value: "" }, _("Ajouter une machine…")), a.others.map((x) => h("option", { value: x.ip }, x.name)));
    who.replaceChildren(h("p", { class: "faible" }, _("Une cloche allumée vous prévient quand la machine est hors ligne, ou quand le port ou le service ne répond plus, puis quand c'est rétabli. Les mêmes cloches sont dans la fiche d'une adresse et au clic droit sur le plan.")),
      h("div", { class: "cadre machines" }, a.machines.length ? h("table", {}, h("thead", {}, h("tr", {}, h("th", {}, _("Machine")), h("th", {}, _("Ports surveillés")))), h("tbody", {}, a.machines.map((m) => h("tr", { "data-ip": m.ip },
        h("td", {}, pill({ ip: m.ip }, m.name, m, hostPoint(m.ip))),
        h("td", {}, h("div", { class: "puces" }, m.ports.map((p) => pill({ ip: m.ip, port: p.port }, portName(p), p, portPoint(m.ip, p.port))), h("button", { class: "lien", onclick: () => portsForm(m.ip, m.ports.map((p) => p.port), () => page.refresh()).catch(showError) }, m.ports.length ? _("Modifier les ports") : _("Surveiller des ports"))))))))
        : h("p", { class: "vide" }, _("Aucune machine pour l'instant."))),
      ...(a.others.length ? [h("div", { class: "outils" }, other)] : []),
      h("h3", { class: "sous-titre" }, _("Services publiés")),
      a.services.length ? h("div", { class: "puces" }, a.services.map((s) => pill({ service: s.id }, s.title, s, h("i", { class: "point " + serviceLook(s), "data-service": s.id })))) : h("p", { class: "faible" }, _("Aucun service derrière un reverse proxy.")));
  }

  page.refresh = async () => { a = await api("alerts/page"); drawWhere(); drawWhat(); drawWhen(); drawWho(); show(a.presence, new Set(a.machines.map((m) => m.ip))); };
  await page.refresh();
  // Ce qui change sans qu'on y touche : les envois, les mesures, les services. Le reste ne se redessine pas : une liste ouverte se fermerait.
  every(page, 10, async () => {
    const fresh = await api("alerts/page"), moved = JSON.stringify([a.channels, a.broken]) !== JSON.stringify([fresh.channels, fresh.broken]);
    if (moved && !where.contains(document.activeElement)) { a.channels = fresh.channels; a.broken = fresh.broken; drawWhere(); }
    for (const el of what.querySelectorAll("[data-mesure]")) tellMeasure(el, fresh.measures[el.dataset.mesure]);
    for (const el of who.querySelectorAll("[data-service]")) el.className = "point " + serviceLook(fresh.services.find((s) => s.id === el.dataset.service));
  });
}

// ---------------------------------------------------------------- ports surveillés

/** Bas du menu d'une adresse : ses notifications, puis ses ports, un par ligne. Un clic teste le port sans fermer le menu ; la cloche prévient quand il ne répond plus. */
function portItems(ip, list, a) {
  const rings = a.bell;
  const row = (p) => {
    const test = h("button", { role: "menuitem", class: "tester", title: _("Tester ce port maintenant"), onclick: () => again(p.port, [node]) },
      portPoint(ip, p.port), h("span", { class: "service" }, p.name || _("Port")), h("span", { class: "num" }, String(p.port)), alive("span", "resultat", ip, p.port, "port"));
    const node = h("div", { class: "port", "data-port": p.port }, test, rings && ringer(ip, a, p.port, portName(p), { role: "menuitemcheckbox" }), canEdit() && h("button", { role: "menuitem", class: "danger oter", title: _("Ne plus surveiller ce port"), "aria-label": _("Retirer {0}", portName(p)), onclick: async () => {
      try { await savePorts(ip, rows.filter((n) => n.isConnected && n !== node).map((n) => +n.dataset.port)); } catch (e) { closeMenu(); return showError(e); }
      const next = node.nextElementSibling || node.previousElementSibling;
      node.remove();
      if (next) (next.querySelector("button") || next).focus();
    } }, "×"));
    return node;
  };
  let rows = [];
  /** Teste un port, ou tous (port 0). Les lignes concernées se mettent à jour d'elles-mêmes, comme le reste de la page. */
  const again = async (port, nodes) => {
    const marks = nodes.flatMap((n) => [...n.querySelectorAll(".tester [data-host]")]);
    marks.forEach((el) => { el.dataset.busy = "1"; if (el.dataset.say) el.textContent = _("test…"); else el.className = "point essai"; });
    try { const now = await api("ports/test", { ip, port }); marks.forEach((el) => delete el.dataset.busy); show(now); refreshLive(); } catch (e) { closeMenu(); showError(e); }
  };
  rows = list.map(row);
  const all = h("button", { role: "menuitem", onclick: () => again(0, rows.filter((n) => n.isConnected)) }, _("Tester tous les ports"));
  const machine = rings && h("div", { class: "port" }, h("button", { role: "menuitem", class: "tester seul", onclick: () => lamp.click() }, _("Me prévenir si elle est hors ligne")), null);
  const [lamp, clock] = rings ? ringer(ip, a, 0, _("cette machine"), { role: "menuitemcheckbox" }) : [];
  if (machine) machine.append(lamp, clock);
  const notify = rings && !a.own ? [[{ node: h("p", {}, h("span", {}, _("Notifications"))) }, { node: machine },
    { label: a.channels ? _("Toutes les notifications") : _("Choisir par où être prévenu"), icon: "bell", href: "#notifications" }]] : [];
  return [...notify, [canEdit() && { label: list.length ? _("Ajouter ou retirer des ports") : _("Surveiller des ports"), run: () => portsForm(ip, list.map((p) => p.port)).catch(showError) }, list.length > 1 && { node: all }],
    list.length ? [{ node: h("p", {}, h("span", {}, rings ? _("Ports surveillés : un clic teste, la cloche prévient") : _("Ports surveillés, un clic pour tester"))) }, ...rows.map((node) => ({ node }))] : []];
}

async function savePorts(ip, ports) {
  show(await api("ports/host", { ip, ports }));
}

/** Liste de ports modifiable : des étiquettes à retirer, et un champ pour en ajouter. */
function portEditor(ports, known) {
  let list = [...new Set(ports)];
  const box = h("div", { class: "etiquettes", "aria-live": "polite" }), input = h("input", { autocomplete: "off", inputmode: "text", placeholder: "22, 8080, 5000-5003", "aria-label": _("Ports à ajouter"), oninput: () => { error.hidden = true; }, onkeydown: (e) => { if (e.key === "Enter" && input.value.trim()) { e.preventDefault(); safe(); } } });
  const error = h("p", { class: "erreur petit", role: "alert", hidden: true });
  const draw = () => box.replaceChildren(...(list.length ? list.sort((a, b) => a - b).map((p) => h("span", { class: "etiquette" }, known[p] && `${known[p]} `, h("strong", { class: "num" }, String(p)),
    h("button", { type: "button", title: _("Retirer"), "aria-label": _("Retirer le port {0}", p), onclick: () => { list = list.filter((x) => x !== p); draw(); } }, "×"))) : [h("span", { class: "faible" }, _("Aucun port."))]));
  const put = (more) => { list = [...new Set([...list, ...more])]; draw(); };
  /** Ajoute ce qui est écrit dans le champ. */
  const take = () => {
    const found = [];
    for (const part of input.value.split(/[\s,;]+/).filter(Boolean)) {
      const m = /^(\d{1,5})(?:-(\d{1,5}))?$/.exec(part), a = m && +m[1], b = m && +(m[2] || m[1]);
      if (!m || a < 1 || b > 65535 || b < a) throw new Error(_("« {0} » n'est pas un port : un nombre de 1 à 65535, ou une suite comme 5000-5003.", part));
      if (b - a >= 50) throw new Error(_("{0} : 50 ports au maximum.", part));
      for (let p = a; p <= b; p++) found.push(p);
    }
    input.value = "";
    put(found);
  };
  const safe = () => { error.hidden = true; try { take(); } catch (e) { error.textContent = e.message; error.hidden = false; } input.focus(); };
  draw();
  return { input, put, clear: () => { list = []; draw(); }, value: () => { take(); return list; },
    el: h("div", { class: "ports" }, box, h("div", { class: "ligne" }, input, h("button", { class: "btn", type: "button", onclick: safe }, _("Ajouter"))), error) };
}

/** Ports surveillés d'une adresse. Une liste toute prête s'ajoute à ce qui est là ; on retire ensuite ce qui ne sert pas. */
async function portsForm(ip, ports, done = () => {}) {
  const { presets, known } = await api("ports"), editor = portEditor(ports, known);
  const select = h("select", { onchange: () => { const p = presets.find((x) => x.id === select.value); if (p) editor.put(p.ports); select.value = ""; } },
    h("option", { value: "" }, _("Choisir une liste…")), presets.map((p) => h("option", { value: p.id }, _("{0} : {1}", p.name, p.ports.join(", ")))));
  const d = formDialog({ title: _("Ports surveillés de {0}", ip), action: _("Enregistrer"), working: _("Test des ports…"), body: [
    presets.length > 0 && field(_("Partir d'une liste"), select, _("Ses ports s'ajoutent ci-dessous. Retirez ceux dont vous n'avez pas besoin.")), editor.el,
    h("p", { class: "petit faible" }, _("Ports TCP, testés une fois par minute.")),
    h("div", { class: "prets" }, h("button", { class: "lien", type: "button", onclick: () => editor.clear() }, _("Tout retirer")),
      h("button", { class: "lien", type: "button", onclick: () => { d.close(); presetsDialog().catch(showError); } }, _("Gérer les listes")))],
  save: async () => { await savePorts(ip, editor.value()); if (sheet) await sheet(); await done(); toast(_("Ports enregistrés et testés.")); } });
  editor.input.focus();
}

/** Listes de ports toutes prêtes : en ajouter, les changer, les supprimer. */
async function presetsDialog() {
  const box = h("ul", { class: "lignes" });
  let known;
  const draw = async () => {
    const data = await api("ports");
    known = data.known;
    box.replaceChildren(...(data.presets.length ? data.presets.map((p) => h("li", {}, h("div", {}, h("strong", {}, p.name), h("span", { class: "sous" }, p.ports.map((n) => (known[n] ? `${known[n]} ${n}` : n)).join(", "))),
      h("div", {}, h("button", { class: "lien", onclick: () => edit(p) }, _("Modifier")), h("button", { class: "lien danger", onclick: () => confirmDialog({ title: _("Supprimer la liste {0} ?", p.name), action: _("Supprimer"), working: "…",
        text: _("Les machines qui l'ont reçue gardent leurs ports."), run: async () => { await api("ports/preset/delete", { id: p.id }); await draw(); } }) }, _("Supprimer"))))) : [h("li", { class: "faible" }, _("Aucune liste."))]));
  };
  const edit = (p) => {
    const name = h("input", { value: p ? p.name : "", autocomplete: "off", maxlength: "40" }), editor = portEditor(p ? p.ports : [], known);
    formDialog({ title: p ? _("Liste {0}", p.name) : _("Ajouter une liste"), action: _("Enregistrer"), working: "…", body: [field(_("Nom"), name), editor.el],
      save: async () => { await api("ports/preset", { id: p ? p.id : "", name: name.value, ports: editor.value() }); await draw(); } });
    name.focus();
  };
  await draw();
  const d = openDialog(h("div", { class: "contenu" }, h("h2", {}, _("Listes de ports")), h("p", {}, _("Pour remplir d'un coup les ports d'une machine : clic droit sur son adresse, « Surveiller des ports ». Changer une liste ne touche pas aux machines déjà réglées.")),
    box, h("div", { class: "boutons" }, h("button", { class: "btn gauche", onclick: () => edit() }, _("Ajouter une liste")), h("button", { class: "btn", onclick: () => d.close() }, _("Fermer")))));
}

const shortName = (name, domain) => (domain && name.endsWith("." + domain) ? name.slice(0, -domain.length - 1) : name);

/** Nom saisi, complété comme le fera le serveur : « nas » et « nas.ip » reçoivent le domaine. */
function completeName(name, data) {
  const n = name.trim().toLowerCase().replace(/\.$/, "");
  return n && data.domain && (!n.includes(".") || n.endsWith("." + data.direct)) ? `${n}.${data.domain}` : n;
}

/** Où NPM envoie un service, en une ligne. */
const npmTarget = (n) => `${n.scheme}://${n.host}:${n.port}${n.certificate_id ? "" : _(", sans certificat")}`;

/** Fiche : tout ce qui concerne une adresse, au même endroit. */
async function openSheet(ip) {
  const box = h("div", { class: "contenu fiche" });
  const draw = async () => {
    const a = await api("address/" + ip), { net, device: d } = a, open = a.presence.ports[ip] || [];
    show(a.presence);
    const button = (label, onclick, danger) => h("button", { class: "lien ecrit" + (danger ? " danger" : ""), onclick }, label);
    const part = (title, actions, ...kids) => h("section", {}, h("header", {}, h("h3", {}, title), h("div", { class: "outils ecrit" }, actions)), kids);
    const wait = (on) => on && h("span", { class: "marque attente" }, _("en attente"));
    const l = d && d.lease, r = d && d.reservation;
    const waiting = state.pending.labels.length;

    const drop = () => h("div", {}, button(_("Supprimer cette entrée"), () => forgetAddress(ip), true));
    const dhcp = !d && !a.leftovers ? h("p", { class: "faible" }, a.own ? _("Ce serveur : son adresse est réglée sur la machine.") : _("Aucun bail ni réservation."))
      : !d ? h("ul", { class: "lignes" }, h("li", {}, h("div", {}, _("Aucun bail ni réservation")), drop()))
      : h("ul", { class: "lignes" },
        r && h("li", {}, h("div", {}, h("strong", {}, _("Bail fixe")), wait(r.pending), h("span", { class: "sous" },
          [r.name, r.ip || _("adresse automatique"), r.macs.join(", "), ...r.sets, r.note].filter(Boolean).join(", "))),
        h("div", {}, button(_("Modifier"), () => reservationForm(net, { reservation: r })), button(_("Retirer"), () => dropReservation(d), true))),
        l && h("li", {}, h("div", {}, h("strong", {}, r ? _("Bail en cours") : _("Bail dynamique")), h("span", { class: "sous" },
          `${l.ip}, ${l.expires ? _("expire dans {0}", duration(l.expires - Date.now() / 1000)) : _("sans expiration")}`)),
        h("div", {}, button(_("Supprimer"), () => dropLease(d), true))),
        !r && !l && h("li", {}, h("div", {}, _("Adresse non attribuée par dnsmasq")), d.forget && drop()));

    const names = a.records.length ? h("ul", { class: "lignes" }, a.records.map((x) => h("li", {},
      h("div", {}, nameNode(x.name, net.domain), wait(x.pending), h("span", { class: "sous" }, [x.type === "DHCP" ? _("donné par le bail DHCP")
        : x.type === "CNAME" ? _("alias de {0}", shortName(x.value, net.domain)) : x.direct_of.length ? (x.direct_of.length > 1 ? _("accès direct des services {0}, sans passer par le reverse proxy", x.direct_of.join(", ")) : _("accès direct du service {0}, sans passer par le reverse proxy", x.direct_of.join(", "))) : _("enregistrement DNS"), x.note].filter(Boolean).join(", ")), x.warn.map((w) => h("span", { class: "avert" }, w))),
      !x.readonly && h("div", {}, button(_("Modifier"), () => recordForm(net, { record: x })), button(_("Supprimer"), () => dropRecord(x), true)))))
      : h("p", { class: "faible" }, _("Aucun nom ne mène à cette adresse."));

    const proxies = net.proxies.filter((x) => x.ip === ip);

    box.replaceChildren(
      h("div", {}, h("h2", {}, hostPoint(ip), h("span", { class: "num" }, ip),
        h("span", { class: "domaine" }, ` ${d ? d.name || _("sans nom") : a.own ? _("ce serveur") : a.router ? _("passerelle") : _("libre")}`)),
      h("p", { class: "faible petit" }, alive("span", "", ip, 0, "host"), ["", d && d.macs.join(", "), d && d.random && _("MAC aléatoire")].filter((x) => x === "" || x).join(", "))),
      ...(d ? d.warn.map((w) => h("p", { class: "avertissement" }, w)) : []),
      ...(d && d.new.length ? [h("p", { class: "avertissement bleu" }, _("Nouvel appareil. "), button(_("Je le connais"), (e) => known(e.target, d.new)))] : []),
      part(_("Adresse (DHCP)"), d && !r && d.macs.length > 0 ? button(_("Fixer l'adresse"), () => fixAddress(net, d)) : !d && !a.own && !a.router && button(_("Réserver"), () => reservationForm(net, { ip })), dhcp),
      part(_("Noms (DNS)"), button(_("Ajouter un nom"), () => recordForm(net, { fields: { ip } })), names),
      part(_("Services (reverse proxy)"), canPublish(net) && button(_("Publier un service"), () => serviceForm(net, { ip })),
        proxies.map((x) => h("p", {}, several(x.services, _("Cette machine est le reverse proxy « {1} » : {0} service passe par elle."), _("Cette machine est le reverse proxy « {1} » : {0} services passent par elle."), x.label), " ", button(_("Paramètres"), () => proxyForm(net, x)))),
        a.services.length ? h("ul", { class: "lignes" }, a.services.map((v) => serviceItem(net, v)))
          : !proxies.length && h("p", { class: "faible" }, canPublish(net) ? _("Aucun service publié depuis cette adresse.") : _("Pour publier un service, il faut un domaine local et un reverse proxy.")),
        npmNotes(net)),
      !ip.includes(":") && part(_("Ports surveillés"), [button(open.length ? _("Ajouter ou retirer") : _("Surveiller des ports"), () => portsForm(ip, open.map((x) => x.port)).catch(showError))],
        open.length ? h("ul", { class: "lignes" }, open.map((x) => h("li", {}, h("div", {}, portPoint(ip, x.port, "devant"), h("strong", {}, portName(x)), alive("span", "sous", ip, x.port, "why")),
        h("div", {}, a.bell && ringer(ip, a, x.port, portName(x)), h("button", { class: "lien", onclick: (e) => busy(e.target, _("Test…"), async () => { try { show(await api("ports/test", { ip, port: x.port })); } catch (err) { showError(err); } }) }, _("Tester"))))))
          : h("p", { class: "faible" }, _("Aucun."))),
      a.bell && !ip.includes(":") && part(_("Notifications"), h("a", { class: "lien", href: "#notifications", onclick: () => dialog.close() }, a.channels ? _("Toutes les notifications") : _("Choisir par où être prévenu")),
        a.own ? h("p", { class: "faible" }, open.length ? _("La cloche à côté d'un port vous prévient quand il est fermé ou sans réponse.") : _("Surveillez un port pour être prévenu quand il est fermé ou sans réponse."))
          : h("ul", { class: "lignes" }, h("li", {}, h("div", {}, _("Me prévenir si elle est hors ligne"), h("span", { class: "sous" }, open.length ? _("La cloche à côté d'un port vous prévient quand il est fermé ou sans réponse.") : _("Et quand elle est de nouveau en ligne."))),
            h("div", {}, ringer(ip, a, 0, _("cette machine")))))),
      a.ssh && part(_("Connexion SSH"), !a.ssh.list.length && button(_("Ajouter une connexion"), () => sshForm(a.ssh)),
        a.ssh.list.length ? h("ul", { class: "lignes" }, a.ssh.list.map((x) => h("li", {},
          h("div", {}, h("strong", {}, `${x.user}@${shortName(x.host, net.domain)}`), h("span", { class: "sous" }, [x.port !== 22 && _("port {0}", x.port), _("identifiant « {0} »", x.name), x.key ? _("par clé") : !x.saved && _("mot de passe demandé à chaque connexion")].filter(Boolean).join(", "))),
          h("div", {}, h("button", { class: "btn fort", onclick: () => openShell(x.host) }, _("Ouvrir le terminal")), button(_("Modifier"), () => sshForm(a.ssh, x)), button(_("Oublier"), () => dropShell(x), true)))))
          : h("p", { class: "faible" }, _("Aucun compte enregistré pour cette machine."))),
      h("div", { class: "boutons" }, waiting > 0 && h("button", { class: "btn fort ecrit gauche", onclick: (e) => applyPending(e.target) },
        _("Appliquer {0} et redémarrer", plural(waiting, _("modification"), _("modifications")))), h("button", { class: "btn", onclick: () => dialog.close() }, _("Fermer"))));
  };
  let dialog;
  try { await draw(); } catch (e) { return showError(e); }
  dialog = openDialog(box, true);
  sheet = draw;
  dialog.addEventListener("close", () => { if (sheet === draw) sheet = null; });
}

function listName(data, proxy, id) {
  const found = ((data.proxies.find((p) => p.id === proxy) || {}).lists || []).find((l) => l.id === id);
  return found ? _("la liste « {0} »", found.name) : _("une liste d'accès");
}

/** Un service et ses actions : même ligne dans la fiche d'une adresse et sur la page Proxy. */
function serviceItem(data, v, withAddress) {
  const button = (label, onclick, danger) => h("button", { class: "lien ecrit" + (danger ? " danger" : ""), onclick }, label);
  return h("li", {}, h("div", {},
    h("a", { href: `${v.npm && v.npm.certificate_id ? "https" : "http"}://${v.name}`, target: "_blank", rel: "noreferrer" }, nameNode(v.name, data.domain)),
    v.pending && h("span", { class: "marque attente" }, _("en attente")),
    v.npm && h("span", { class: "sous" }, _("{0} envoie vers {1}", v.label, npmTarget(v.npm))),
    v.npm && v.npm.paths.map((x) => h("span", { class: "sous" }, _("{0} vers {1}:{2}", x.path, x.host, x.port))),
    v.npm && v.npm.access_list_id > 0 && h("span", { class: "sous" }, _("accès limité par {0}", listName(data, v.proxy, v.npm.access_list_id))),
    v.direct_id && h("span", { class: "sous" }, _("accès direct : {0}", shortName(v.direct_name, data.domain))),
    v.warn.map((w) => h("span", { class: "avert" }, w)),
    v.extra.map((x) => h("span", { class: "avert" }, _("Existe aussi dans {0}, sans servir. ", x.label), button(_("L'y retirer"), () => dropExtra(v, x))))),
  h("div", {}, withAddress && v.ip && h("button", { class: "lien adresse num", onclick: () => openSheet(v.ip) }, v.ip),
    button(_("Modifier"), () => serviceForm(data, { service: v })),
    data.proxies.length > 1 && v.cname_id && button(_("Déplacer"), () => moveForm(data, data.proxies.find((p) => p.id === v.proxy), [v])),
    v.npm && button(v.npm.enabled ? _("Désactiver") : _("Réactiver"), (e) => busy(e.target, "…", async () => {
      try { await api(`proxies/${v.proxy}/hosts/${v.npm.id}/${v.npm.enabled ? "disable" : "enable"}`, {}); await reload(); } catch (err) { showError(err); }
    })), button(_("Retirer"), () => dropService(v, data), true)));
}

/** Rappels sous les services : NPM pas relié, ou qui ne répond plus. */
function npmNotes(data) {
  const link = (p, label) => h("button", { class: "lien ecrit", type: "button", onclick: () => proxyForm(data, p) }, label);
  const broken = data.proxies.filter((p) => p.error).map((p) => h("p", { class: "avert petit" }, _("{0} : {1}", p.label, p.error) + " ", link(p, _("Paramètres"))));
  if (broken.length || !data.proxies.length || data.proxies.some((p) => p.connected)) return broken;
  return h("p", { class: "faible petit" }, _("Nginx Proxy Manager n'est pas relié : seul le DNS est géré. "), link(data.proxies[0], _("Le relier")));
}

function dropRecord(r) {
  confirmDialog({ title: _("Supprimer {0} ?", r.name), action: _("Supprimer"), working: "…",
    text: _("{0} vers {1}. La suppression prendra effet quand vous appliquerez les modifications.", r.type, r.value),
    run: async () => { await api("dns/delete", { ids: [r.id] }); await reload(); } });
}

const NOW = _("C'est immédiat, et l'historique de HomeNetwork ne permet pas de revenir en arrière.");

/** Ce que devient l'hôte NPM quand on lui retire ce nom. */
function hostFate(name, label, domains) {
  const others = domains.filter((x) => x !== name);
  return [others.length ? _("ce nom de l'hôte de {0}, qui garde {1}", label, others.join(", ")) : _("l'hôte dans {0}", label), others.length > 0];
}

function dropService(v, data) {
  const [what, partly] = v.npm ? hostFate(v.name, v.label, v.npm.domains) : [], direct = shortName(v.direct_name, data.domain);
  const options = [];
  // Le nom d'une machine ou un accès partagé reste, sauf demande contraire ; « nom.ip » part avec son service.
  if (v.direct_id) options.push({ key: "direct", label: _("Supprimer aussi l'accès direct {0}", direct), checked: !v.direct_shared.length && direct === `${v.short}.${data.direct}`,
    hint: v.direct_shared.length ? _("Il sert aussi à {0}.", v.direct_shared.join(", ")) : _("Sinon, {0} continue de mener à {1}.", direct, v.ip) });
  if (v.npm && v.cname_id) options.push({ key: "npm", label: partly ? _("Retirer aussi {0}", what) : _("Supprimer aussi {0}", what), checked: true, hint: NOW });
  confirmDialog({ title: _("Retirer le service {0} ?", v.short), action: _("Retirer"), working: "…", options,
    text: v.cname_id ? _("Le nom {0} disparaîtra du DNS quand vous appliquerez les modifications.", v.name) : `${partly ? _("Retire {0}.", what) : _("Supprime {0}.", what)} ${NOW}`,
    run: async (...checked) => {
      const on = (key) => checked[options.findIndex((o) => o.key === key)];
      await api("services/delete", { name: v.name, ids: [v.cname_id, on("direct") && v.direct_id].filter(Boolean),
        hosts: v.npm && (on("npm") || !v.cname_id) ? [{ proxy: v.proxy, id: v.npm.id }] : [] });
      await reload();
    } });
}

function dropExtra(v, x) {
  const [what, partly] = hostFate(v.name, x.label, x.domains);
  confirmDialog({ title: _("Retirer {0} de {1} ?", v.short, x.label), action: _("Retirer"), working: "…",
    text: _("{0} {1}. Le service continue de passer par {2}. {3}", partly ? _("Retire") : _("Supprime"), what, v.label, NOW),
    run: async () => { await api("services/delete", { name: v.name, hosts: [{ proxy: x.proxy, id: x.id }] }); await reload(); } });
}

/** Service derrière le reverse proxy : le nom, l'adresse réelle et l'hôte NPM dans un seul formulaire. */
function serviceForm(data, { ip, service: v, addDirect }) {
  const host = v && v.npm, text = (value, more) => h("input", { value: value || "", autocomplete: "off", spellcheck: "false", ...more });
  const check = (label, checked, hint) => { const box = h("input", { type: "checkbox", checked }); return [box, h("label", { class: "coche" }, box, h("span", {}, label, hint && h("small", { class: "faible" }, hint)))]; };
  const usable = data.proxies.filter((p) => p.ip || (v && p.id === v.proxy));
  const through = h("select", { onchange: () => { delete cert.dataset.chosen; access.value = "0"; sync(); } }, usable.map((p) => h("option", { value: p.id, selected: v ? p.id === v.proxy : false }, `${p.label} (${shortName(p.target, data.domain)})`)));
  const proxy = () => usable.find((p) => p.id === through.value);
  const name = text(v ? v.short : "", { disabled: !!v }), real = text(v ? v.ip : ip, { inputmode: "decimal" }), note = text("");
  const scheme = h("select", {}, ["http", "https"].map((x) => h("option", { selected: host && host.scheme === x }, x)));
  const port = text(host ? String(host.port) : "", { inputmode: "numeric", placeholder: "8080" });
  // NPM peut viser un nom plutôt qu'une adresse (conteneur Docker) : on garde alors ce nom.
  const named = host && host.host !== v.ip ? text(host.host) : null;
  const full = () => (v ? v.name : `${name.value.trim().toLowerCase()}.${data.domain}`);
  const covers = (c) => c.domains.some((x) => x.toLowerCase() === full() || (x.startsWith("*.") && full().split(".").slice(1).join(".") === x.slice(2).toLowerCase()));
  const cert = h("select", { onchange: () => { cert.dataset.chosen = "1"; sync(); } });
  const [force, forceRow] = check(_("Forcer le HTTPS"), host ? host.ssl_forced : true);
  const [sockets, socketsRow] = check(_("Autoriser les WebSockets"), host ? host.websocket : true, _("Nécessaire à beaucoup d'interfaces web."));
  const [exploits, exploitsRow] = check(_("Bloquer les attaques courantes"), host ? host.block_exploits : true);
  const access = h("select", {}), accessRow = field(_("Accès"), access), hiddenList = h("p", { class: "faible petit" });
  const [create, createRow] = check(_("Créer aussi l'hôte dans Nginx Proxy Manager"), true);
  // Accès direct : « nom.ip » par défaut, suit le nom du service tant qu'on ne l'a pas écrit soi-même.
  const had = v && v.direct_id ? shortName(v.direct_name, data.domain) : "";
  const direct = text(had || (v && v.cname_id && v.local ? shortName(v.direct_name, data.domain) : "")), directHint = h("small", {});
  const [withDirect, withDirectRow] = check(_("Ajouter un accès direct à la machine, sans passer par le reverse proxy"), !v || !v.cname_id || !!addDirect, _("Utile pour le SSH, ou si le reverse proxy est en panne."));
  const directRow = h("label", { class: "champ" }, h("span", {}, _("Nom de l'accès direct")), direct, directHint);
  let ownName = !!direct.value;
  direct.addEventListener("input", () => { ownName = true; sync(); });
  direct.addEventListener("change", () => { if (!direct.value.trim()) { ownName = false; sync(); } });      // laissé vide : retour au nom proposé
  const unlinked = h("p", { class: "faible petit" }, _("Ce reverse proxy n'est pas relié à Nginx Proxy Manager : seul le DNS sera créé."));
  const addable = v && !v.cname_id && !v.dns && v.local;
  const [toDns, toDnsRow] = check(_("Ajouter ce nom au DNS local"), true);
  const others = host ? host.domains.filter((x) => x !== v.name) : [];

  function sync() {
    const p = proxy(), certs = [...p.certificates];
    if (host && host.certificate_id && !certs.some((c) => c.id === host.certificate_id)) certs.push({ id: host.certificate_id, name: `Certificat n° ${host.certificate_id}`, domains: [] });
    if (!cert.dataset.chosen) {
      const best = host ? host.certificate_id : (certs.find(covers) || { id: 0 }).id;
      cert.replaceChildren(h("option", { value: "0" }, _("Aucun, http seulement")), ...certs.map((c) => h("option", { value: c.id, selected: c.id === best },
        c.name + (covers(c) || !c.domains.length ? "" : _(" (ne couvre pas ce nom)")))));
    }
    const lists = p.lists, chosen = access.options.length ? +access.value : host ? host.access_list_id : 0;
    access.replaceChildren(h("option", { value: "0" }, _("Sans restriction")), ...(lists || []).map((l) => h("option", { value: l.id, selected: l.id === chosen }, _("Liste « {0} »", l.name))));
    accessRow.hidden = !lists || (!lists.length && !chosen);
    hiddenList.textContent = lists ? "" : _("{0}Pour gérer les listes d'accès ici, donnez au compte de HomeNetwork le droit « Access Lists : Manage » dans {1}.", chosen ? _("Ce service est protégé par une liste d'accès. ") : "", p.label);
    hiddenList.hidden = !!lists;
    force.disabled = cert.value === "0";
    const dns = !v || v.cname_id || (addable && toDns.checked), short = name.value.trim().toLowerCase().replace(`.${data.domain}`, "");
    if (!ownName) direct.value = short ? `${short}.${data.direct}` : "";
    const whole = completeName(direct.value, data), at = real.value.trim();
    withDirectRow.hidden = !dns || !!had;
    directRow.hidden = !dns || (!had && !withDirect.checked);
    const renamed = had && completeName(had, data) !== whole, moved = had && !renamed && at && at !== v.ip, usual = had === `${short}.${data.direct}`;
    directHint.className = moved && !usual ? "avert" : "";
    directHint.textContent = !whole ? "" : renamed ? (usual && !v.direct_shared.length ? _("{0} sera remplacé par ce nom.", had) : _("{0} reste dans le DNS.", had))
      : !at ? _("{0} mènera à l'adresse réelle.", whole) : moved ? _("{0} mènera à {1}, pour tous ceux qui utilisent ce nom.", whole, at) : _("{0} mène à {1}. Un nom qui existe déjà convient, s'il mène à la même adresse.", whole, at);
    createRow.hidden = !!host || !p.connected;
    zone.hidden = !p.connected || (!host && !create.checked);
    unlinked.hidden = p.connected;
  }
  const zone = h("div", { class: "champs" },
    h("div", { class: "deux" }, field(_("Protocole"), scheme, _("Celui du service lui-même, derrière le proxy.")), field(_("Port du service"), port)),
    named && field(_("Adresse ou nom utilisé par NPM"), named),
    field(_("Certificat"), cert), accessRow, hiddenList, forceRow, socketsRow, exploitsRow,
    others.length > 0 && h("p", { class: "faible petit" }, _("Cet hôte sert aussi {0} : le changement vaut pour tous.", others.join(", "))));
  name.addEventListener("input", sync);
  real.addEventListener("input", sync);
  [create, withDirect, toDns].forEach((box) => box.addEventListener("change", sync));
  sync();

  formDialog({ title: v ? _("Service {0}", v.short) : _("Publier un service"), action: v ? _("Enregistrer") : _("Publier"),
    body: [
      h("div", { class: "deux" }, field(_("Nom"), name),
        field(_("Adresse réelle"), real)), !v && field(_("Note (facultatif)"), note), addable && toDnsRow, withDirectRow, directRow, !v && usable.length > 1 && field(_("Reverse proxy"), through),
      createRow, zone, unlinked],
    save: async () => {
      const inNpm = proxy().connected && (host || create.checked);
      const res = await api("services", { proxy: proxy().id, name: v ? v.name : name.value, ip: real.value, note: note.value, direct: directRow.hidden ? "" : direct.value,
        dns: v ? !!(v.cname_id || (addable && toDns.checked)) : true, npm_id: host ? host.id : null,
        npm: inNpm ? { scheme: scheme.value, host: named ? named.value : real.value.trim(), port: port.value, certificate_id: +cert.value,
          access_list_id: proxy().lists ? +access.value : null,
          ssl_forced: force.checked && !force.disabled, websocket: sockets.checked, block_exploits: exploits.checked } : null });
      toast([res.npm && _("{0} est à jour.", proxy().label), res.dns && _("Appliquez les modifications pour mettre le DNS en service.")].filter(Boolean).join(" ") || _("Rien n'a changé."));
      await reload();
    } });
  (v ? port : name.value ? port : name).focus();
}

/** Paramètres d'un reverse proxy : changer son nom ou son adresse entraîne tous ses enregistrements. */
function proxyForm(data, p) {
  const input = (value, more) => h("input", { value: value || "", autocomplete: "off", spellcheck: "false", ...more });
  const label = input(p ? p.label : data.proxies.length ? "" : "NPM"), target = input(p ? shortName(p.target, data.domain) : "");
  const ip = input(p ? p.ip : "", { inputmode: "decimal", placeholder: "192.168.1.10" });
  const url = input(p && p.url), email = input(p && p.email, { inputmode: "email" });
  // Pas un champ « password » : le navigateur le confondrait avec le compte HomeNetwork.
  const password = input("", { class: "secret", placeholder: p && p.connected ? _("inchangé") : "" }), code = input("", { inputmode: "numeric" });
  const codeRow = field(_("Code de double authentification"), code), impact = h("p", { class: "avertissement bleu" });
  const follow = h("input", { type: "checkbox", checked: true }), others = p ? p.others : [];
  const followRow = h("label", { class: "coche" }, follow, h("span", {}, several(others.length, _("Changer aussi {0} autre enregistrement sur cette adresse"), _("Changer aussi {0} autres enregistrements sur cette adresse")),
    h("small", { class: "faible" }, others.slice(0, 6).map((n) => shortName(n, data.domain)).join(", ") + (others.length > 6 ? "…" : ""))));
  codeRow.hidden = true;
  let typed = false;
  url.addEventListener("input", () => { typed = true; });
  const sync = () => {
    const moved = !!p && !!p.ip && ip.value.trim() !== p.ip, renamed = !!p && target.value.trim().toLowerCase() !== shortName(p.target, data.domain);
    // NPM répond le plus souvent à la même adresse : son lien suit, sauf si on l'a écrit soi-même.
    if (p && p.url && p.ip && !typed) url.value = moved && /^\d+(\.\d+){3}$/.test(ip.value.trim()) ? p.url.replace(`//${p.ip}`, `//${ip.value.trim()}`) : p.url;
    url.placeholder = `http://${ip.value.trim() || "192.168.1.10"}:81`;
    const n = p ? p.cnames : 0;
    impact.textContent = [renamed && n && several(n, _("{0} enregistrement passera de {1} à {2}."), _("{0} enregistrements passeront de {1} à {2}."), shortName(p.target, data.domain), target.value.trim() || "…"),
      moved && n && !renamed && several(n, _("{0} enregistrement passe par {1} et suivra la nouvelle adresse."), _("{0} enregistrements passent par {1} et suivront la nouvelle adresse."), shortName(p.target, data.domain)),
      moved && p.reservation && _("Le bail fixe « {0} » garde {1} : changez-le aussi si c'est la même machine qui déménage.", p.reservation, p.ip)].filter(Boolean).join(" ");
    impact.hidden = !impact.textContent;
    followRow.hidden = !moved || !others.length;
  };
  [target, ip].forEach((el) => el.addEventListener("input", sync));
  sync();
  formDialog({ title: p ? _("Paramètres de {0}", p.label) : _("Ajouter un reverse proxy"), action: p ? _("Enregistrer") : _("Ajouter"), body: [
    field(_("Nom affiché"), label),
    h("div", { class: "deux" }, field(_("Nom DNS"), target, _("Les services pointent vers ce nom.")), field(_("Adresse IP"), ip)), impact, followRow,
    h("h3", { class: "petit" }, _("Nginx Proxy Manager (facultatif)")),
    field(_("Adresse d'administration"), url, _("Laissez vide pour gérer seulement le DNS.")),
    h("div", { class: "deux" }, field(_("E-mail"), email), field(_("Mot de passe"), password)),
    h("p", { class: "faible petit" }, _("Utilisé une seule fois, jamais enregistré : HomeNetwork garde un jeton de 30 jours, renouvelé chaque jour. De préférence, créez dans NPM un utilisateur réservé, avec « Proxy Hosts : Manage », « Access Lists : Manage », « Certificates : View Only » et la visibilité « All Items ».")),
    codeRow],
    save: async () => {
      const link = url.value.trim() || (password.value ? url.placeholder : "");
      if (p && p.connected && !link && !confirm(_("Délier {0} de Nginx Proxy Manager ? Rien ne change dans NPM.", p.label))) return false;
      let res;
      try {
        res = await api("proxies", { id: p ? p.id : undefined, label: label.value, target: target.value, ip: ip.value, follow: follow.checked,
          url: link, email: email.value, password: password.value, code: code.value });
      } catch (e) {
        if (e.code) { codeRow.hidden = false; code.value = ""; code.focus(); }
        throw e;
      }
      toast(res.dns ? _("Enregistré. Appliquez les modifications pour mettre le DNS en service.") : _("Enregistré."));
      await reload();
    } });
  (p ? target : label).focus();
}

/** Fait passer des services, tous cochés au départ, par un autre reverse proxy. */
function moveForm(data, from, services) {
  const to = data.proxies.filter((p) => p.id !== from.id), select = h("select", { onchange: () => sync() }, to.map((p) => h("option", { value: p.id }, `${p.label} (${shortName(p.target, data.domain)})`)));
  const boxes = services.map((v) => [v, h("input", { type: "checkbox", checked: true, value: v.name })]);
  const copyBox = h("input", { type: "checkbox", checked: true }), copyText = h("span", {}), copyRow = h("label", { class: "coche" }, copyBox, copyText);
  const dest = () => to.find((p) => p.id === select.value);
  const sync = () => {
    copyRow.hidden = !from.connected || !dest().connected;
    copyText.replaceChildren(_("Recréer dans {0} les hôtes qui y manquent", dest().label), h("small", { class: "faible" }, _("Ceux de {0} restent en place : vous pourrez revenir en arrière, puis les retirer.", from.label)));
  };
  const all = (on) => h("button", { class: "lien", type: "button", onclick: () => boxes.forEach(([, box]) => { box.checked = on; }) }, on ? _("Tout cocher") : _("Tout décocher"));
  sync();
  formDialog({ title: services.length > 1 ? _("Déplacer les services de {0}", from.label) : _("Déplacer {0}", services[0].short), action: _("Déplacer"), body: [
    field(_("Vers"), select),
    services.length > 1 && h("div", {}, h("div", { class: "outils" }, all(true), all(false)),
      h("div", { class: "cases" }, boxes.map(([v, box]) => h("label", { class: "coche" }, box, h("span", {}, v.short))))),
    copyRow],
    save: async () => {
      const res = await api(`proxies/${from.id}/move`, { to: select.value, copy: !copyRow.hidden && copyBox.checked, names: boxes.filter(([, box]) => box.checked).map(([v]) => v.name) });
      await reload();
      if (res.moved) toast(_("{0}{1}. Appliquez les modifications pour mettre le DNS en service.", plural(res.moved, _("service déplacé"), _("services déplacés")), res.copied ? `, ${plural(res.copied, _("hôte recréé"), _("hôtes recréés"))}` : ""));
      if (res.skipped.length) {
        const d = openDialog(h("div", { class: "contenu" }, h("h2", {}, `${plural(res.skipped.length, _("service n'a pas été déplacé"), _("services n'ont pas été déplacés"))}`),
          h("p", {}, several(res.skipped.length, _("Rien n'a changé pour lui : {1} continue de le servir."), _("Rien n'a changé pour eux : {1} continue de les servir."), from.label)),
          h("ul", { class: "liste" }, res.skipped.map((x) => h("li", {}, h("strong", {}, shortName(x.name, data.domain)), _(" : {0}.", x.why.replace(/\.$/, ""))))),
          h("div", { class: "boutons" }, h("button", { class: "btn", onclick: () => d.close() }, _("Fermer")))));
      }
    } });
  select.focus();
}

// ---------------------------------------------------------------- listes d'accès

/** Ce que fait une liste, en une phrase. */
function listSummary(l) {
  const users = l.users.length && plural(l.users.length, _("compte"), _("comptes")), rules = l.clients.length && plural(l.clients.length, _("règle d'adresse"), _("règles d'adresse"));
  return users && rules ? (l.any ? _("{0} ou {1}", users, rules) : _("{0} et {1}", users, rules)) : users || rules || _("vide, ne protège rien");
}

/** Listes d'accès d'un NPM : le dialogue se redessine après chaque changement, comme une fiche. */
async function listsDialog(ident) {
  const box = h("div", { class: "contenu fiche" });
  const draw = async () => {
    const data = await api("proxies"), p = data.proxies.find((x) => x.id === ident);
    const using = (l) => data.services.filter((v) => v.npm && v.proxy === p.id && (v.npm.access_list_id === l.id || v.npm.paths.some((x) => x.access_list_id === l.id))).map((v) => v.short);
    box.replaceChildren(h("h2", {}, _("Listes d'accès de {0}", p.label)),
      h("p", { class: "faible petit" }, _("Une liste limite l'accès à un service : par mot de passe, par adresse, ou les deux. Elle se choisit dans les paramètres du service. Les changements sont immédiats dans NPM.")),
      p.lists.length ? h("ul", { class: "lignes" }, p.lists.map((l) => h("li", {}, h("div", {}, h("strong", {}, l.name), h("span", { class: "sous" }, listSummary(l)),
        h("span", { class: "sous" }, using(l).length ? _("protège {0}", using(l).join(", ")) : _("ne protège aucun service"))),
      h("div", {}, h("button", { class: "lien ecrit", onclick: () => listForm(p, l) }, _("Modifier")),
        h("button", { class: "lien danger ecrit", onclick: () => confirmDialog({ title: _("Supprimer la liste {0} ?", l.name), action: _("Supprimer"), working: "…",
          text: _("C'est immédiat dans NPM, et ses mots de passe ne pourront pas être retrouvés."),
          run: async () => { await api(`proxies/${p.id}/lists/${l.id}/delete`, {}); await reload(); } }) }, _("Supprimer"))))))
        : h("p", { class: "faible" }, _("Aucune liste pour l'instant.")),
      h("div", { class: "boutons" }, h("button", { class: "btn fort ecrit gauche", onclick: () => listForm(p) }, _("Nouvelle liste")), h("button", { class: "btn", onclick: () => dialog.close() }, _("Fermer"))));
  };
  let dialog;
  try { await draw(); } catch (e) { return showError(e); }
  dialog = openDialog(box, true);
  sheet = draw;
  dialog.addEventListener("close", () => { if (sheet === draw) sheet = null; });
}

function listForm(p, l) {
  const input = (value, more) => h("input", { value: value || "", autocomplete: "off", spellcheck: "false", ...more });
  const name = input(l && l.name), users = h("div", {}), rules = h("div", {});
  const line = (zone, els, read) => {
    const el = h("div", { class: "ligne" }, els, h("button", { class: "lien danger", type: "button", onclick: () => { el.remove(); sync(); } }, _("Retirer")));
    el.read = read;
    zone.append(el);
    sync();
  };
  const addUser = (who) => {
    const user = input(who, { placeholder: _("Identifiant"), "aria-label": _("Identifiant"), disabled: !!who }), password = input("", { class: "secret", placeholder: who ? _("mot de passe inchangé") : _("Mot de passe"), "aria-label": _("Mot de passe") });
    line(users, [user, password], () => ({ username: user.value, password: password.value }));
  };
  const addRule = (c) => {
    const directive = h("select", { class: "etroit", "aria-label": _("Règle") }, [["allow", _("Autoriser")], ["deny", _("Refuser")]].map(([v, t]) => h("option", { value: v, selected: !!c && c.directive === v }, t)));
    const address = input(c && c.address, { placeholder: "192.168.1.0/24", "aria-label": _("Adresse ou réseau") });
    line(rules, [directive, address], () => ({ directive: directive.value, address: address.value }));
  };
  const either = h("select", {}, h("option", { value: "" }, _("Un mot de passe et une adresse autorisée")), h("option", { value: "1", selected: !!l && l.any }, _("L'un ou l'autre suffit")));
  const eitherRow = field(_("Il faut"), either), pass = h("input", { type: "checkbox", checked: !!l && l.pass_auth });
  const passRow = h("label", { class: "coche" }, pass, h("span", {}, _("Transmettre l'identifiant au service"), h("small", { class: "faible" }, _("À laisser décoché, sauf si le service s'en sert."))));
  const note = h("p", { class: "faible petit" }, _("Les règles sont lues de haut en bas. Tout ce qui n'est pas autorisé est refusé."));
  function sync() {
    eitherRow.hidden = !users.children.length || !rules.children.length;
    passRow.hidden = !users.children.length;
    note.hidden = !rules.children.length;
  }
  (l ? l.users : []).forEach(addUser);
  (l ? l.clients : []).forEach(addRule);
  sync();
  const add = (label, run) => h("button", { class: "lien", type: "button", onclick: run }, label);
  formDialog({ title: l ? _("Liste {0}", l.name) : _("Nouvelle liste d'accès"), action: _("Enregistrer"), body: [field(_("Nom"), name),
    h("div", {}, h("h3", { class: "petit" }, _("Mots de passe")), users, add("Ajouter un compte", () => addUser())),
    h("div", {}, h("h3", { class: "petit" }, _("Adresses")), rules, add(_("Ajouter une règle"), () => addRule()), note), eitherRow, passRow],
    save: async () => {
      await api(`proxies/${p.id}/lists`, { id: l ? l.id : undefined, name: name.value, any: either.value === "1", pass_auth: pass.checked,
        users: [...users.children].map((x) => x.read()), clients: [...rules.children].map((x) => x.read()) });
      toast(_("Liste d'accès enregistrée dans NPM."));
      await reload();
    } });
  name.focus();
}

// ---------------------------------------------------------------- page Proxy

async function pageProxies(root, page) {
  let data;
  const list = h("div", {}), tools = h("div", { class: "outils ecrit" });
  root.append(h("div", { class: "entete" }, h("div", {}, h("h1", {}, _("Reverse proxies")), h("p", {}, _("Les services publiés, rangés par reverse proxy."))), tools), list);

  page.refresh = async () => { data = await api("proxies"); draw(); };
  await page.refresh();
  every(page, 15, page.refresh);

  function draw() {
    tools.replaceChildren(h("button", { class: "btn", icon: "plus", onclick: () => proxyForm(data) }, _("Ajouter un reverse proxy")),
      ...(canPublish(data) ? [h("button", { class: "btn fort", icon: "waypoints", onclick: () => serviceForm(data, {}) }, _("Publier un service"))] : []));
    list.replaceChildren(...(data.proxies.length ? data.proxies.map(card) : [h("p", { class: "cadre vide" }, _("Aucun reverse proxy. Ajoutez-en un pour publier des services."))]));
  }

  function card(p) {
    const mine = data.services.filter((v) => v.proxy === p.id), movable = mine.filter((v) => v.cname_id);
    const button = (label, onclick, danger) => h("button", { class: "lien ecrit" + (danger ? " danger" : ""), onclick }, label);
    const align = button(_("Les mettre à jour"), () => busy(align, "…", async () => {
      try { await api("proxies", { id: p.id, label: p.label, target: p.target, ip: p.ip, url: p.url }); await reload(); } catch (e) { showError(e); }
    }));
    const sync = button(_("Actualiser depuis NPM"), () => busy(sync, _("Lecture…"), async () => {
      try { const r = await api(`proxies/${p.id}/refresh`, {}); await reload(); toast(_("{0} relu : {1}.", p.label, plural(r.count, _("hôte"), _("hôtes")))); } catch (e) { showError(e); await reload().catch(() => {}); }
    }));
    return h("section", { class: "carte" },
      h("header", {}, h("h2", {}, p.label), h("div", { class: "outils ecrit" }, p.connected && sync, button(_("Paramètres"), () => proxyForm(data, p)),
        p.lists && button(_("Listes d'accès{0}", p.lists.length ? ` (${p.lists.length})` : ""), () => listsDialog(p.id)),
        data.proxies.length > 1 && movable.length > 0 && button(_("Déplacer les services"), () => moveForm(data, p, movable)), button(_("Retirer"), () => drop(p), true))),
      h("p", { class: "faible" }, nameNode(p.target, data.domain), p.ip ? [", ", h("button", { class: "lien adresse num", onclick: () => openSheet(p.ip) }, p.ip)] : _(", sans adresse"),
        canEdit() && (p.connected ? _(", relié à {0}{1}", p.url, p.ready ? _(" ({0}, lu il y a {1})", plural(p.count, _("hôte"), _("hôtes")), duration(Date.now() / 1000 - p.read_at)) : "") : _(", pas relié à Nginx Proxy Manager"))),
      p.error && h("p", { class: "erreur" }, p.error),
      !p.ip && h("p", { class: "avertissement" }, _("Ce nom n'a pas d'adresse : complétez les paramètres pour pouvoir publier des services.")),
      canEdit() && p.ready && !p.error && !p.lists && h("p", { class: "faible petit" }, _("Pour gérer les listes d'accès, donnez au compte de HomeNetwork le droit « Access Lists : Manage » dans NPM.")),
      p.stale > 0 && h("p", { class: "avertissement" }, several(p.stale, _("{0} enregistrement passe encore par un ancien nom de ce proxy."), _("{0} enregistrements passent encore par un ancien nom de ce proxy.")), " ", align),
      mine.length ? h("ul", { class: "lignes" }, mine.map((v) => serviceItem(data, v, true))) : h("p", { class: "faible" }, _("Aucun service.")));
  }

  function drop(p) {
    confirmDialog({ title: _("Retirer {0} de HomeNetwork ?", p.label), action: _("Retirer"), working: "…",
      text: _("HomeNetwork oublie ce reverse proxy et son jeton. Rien ne change dans NPM ni dans le DNS.") + (p.cnames ? " " + several(p.cnames, _("{0} enregistrement continue de pointer vers {1}."), _("{0} enregistrements continuent de pointer vers {1}."), p.target) : ""),
      run: async () => { await api(`proxies/${p.id}/delete`, {}); await reload(); } });
  }
}

/** Première adresse libre, de préférence hors de la plage automatique. */
function freeIp(net) {
  const used = new Set([...net.devices.flatMap((d) => [d.ip, d.lease && d.lease.ip]), ...Object.keys(net.dns), ...net.busy, ...net.own, net.gateway]);
  const fromNum = (a) => [24, 16, 8, 0].map((s) => Math.floor(a / 2 ** s) % 256).join(".");
  for (const inPool of [false, true]) for (const n of net.networks) {
    const [base, bits] = n.cidr.split("/");
    const first = ipNum(base);
    for (let a = first + 1; a < first + 2 ** (32 - bits) - 1 && a < first + 4096; a++) {
      if (n.pools.some((p) => a >= ipNum(p[0]) && a <= ipNum(p[1])) === inPool && !used.has(fromNum(a)) && watched(net.ranges, fromNum(a))) return fromNum(a);
    }
  }
  return "";
}

function reservationForm(net, { reservation: r, mac, ip, name }) {
  const inputs = {
    name: h("input", { value: r ? r.name : name || "", autocomplete: "off", spellcheck: "false" }),
    ip: h("input", { value: r ? r.ip : ip || "", autocomplete: "off", inputmode: "decimal" }),
    macs: h("input", { class: "mono", value: r ? r.macs.join(", ") : mac || "", autocomplete: "off", spellcheck: "false", placeholder: "3c:22:fb:10:9a:07" }),
    set: h("input", { value: r ? r.sets.join(", ") : "", list: "etiquettes", autocomplete: "off" }),
    lease: h("input", { value: r ? r.lease : "", placeholder: _("durée de la plage"), autocomplete: "off" }),
    note: h("input", { value: r ? r.note : "", autocomplete: "off" }),
  };
  const free = freeIp(net);
  const dynamic = !r && ip && mac;
  const d = formDialog({
    title: r ? _("Modifier {0}", r.name || r.ip) : mac ? _("Fixer l'adresse de {0}", name || mac) : _("Ajouter un bail fixe"),
    action: r ? _("Enregistrer") : _("Ajouter"),
    body: [
      h("div", { class: "deux" }, field(_("Nom"), inputs.name, net.domain && _("Résolu en nom.{0} quand l'appareil est connecté.", net.domain)),
        field(_("Adresse IP"), inputs.ip, dynamic ? _("Son adresse actuelle. Vous pouvez en choisir une autre.") : null)),
      field(_("Adresse MAC"), inputs.macs, _("Plusieurs MAC possibles, séparées par des virgules (Wi-Fi et Ethernet d'un même PC).")),
      h("div", { class: "deux" },
        field(_("Étiquette"), inputs.set, net.tags.length ? _("Pour appliquer des options à part. Déjà utilisées : {0}.", net.tags.join(", ")) : _("Pour appliquer des options DHCP à part.")),
        field(_("Durée du bail"), inputs.lease, _("Exemples : 12h, 7d, infinite."))),
      field(_("Note"), inputs.note), h("datalist", { id: "etiquettes" }, net.tags.map((t) => h("option", { value: t }))),
    ],
    save: async () => {
      await api("reservations", { id: r ? r.id : undefined, ...Object.fromEntries(Object.entries(inputs).map(([k, el]) => [k, el.value])) });
      await reload();
    },
  });
  if (free && !inputs.ip.value) {
    inputs.ip.after(h("small", {}, _("Première libre : "), h("button", { class: "lien", type: "button", onclick: () => { inputs.ip.value = free; } }, free)));
  }
  (inputs.ip.value && !inputs.macs.value ? inputs.macs : inputs.name).focus();
  return d;
}

// ---------------------------------------------------------------- page DNS

const TYPE_LABEL = { A: "A", ZONE: _("Zone"), DHCP: _("Bail DHCP"), NPM: _("NPM seul") };

const DNS_FORMS = {
  A: { label: _("Adresse (A, AAAA)"), fields: () => [["name", _("Nom")], ["ip", _("Adresse IPv4")], ["ip6", _("Adresse IPv6 (facultatif)")], ["ttl", _("TTL en secondes (facultatif)")]] },
  CNAME: { label: _("Alias (CNAME)"), fields: () => [["name", _("Nom")], ["target", _("Cible"), _("La cible doit être déclarée ici ou connue par un bail DHCP.")], ["ttl", _("TTL en secondes (facultatif)")]] },
  ZONE: { label: _("Domaine entier vers une adresse"), fields: () => [["name", _("Domaine"), _("Répond pour ce domaine et tous ses sous-domaines.")], ["ip", _("Adresse IP"), _("Vide : le domaine n'existe pas (blocage).")]] },
  TXT: { label: _("Texte (TXT)"), fields: () => [["name", _("Nom")], ["text", _("Texte"), _("Une chaîne par ligne.")]] },
  SRV: { label: _("Service réseau (SRV)"), fields: () => [["name", _("Nom"), _("Exemple : _ldap._tcp.domaine")], ["target", _("Machine")], ["port", _("Port")], ["priority", _("Priorité (facultatif)")], ["weight", _("Poids (facultatif)")]] },
  MX: { label: _("Courrier (MX)"), fields: () => [["name", _("Domaine")], ["target", _("Serveur de courrier")], ["priority", _("Priorité (facultatif)")]] },
  PTR: { label: _("Adresse inverse (PTR)"), fields: () => [["name", _("Adresse IP"), _("Inutile pour un enregistrement A : dnsmasq crée l'inverse tout seul.")], ["target", _("Nom")]] },
};

async function pageDns(root, page) {
  let data, filter = "tous";
  const sort = { key: "name", dir: 1 };
  const search = h("input", { type: "search", placeholder: _("Nom, adresse, cible"), "aria-label": _("Filtrer les enregistrements"), oninput: () => drawTable() });
  const head = h("div", { class: "entete" }), table = h("div", { class: "cadre" });
  const kinds = choice(() => {
    const n = {};
    data.records.forEach((r) => { n[r.type] = (n[r.type] || 0) + 1; });
    const warn = data.records.filter((r) => r.warn.length).length;
    return [["tous", _("Tous {0}", data.records.length)], ...Object.entries(n).sort((a, b) => b[1] - a[1]).map(([t, c]) => [t, `${TYPE_LABEL[t] || t} ${c}`]),
      ...(warn ? [["warn", _("À vérifier {0}", warn)]] : [])];
  }, () => filter, (v) => { filter = v; drawTable(); });

  page.refresh = async () => {
    data = await api("dns");
    if (filter !== "tous" && filter !== "warn" && !data.records.some((r) => r.type === filter)) filter = "tous";
    draw();
  };
  data = await api("dns");
  root.append(head, testBox(), h("div", { class: "outils" }, search, kinds,
    canPublish(data) && h("button", { class: "btn fort", icon: "waypoints", onclick: () => serviceForm(data, {}) }, _("Publier un service")),
    h("button", { class: canPublish(data) ? "btn ecrit" : "btn fort", icon: "plus", onclick: () => recordForm(data, {}) }, _("Ajouter un enregistrement"))), table);
  kinds.draw();
  draw();
  every(page, 30, page.refresh);

  function draw() {
    head.replaceChildren(h("div", {}, h("h1", {}, data.domain || "DNS"),
      !data.domain && h("p", {}, _("Aucun domaine local défini dans les réglages."))));
    kinds.draw();
    drawTable();
  }

  function drawTable() {
    const q = search.value.trim().toLowerCase();
    const rows = data.records.filter((r) => (filter === "tous" || (filter === "warn" ? r.warn.length : r.type === filter)) &&
      (!q || [r.name, r.value, r.note].some((x) => x && x.toLowerCase().includes(q))));
    // Tri sur le nom sans le domaine : « n8n » et « n8n.ip » se suivent.
    const short = (r) => (data.domain && r.name.endsWith("." + data.domain) ? r.name.slice(0, -data.domain.length - 1) : r.name);
    const val = { name: short, type: (r) => r.type + r.name, value: (r) => (/^\d+(\.\d+){3}$/.test(r.value) ? String(ipNum(r.value)).padStart(12, "0") : r.value) }[sort.key];
    rows.sort((a, b) => sort.dir * val(a).localeCompare(val(b), LANG, { numeric: sort.key === "name" }));
    if (!rows.length) {
      table.replaceChildren(h("p", { class: "vide" }, q || filter !== "tous" ? _("Aucun enregistrement ne correspond.") : _("Aucun enregistrement local. Ajoutez-en un pour donner un nom à une machine.")));
      return;
    }
    const shown = rows.slice(0, 400);
    table.replaceChildren(h("table", {}, sortable([["name", _("Nom")], ["type", _("Type")], ["value", _("Valeur")], [null, _("Déclaré dans")], [null, ""]], sort, drawTable),
      h("tbody", {}, shown.map(row))));
    if (rows.length > shown.length) table.append(h("p", { class: "vide" }, _("{0} autres enregistrements : affinez la recherche.", rows.length - shown.length)));
  }

  function row(r) {
    const twin = r.direct_id && data.records.find((x) => x.id === r.direct_id), v = r.service;
    const ip = v ? v.ip : r.type === "A" ? (r.fields.ip || "").split(",")[0].trim() : r.type === "DHCP" ? r.value : "";
    return h("tr", { oncontextmenu: ip && !ip.includes(":") && ((e) => addressMenu(e, ip)) },
      h("td", {}, r.type === "ZONE" && "*.", nameNode(r.name, data.domain), r.pending && h("span", { class: "marque attente" }, _("en attente")),
        r.note && h("span", { class: "sous" }, r.note)),
      h("td", {}, h("span", { class: "marque" }, TYPE_LABEL[r.type] || (r.fields.ip6 && !r.fields.ip ? "AAAA" : r.type))),
      h("td", { class: "num" }, nameNode(r.value, data.domain),
        twin && h("span", { class: "sous" }, _("en direct : {0} ({1})", twin.value, shortName(twin.name, data.domain))),
        v && v.npm && h("span", { class: "sous" }, _("{0} envoie vers {1}", v.label, npmTarget(v.npm))),
        r.direct_name && !twin && h("span", { class: "sous ecrit" }, _("pas d'accès direct, "),
          h("button", { class: "lien", onclick: () => serviceForm(data, { service: v, addDirect: true }) }, _("l'ajouter"))),
        r.warn.map((w) => h("span", { class: "avert" }, w))),
      h("td", { class: "petit faible" }, r.type === "NPM" ? r.file : r.file ? [_("{0}, ligne {1}", r.file.split("/").pop(), r.line), r.proxmox && h("span", { class: "sous" }, _("écrite par Proxmox"))] : _("bail en cours")),
      h("td", { class: "actions" }, r.type === "NPM" ? h("button", { class: "lien", onclick: () => serviceForm(data, { service: v }) }, _("Ajouter au DNS")) : r.proxmox ? h("button", { class: "lien", onclick: () => adoptHosts(r.file) }, _("Rendre modifiable")) : !r.readonly && [
        r.full && h("button", { class: "lien", onclick: async () => {
          try { await api("dns", { id: r.id, type: r.type, fields: { ...r.fields, name: r.full, note: r.note } }); await reload(); } catch (e) { showError(e); }
        } }, _("Ajouter le domaine")),
        h("button", { class: "lien", onclick: () => (v ? serviceForm(data, { service: v }) : recordForm(data, { record: r })) }, _("Modifier")),
        h("button", { class: "lien danger", onclick: () => (v ? dropService(v, data) : dropRecord(r)) }, _("Supprimer"))]));
  }
}

/** Proxmox réécrit une partie de /etc/hosts à chaque démarrage : dnsmasq reprend ces noms et cesse de lire le fichier. */
function adoptHosts(path) {
  confirmDialog({ title: _("Ne plus lire {0} ?", path), danger: false, action: _("Reprendre les noms"), working: _("Vérification…"),
    text: _("Les noms du réseau écrits dans {0} passent dans la configuration de dnsmasq : ils répondent comme avant, et se modifient ici. ", path) +
      _("Le fichier lui-même ne change pas : Proxmox peut continuer à le réécrire, cela n'a plus d'effet sur votre DNS. À appliquer ensuite, comme toute modification."),
    run: async () => { await api("settings/hosts", { used: false }); toast(_("Changement mis en attente.")); await reload(); } });
}

function recordForm(data, { record, fields }) {
  let kind = record ? record.type : "A";
  const values = { ...(record ? record.fields : fields || {}), note: record ? record.note : "" };
  const zone = h("div", { class: "champs", id: "champs" });
  let inputs = {};
  const draw = () => {
    inputs = {};
    const spec = DNS_FORMS[kind].fields(data);
    zone.replaceChildren(...[...spec, ["note", _("Note (facultatif)")]].map(([key, label, hint]) => {
      inputs[key] = key === "text" ? h("textarea", { rows: "3", value: values[key] || "" }) : h("input", { value: values[key] || "", autocomplete: "off", spellcheck: "false" });
      const answer = key === "name" && ["A", "CNAME", "TXT", "SRV", "MX"].includes(kind) && h("small", {});
      const show = () => {
        const typed = inputs[key].value.trim().toLowerCase(), full = record && typed === record.fields.name.toLowerCase() ? typed : completeName(typed, data);
        const outside = data.domain && full && full !== data.domain && !full.endsWith("." + data.domain);
        answer.className = outside ? "avert" : "";
        answer.textContent = full ? (outside ? _("Répondra à {0}, sans {1}.", full, data.domain) : _("Répondra à {0}.", full)) : "";
      };
      inputs[key].addEventListener("input", () => { values[key] = inputs[key].value; if (answer) show(); });
      if (answer) show();
      return h("label", { class: "champ" }, h("span", {}, label), inputs[key], hint && h("small", {}, hint), answer);
    }));
  };
  const select = h("select", { onchange: () => { kind = select.value; draw(); } },
    Object.entries(DNS_FORMS).map(([id, f]) => h("option", { value: id, selected: id === kind }, f.label)));
  draw();
  formDialog({
    title: record ? _("Modifier {0}", record.name) : _("Ajouter un enregistrement"), action: record ? _("Enregistrer") : _("Ajouter"),
    body: [!record && field(_("Type"), select), zone],
    save: async () => {
      await api("dns", { id: record ? record.id : undefined, type: kind, fields: Object.fromEntries(Object.entries(inputs).map(([k, el]) => [k, el.value])) });
      await reload();
    },
  });
  inputs.name.focus();
}

function testBox() {
  const name = h("input", { placeholder: _("Nom ou adresse IP"), "aria-label": _("Nom à tester"), autocomplete: "off", spellcheck: "false" });
  const type = h("select", { "aria-label": _("Type") }, ["A", "AAAA", "CNAME", "TXT", "MX", "SRV", "PTR"].map((t) => h("option", {}, t)));
  const out = h("output", { hidden: true });
  const go = h("button", { class: "btn" }, _("Tester"));
  return h("div", { class: "test" }, h("form", { onsubmit: (e) => {
    e.preventDefault();
    if (!name.value.trim()) return name.focus();
    busy(go, "…", async () => {
      out.hidden = false;
      try {
        const r = await api("dns/query", { name: name.value, type: type.value });
        const why = { NXDOMAIN: _("Ce nom n'existe pas."), REFUSED: _("dnsmasq refuse : aucun serveur en amont pour ce nom."), SERVFAIL: _("Le serveur en amont a échoué.") }[r.rcode];
        out.replaceChildren(...[h("span", { class: "faible petit" }, `${r.local ? _("Réponse locale") : _("Réponse venue d'un serveur en amont ou du cache")}, ${r.ms} ms`),
          h("ul", {}, r.answers.length ? r.answers.map((a) => h("li", {}, a.name, " ", h("span", { class: "marque" }, a.type), " ", h("strong", { class: "num" }, a.value)))
            : h("li", {}, why || _("Le nom existe, mais sans enregistrement {0}.", r.type))),
          r.why && h("p", { class: "avert" }, r.why),
          ...r.others.map((o) => h("p", { class: o.same ? "faible petit" : "avert petit" }, _("Autre serveur DNS donné par le DHCP, {0} :", o.name ? `${o.name} (${o.server})` : o.server) + " "
            + (o.same ? _("même réponse.") : !o.rcode ? _("pas de réponse depuis ce serveur.") : o.values.length ? _("il répond {0}.", o.values.join(", ")) : _("il ne connaît pas ce nom. Les appareils qui l'utilisent ne le trouveront pas.")))),
          ...(!r.why && r.answers.length && r.others.every((o) => o.same) ? [h("p", { class: "faible petit" }, _("Si un appareil ne le trouve pas quand même, il garde sans doute une ancienne réponse (videz son cache DNS) ou utilise un DNS privé."))] : [])].filter(Boolean));
      } catch (err) { out.replaceChildren(h("span", { class: "avert" }, err.message)); }
    });
  } }, h("label", { class: "petit" }, _("Interroger la configuration en service")), name, type, go), out);
}

// ---------------------------------------------------------------- page Réglages

const FLAG_TEXT = {
  "domain-needed": [_("Ne pas transmettre les noms sans point"), _("Une recherche de « nas » tout court reste locale.")],
  "bogus-priv": [_("Ne pas transmettre les recherches inverses d'adresses privées"), _("Évite d'envoyer 192.168.x.x aux serveurs publics.")],
  "expand-hosts": [_("Compléter les noms du fichier hosts avec le domaine local")],
  "no-resolv": [_("Ignorer /etc/resolv.conf"), _("Seuls les serveurs listés ici sont utilisés.")],
  "strict-order": [_("Interroger les serveurs dans l'ordre de la liste")],
  "all-servers": [_("Interroger tous les serveurs à la fois et garder le plus rapide")],
  "stop-dns-rebind": [_("Rejeter les réponses publiques qui donnent une adresse privée"), _("Protège du « DNS rebinding ».")],
  "no-negcache": [_("Ne pas garder en cache les noms inexistants")],
  "localise-queries": [_("Répondre selon le réseau d'où vient la demande"), _("Utile quand un nom a une adresse par réseau.")],
  "bind-interfaces": [_("N'ouvrir le port que sur les interfaces choisies"), _("Nécessaire si un autre serveur DNS tourne sur la machine.")],
  "log-queries": [_("Noter chaque requête DNS dans le journal"), _("Pratique pour un diagnostic, bavard le reste du temps.")],
  "dhcp-authoritative": [_("Seul serveur DHCP du réseau"), _("Les appareils obtiennent leur adresse plus vite. À décocher si un autre DHCP tourne encore.")],
  "dhcp-sequential-ip": [_("Attribuer les adresses dans l'ordre")],
  "log-dhcp": [_("Détailler les échanges DHCP dans le journal")],
};

const OPTIONS = { "1": "netmask", "3": "router", "6": "dns-server", "15": "domain-name", "42": "ntp-server", "44": "netbios-ns", "66": "tftp-server", "67": "bootfile-name", "119": "domain-search", "121": "classless-static-route", "252": "252" };
const OPTION_LABEL = { router: _("Passerelle"), "dns-server": _("Serveurs DNS"), "ntp-server": _("Serveurs de temps"), "domain-name": _("Nom de domaine"), "domain-search": _("Domaines de recherche"), netmask: _("Masque réseau"), "tftp-server": _("Serveur TFTP"), "bootfile-name": _("Fichier de démarrage"), "netbios-ns": _("Serveurs WINS"), "classless-static-route": _("Routes statiques") };

const LISTEN = ["interface", "listen-address"];

async function pageSettings(root, page) {
  let s;
  const mark = () => { dirty = true; saved.hidden = true; };
  const saved = h("p", { class: "faible", hidden: true }, _("Enregistré. Appliquez les modifications pour les mettre en service."));
  const error = h("p", { class: "erreur", role: "alert", hidden: true });
  const save = h("button", { class: "btn fort", onclick: () => busy(save, _("Vérification…"), async () => {
    error.hidden = true;
    try {
      await api("settings", toSend());
      dirty = false;
      await reload();
      saved.hidden = !state.pending.labels.length;
    } catch (e) { if (!e.silent) { error.textContent = e.message; error.hidden = false; } }
  }) }, _("Enregistrer"));
  const body = h("fieldset", { class: "reglages", disabled: !canEdit() });
  root.append(h("div", { class: "entete" }, h("div", {}, h("h1", {}, _("Réglages")), h("p", {}, _("Lus dans vos fichiers actuels. Seules les lignes que vous changez sont réécrites.")))),
    body, h("div", { class: "enregistrer" }, save, saved, error));
  page.refresh = async () => { if (dirty) return; s = await api("settings"); prepare(); draw(); };

  /** Écoute : « a,b » sur une ligne devient deux menus. À l'enregistrement, on rend une ligne que personne n'a touchée telle quelle. */
  function prepare() {
    delete s.flags["no-hosts"];                    // réglé à part, voir hostsText
    for (const key of LISTEN) s.lists[key] = s.lists[key].flatMap((x) => x.value.split(",").map((v) => ({ value: v.trim(), from: x })));
  }
  function toSend() {
    const lists = { ...s.lists };
    for (const key of LISTEN) {
      const groups = new Map();
      for (const x of s.lists[key].filter((i) => i.value)) groups.set(x.from || x, [...(groups.get(x.from || x) || []), x.value]);
      lists[key] = [...groups].map(([from, values]) => (from.id ? { id: from.id, value: values.join() === from.value.split(",").map((v) => v.trim()).join() ? from.value : values.join() } : { value: values[0] }));
    }
    return { flags: s.flags, scalars: s.scalars, lists };
  }

  const flags = (...keys) => h("div", { class: "corps" }, keys.map((k) => h("label", { class: "coche" },
    h("input", { type: "checkbox", checked: s.flags[k], onchange: (e) => { s.flags[k] = e.target.checked; mark(); } }),
    h("span", {}, h("span", {}, FLAG_TEXT[k][0], " ", h("code", {}, k)), FLAG_TEXT[k][1] && h("span", { class: "petit faible" }, FLAG_TEXT[k][1])))));
  const scalar = (k, label, hint, attrs) => field(label, h("input", { ...attrs, value: s.scalars[k], oninput: (e) => { s.scalars[k] = e.target.value; mark(); } }), hint);

  /** Liste éditable : chaque colonne est [clé, titre, classe, indication, type de champ]. */
  function list(key, columns, blank, addLabel) {
    const box = h("div", {});
    const redraw = () => {
      const items = s.lists[key];
      box.replaceChildren(
        items.some((i) => !("raw" in i)) && columns.length > 1 ? h("div", { class: "entetes" }, columns.map((c) => h("span", { class: c[2] || "" }, c[1])), h("span", { class: "bout" })) : "",
        ...items.map((item, i) => h("div", { class: "ligne" },
          ("raw" in item ? [["raw", _("Directive complète"), "mono"]] : columns).map((c) => c[4] ? c[4](item)
            : h("input", { class: c[2] || "", "aria-label": c[1], placeholder: c[3] || "", value: item[c[0]] || "", autocomplete: "off", spellcheck: "false", oninput: (e) => { item[c[0]] = e.target.value; mark(); } })),
          h("button", { class: "lien danger", type: "button", onclick: () => { items.splice(i, 1); mark(); redraw(); } }, _("Retirer")))),
        h("button", { class: "lien", type: "button", onclick: () => { items.push({ ...blank }); mark(); redraw(); box.querySelector(".ligne:last-of-type input, .ligne:last-of-type select").focus(); } }, addLabel));
    };
    redraw();
    return box;
  }

  function optionSelect(item) {
    const id = (item.option || "").replace(/^option:/, "");
    const name = OPTIONS[id] || id;
    const known = name in OPTION_LABEL;
    return h("select", { "aria-label": _("Option"), onchange: (e) => {
      if (e.target.value === "autre") {
        const v = prompt(_("Numéro de l'option DHCP (1 à 254)"), id);
        if (v) item.option = v.trim();
        e.target.replaceWith(optionSelect(item));
      } else item.option = "option:" + e.target.value;
      mark();
    } }, !item.option && h("option", { value: "", selected: true, disabled: true }, _("Choisir…")),
      Object.entries(OPTION_LABEL).map(([v, l]) => h("option", { value: v, selected: v === name }, l)),
      !known && item.option && h("option", { value: id, selected: true }, /^\d+$/.test(id) ? _("Option {0}", id) : id), h("option", { value: "autre" }, _("Autre numéro…")));
  }

  /** Menu des interfaces de cette machine, ou de leurs adresses. Une valeur que la machine n'a pas reste affichée, et signalée. */
  function listenSelect(key) {
    const bare = (a) => a.split("/")[0], cards = s.cards;
    const options = key === "interface" ? cards.map((c) => [c.name, _("{0} : {1}", c.name, c.addresses.map(bare).join(", ") || _("sans adresse")) + (c.up ? "" : _(", éteinte"))])
      : cards.flatMap((c) => c.addresses.map((a) => [bare(a), `${bare(a)} (${c.name})`]));
    const what = key === "interface" ? _("Interface") : _("Adresse d'écoute");
    return function select(item) {
      const known = !item.value || options.some(([v]) => v === item.value) || item.value.includes("*");
      return h("select", { "aria-label": what, class: known ? "" : "absente", onchange: (e) => {
        if (e.target.value === " ") {
          const v = prompt(key === "interface" ? _("Nom de l'interface (eth* : toutes celles qui commencent par eth)") : _("Adresse IP de cette machine"), item.value);
          if (v) item.value = v.trim();
          e.target.replaceWith(select(item));
        } else { item.value = e.target.value; e.target.classList.remove("absente"); }
        mark();
      } }, !item.value && h("option", { value: "", selected: true, disabled: true }, _("Choisir…")), options.map(([v, l]) => h("option", { value: v, selected: v === item.value }, l)),
      item.value && !options.some(([v]) => v === item.value) && h("option", { value: item.value, selected: true }, known ? item.value : _("{0} : absente de cette machine", item.value)), h("option", { value: " " }, _("Autre…")));
    };
  }

  function hostsText() {
    const { path, used, names } = s.hosts, count = (list) => list.map((x) => `${x.names[0]} (${x.ip})`).join(", ");
    const pve = names.filter((x) => x.proxmox), own = names.filter((x) => !x.proxmox);
    const act = (label, run) => h("div", {}, h("button", { class: "lien", type: "button", onclick: run }, label));
    // Ces deux boutons enregistrent tout de suite : une saisie en cours sur la page serait perdue de vue.
    const free = (run) => () => (dirty ? showError(new Error(_("Enregistrez d'abord les changements de cette page.")), _("Changements non enregistrés")) : run());
    if (!used) return [h("p", {}, _("dnsmasq ne lit pas {0}. Les noms du réseau sont dans sa propre configuration, page DNS ; ce que Proxmox écrit dans ce fichier n'a aucun effet sur eux.", path)),
      act(_("Le lire de nouveau"), free(async () => { try { await api("settings/hosts", { used: true }); await reload(); } catch (e) { showError(e); } }))];
    return [h("p", {}, names.length ? _("dnsmasq lit {0} et répond aux noms qu'il contient.", path) : _("dnsmasq lit {0}, qui ne contient aucun nom du réseau.", path)),
      pve.length > 0 && h("p", {}, _("Écrit par Proxmox à chaque démarrage du conteneur : {0}. À la main, ces lignes seraient perdues.", count(pve))),
      own.length > 0 && h("p", {}, _("Autres noms : {0}.", count(own))),
      act(names.length ? _("Reprendre ces noms dans dnsmasq et ne plus lire le fichier") : _("Ne plus lire ce fichier"), free(() => adoptHosts(path)))];
  }

  function draw() {
    const section = (title, text, ...kids) => h("section", {}, h("div", {}, h("h2", {}, title), text && h("p", {}, text)), h("div", { class: "corps" }, kids));
    body.replaceChildren(
      section(_("Domaine local"), _("Le nom commun à vos machines."),
        scalar("domain", _("Domaine"), _("Ajouté aux noms des baux DHCP et aux noms courts.")), flags("expand-hosts", "localise-queries")),
      section(_("Fichier hosts"), _("Les noms que cette machine connaît d'elle-même."), hostsText()),
      section(_("Serveurs DNS en amont"), _("À qui dnsmasq demande ce qu'il ne connaît pas."),
        list("server", [["domain", _("Pour le domaine (vide : tous)"), "", _("tous")], ["addr", _("Serveur (vide : jamais transmis)"), "", _("jamais transmis")]], { domain: "", addr: "" }, _("Ajouter un serveur")),
        flags("no-resolv", "strict-order", "all-servers", "domain-needed", "bogus-priv", "stop-dns-rebind")),
      section(_("Cache"), null, scalar("cache-size", _("Nombre de noms gardés en cache"), _("150 par défaut. 0 désactive le cache."), { inputmode: "numeric" }),
        scalar("local-ttl", _("TTL des noms locaux, en secondes"), _("0 par défaut : les appareils redemandent à chaque fois."), { inputmode: "numeric" }), flags("no-negcache")),
      section(_("Plages DHCP"), _("Adresses attribuées automatiquement aux appareils sans bail fixe."),
        list("dhcp-range", [["start", _("Début")], ["end", _("Fin")], ["mask", _("Masque"), "", _("automatique")], ["lease", _("Durée"), "etroit", "1h"]],
          { start: "", end: "", mask: "255.255.255.0", lease: "12h", set: "", tag: "" }, _("Ajouter une plage")),
        scalar("dhcp-lease-max", _("Nombre maximal de baux"), _("1000 par défaut."), { inputmode: "numeric" }), flags("dhcp-authoritative", "dhcp-sequential-ip")),
      section(_("Options envoyées aux appareils"), _("Avec une étiquette, l'option ne concerne que les baux fixes qui la portent. Exemple : un autre serveur DNS pour certains téléphones."),
        list("dhcp-option", [["option", _("Option"), "", "", optionSelect], ["value", _("Valeur"), "", "192.168.1.1"], ["tag", _("Étiquette"), "etroit", _("tous")]], { option: "", value: "", tag: "" }, _("Ajouter une option"))),
      section(_("Écoute"), _("Sur quelles interfaces dnsmasq répond. Une erreur ici peut couper le service : l'ancienne configuration est alors remise automatiquement."),
        h("div", {}, h("strong", {}, _("Interfaces")), h("p", { class: "petit faible" }, _("dnsmasq suit l'interface, même si son adresse change. C'est le choix habituel.")),
          list("interface", [["value", _("Interface"), "", "", listenSelect("interface")]], { value: "" }, _("Ajouter une interface"))),
        h("div", {}, h("strong", {}, _("Adresses")), h("p", { class: "petit faible" }, _("Pour ne répondre que sur une adresse précise.")),
          list("listen-address", [["value", _("Adresse d'écoute"), "", "", listenSelect("listen-address")]], { value: "" }, _("Ajouter une adresse"))),
        !s.lists.interface.length && !s.lists["listen-address"].length && h("p", {}, _("Rien de choisi : dnsmasq répond sur toutes les interfaces.")),
        scalar("port", _("Port DNS"), _("53 par défaut. 0 coupe le DNS et ne garde que le DHCP."), { inputmode: "numeric" }), flags("bind-interfaces")),
      section(_("Journal"), null, flags("log-queries", "log-dhcp")));
  }

  await page.refresh();
}


/** Ce qu'une tuile peut afficher : son titre (les trois premiers), et la ligne du dessous. */
const LABELS = { dns: _("Nom DNS"), fqdn: _("Nom complet (FQDN)"), product: _("Produit"), auto: _("Automatique : le produit, sinon le nom complet"), none: _("Rien") };

/** Colonnes, lignes et taille des tuiles, et ce qu'elles affichent d'office. `preview` montre la grille pendant la saisie ; appelé avec null, il revient à ce qui est enregistré. */
function gridForm(g, labels, { preview = () => {}, done }) {
  const pick = (now, kinds) => h("select", {}, kinds.map((k) => h("option", { value: k, selected: k === now }, LABELS[k])));
  const top = pick(labels.top, ["dns", "fqdn", "product"]), sub = pick(labels.sub, ["auto", "dns", "fqdn", "product", "none"]);
  const LIMITS = { columns: [1, 20], rows: [1, 20], width: [100, 800], height: [60, 800] };
  const read = () => Object.fromEntries(Object.entries(inputs).map(([k, el]) => [k, el.value.trim()]));
  const show = () => {
    const now = Object.fromEntries(Object.entries(read()).map(([k, v]) => [k, +v || 0]));
    if (Object.entries(LIMITS).every(([k, [low, high]]) => !now[k] || (now[k] >= low && now[k] <= high))) preview(now);
  };
  const inputs = Object.fromEntries(Object.entries(LIMITS).map(([k, [min, max]]) => [k, h("input", { type: "number", min, max, step: k === "width" || k === "height" ? 10 : 1, value: g[k] || "", placeholder: _("automatique"), oninput: show })]));
  const d = formDialog({ title: _("Disposition de l'accueil"), action: _("Enregistrer"), body: [
    h("p", {}, _("Un champ vide laisse HomeNetwork choisir. Sur un téléphone, l'accueil reste sur une colonne.")),
    h("div", { class: "deux" }, field(_("Colonnes"), inputs.columns, _("Moins si l'écran est trop étroit.")), field(_("Lignes"), inputs.rows, _("Les tuiles en trop passent sur une autre feuille, sous la grille.")),
      field(_("Largeur d'une colonne, en pixels"), inputs.width, _("Entre 100 et 800.")), field(_("Hauteur d'une ligne, en pixels"), inputs.height, _("Entre 60 et 800. À partir de 140, l'icône passe au-dessus du nom."))),
    h("fieldset", { class: "cases seule" }, h("legend", {}, _("Texte des tuiles")), field(_("Titre"), top), field(_("Sous le titre"), sub, _("Chaque tuile peut avoir le sien : crayon de la tuile. Quand le produit n'est pas reconnu, le nom prend sa place.")))],
  extra: h("button", { class: "btn gauche", type: "button", onclick: () => { Object.values(inputs).forEach((el) => { el.value = ""; }); show(); } }, _("Tout automatique")),
  save: async () => { await api("dashboard/grid", { ...read(), top: top.value, sub: sub.value }); await done(); } });
  d.addEventListener("close", () => preview(null));
}

// ---------------------------------------------------------------- page Fichiers

async function pageFiles(root, page) {
  let files = [], open = null, unlocked = null;      // un seul fichier déverrouillé à la fois
  const list = h("ul", {}), right = h("div", {});
  root.append(h("div", { class: "entete" }, h("div", {}, h("h1", {}, _("Fichiers")),
    h("p", {}, _("Pour les directives que les autres pages n'affichent pas. dnsmasq vérifie le fichier avant de l'accepter.")))),
    h("div", { class: "fichiers" }, list, right));
  page.refresh = async () => {
    files = (await api("files")).files;
    draw();
    if (!dirty && open) await show(open);
  };
  await page.refresh();
  if (files[0]) await show(files[0].path);

  function draw() {
    list.replaceChildren(...files.map((f) => h("li", {}, h("button", { "aria-current": f.path === open ? "true" : null, onclick: () => {
      if (dirty && !confirm(_("Ce fichier a des changements non enregistrés. Les perdre ?"))) return;
      dirty = false; unlocked = null;
      show(f.path).catch(showError);
    } }, f.path, f.pending && h("span", { class: "marque attente" }, _("en attente")),
      h("span", { class: "petit faible" }, h("br"), plural(f.active, _("ligne active"), _("lignes actives")))))));
  }

  async function show(path) {
    const f = await api("file?path=" + encodeURIComponent(path));
    open = path;
    draw();
    const nums = h("pre", { class: "nos mono", "aria-hidden": "true" });
    const number = () => { nums.textContent = Array.from({ length: area.value.split("\n").length }, (x0, i) => i + 1).join("\n"); };
    const area = h("textarea", { class: "code", spellcheck: "false", "aria-label": path, value: f.text, wrap: "off", readonly: !canEdit() || unlocked !== path,
      oninput: () => { dirty = true; number(); }, onscroll: () => { nums.scrollTop = area.scrollTop; } });
    const error = h("p", { class: "erreur", role: "alert", hidden: true });
    const save = h("button", { class: "btn fort", onclick: () => busy(save, _("Vérification…"), async () => {
      error.hidden = true;
      try { await api("file", { path, sha: f.sha, text: area.value }); dirty = false; unlocked = null; toast(_("Enregistré dans les modifications en attente.")); await reload(); } catch (e) {
        if (e.silent) return;
        error.textContent = e.message; error.hidden = false;
        // « (ligne 25 de …) » : on place le curseur sur la ligne fautive.
        const m = /ligne (\d+) de (\S+)\)/.exec(e.message);
        if (m && m[2] === path) {
          const lines = area.value.split("\n"), at = lines.slice(0, m[1] - 1).join("\n").length + (m[1] > 1 ? 1 : 0);
          area.focus(); area.setSelectionRange(at, at + lines[m[1] - 1].length);
          area.scrollTop = Math.max(0, (m[1] - 8) * parseFloat(getComputedStyle(area).lineHeight));
        }
      }
    }) }, _("Enregistrer"));
    number();
    right.replaceChildren(h("div", { class: "editeur" }, nums, area), h("div", { class: "enregistrer" },
      unlocked === path ? [save, h("button", { class: "btn", onclick: () => {
        if (dirty && !confirm(_("Ce fichier a des changements non enregistrés. Les perdre ?"))) return;
        dirty = false; unlocked = null;
        show(path).catch(showError);
      } }, _("Verrouiller"))] : [h("button", { class: "btn", icon: "lock-open", onclick: async () => {
        unlocked = path;
        await show(path).catch(showError);
        right.querySelector("textarea").focus();
      } }, _("Déverrouiller")), h("span", { class: "faible" }, _("Fichier protégé contre les modifications involontaires."))], error));
    right.firstChild.classList.toggle("verrouille", area.readOnly);
  }
}

// ---------------------------------------------------------------- page Service

async function pageService(root, page) {
  const facts = h("dl", { class: "faits" }), actions = h("div", { class: "outils ecrit" });
  const log = h("pre", { class: "journal", tabindex: "0", "aria-label": _("Journal de dnsmasq") });
  const filter = h("input", { type: "search", placeholder: _("Filtrer le journal"), "aria-label": _("Filtrer le journal"), oninput: () => drawLog() });
  let text = "", queries = false;
  const more = h("button", { class: "btn ecrit", hidden: true, onclick: async () => { queries = !queries; await page.refresh().catch(showError); log.scrollTop = log.scrollHeight; } });
  root.append(...[h("div", { class: "entete" }, h("div", {}, h("h1", {}, _("Service")))), facts, actions,
    canEdit() && h("div", { class: "volets" }, packageBox(), updateBox(), alertBox(), configBox(), diagnosticBox()),
    h("div", { class: "outils journal-tete" }, h("h2", {}, _("Journal")), filter, more), log].filter(Boolean));

  function drawLog() {
    const q = filter.value.trim().toLowerCase(), bottom = log.scrollTop + log.clientHeight >= log.scrollHeight - 20;
    log.textContent = (q ? text.split("\n").filter((l) => l.toLowerCase().includes(q)).join("\n") : text) || _("Rien dans le journal.");
    if (bottom) log.scrollTop = log.scrollHeight;
  }
  page.refresh = async () => {
    const [j, c] = await Promise.all([api("journal?lines=500" + (queries ? "&queries=1" : "")), api("cache")]);
    const s = state.service, asked = c.available ? c.hits + c.misses : 0;
    facts.replaceChildren(...[
      [_("État"), h("span", { class: "voyant" + (s.active ? "" : " arret"), title: s.active && s.since ? _("Depuis le {0}", dateTime(s.since)) : null },
        !s.active ? _("Arrêté ({0})", s.state) : s.since ? _("En service depuis {0}", duration(Date.now() / 1000 - s.since)) : _("En service"))],
      [_("Machine"), state.host], ["dnsmasq", state.dnsmasq ? _("Version {0}", state.dnsmasq) : _("version inconnue")],
      c.available && [_("Depuis le démarrage"), asked ? _("{0}, dont {1} % répondues sans serveur en amont", plural(asked, _("requête"), _("requêtes")), Math.round(100 * c.hits / asked)) : _("aucune requête")],
      c.available && [_("Cache"), _("{0} noms au maximum, {1} faute de place", c.cachesize, plural(c.evictions, _("nom évincé"), _("noms évincés")))],
      j.file && [_("Journal"), `${j.file}, ${fileSize(j.size)}`],
    ].filter(Boolean).flatMap(([k, v]) => [h("dt", {}, k), h("dd", {}, v)]));
    actions.replaceChildren(...(s.active
      ? [h("button", { class: "btn", icon: "rotate-cw", onclick: askRestart }, _("Redémarrer")), h("button", { class: "btn danger", onclick: () => confirmDialog({
        title: _("Arrêter dnsmasq ?"), action: _("Arrêter"), working: _("Arrêt…"),
        text: _("Le réseau n'aura plus de DNS ni de DHCP. Gardez cette page ouverte : elle reste joignable par l'adresse IP du serveur, plus par son nom."),
        run: async () => { await api("service/stop", {}); toast(_("dnsmasq est arrêté.")); await reload(); } }) }, _("Arrêter"))]
      : [h("button", { class: "btn fort", icon: "play", onclick: (e) => control(e.currentTarget, "start") }, _("Démarrer"))]));
    text = j.text;
    more.hidden = !j.hidden && !queries;
    more.textContent = queries ? _("Masquer les requêtes DNS") : _("Voir les requêtes DNS");
    drawLog();
  };
  await page.refresh();
  log.scrollTop = log.scrollHeight;
  every(page, 5, page.refresh);
}

/** Dossier de diagnostic : on le relit avant de le télécharger. */
const fileSize = (n) => (n < 1e6 ? _("{0} Ko", Math.ceil(n / 1e3)) : n < 1e9 ? _("{0} Mo", Math.round(n / 1e6)) : _("{0} Go", (n / 1e9).toLocaleString(LOCALE, { maximumFractionDigits: 1 })));

function download(blob, name) {
  const url = URL.createObjectURL(blob);
  h("a", { href: url, download: name }).click();
  setTimeout(() => URL.revokeObjectURL(url), 60000);
}

/** Réglages d'envoi des fournisseurs courants : serveur, port, chiffrement, et s'ils demandent un « mot de passe d'application ». */
const MAILERS = [["Gmail", "smtp.gmail.com", 587, "starttls", true], ["Yahoo", "smtp.mail.yahoo.com", 465, "tls", true], ["iCloud", "smtp.mail.me.com", 587, "starttls", true], ["Orange", "smtp.orange.fr", 465, "tls"],
  ["Free", "smtp.free.fr", 587, "starttls"], ["OVH", "ssl0.ovh.net", 465, "tls"], ["Infomaniak", "mail.infomaniak.com", 465, "tls"], ["IONOS", "smtp.ionos.fr", 465, "tls"]];
const CHANNEL_TITLE = { ntfy: () => "ntfy", mail: () => _("E-mail"), webhook: () => _("Webhook (n8n…)") };

/** Les canaux d'alerte : une case ouvre les réglages de chacun, qui s'essaient sans être enregistrés. `only` : un seul canal, sans case. Sert à la page Notifications et à la configuration guidée. */
function alertFields(a, only = "") {
  const line = (value, props) => h("input", { value: value === undefined || value === null ? "" : String(value), autocomplete: "off", spellcheck: "false", ...props });
  const secret = (known) => h("input", { type: "password", autocomplete: "new-password", "data-bwignore": "true", "data-1p-ignore": "true", "data-lpignore": "true", placeholder: known ? _("Inchangé") : "" });      // un gestionnaire de mots de passe y mettrait celui de HomeNetwork
  const pick = (value, options) => h("select", {}, options.map(([id, label]) => h("option", { value: id, selected: String(id) === String(value) }, label)));
  const row = (...kids) => h("div", { class: "deux" }, kids);
  const { ntfy: n, mail: m, webhook: w } = a.channels;

  const forms = {
    ntfy() {
      const url = line(n.url, { inputmode: "url", placeholder: _("https://ntfy.exemple.fr") }), topic = line(n.topic, { placeholder: "homenetwork" }), user = line(n.user), key = secret(n.secret);
      const auth = pick(n.auth, [["none", _("Aucune")], ["token", _("Jeton d'accès")], ["password", _("Nom et mot de passe")]]);
      const priority = pick(n.priority, [[3, _("Normale")], [4, _("Haute")], [5, _("Urgente")]]);
      const userRow = field(_("Nom du compte"), user), keyRow = field("", key), label = keyRow.firstChild;
      const draw = () => { userRow.hidden = auth.value !== "password"; keyRow.hidden = auth.value === "none"; key.type = auth.value === "token" ? "text" : "password"; key.autocomplete = auth.value === "token" ? "off" : "new-password"; label.textContent = auth.value === "token" ? _("Jeton d'accès") : _("Mot de passe"); };
      auth.addEventListener("change", () => { key.value = ""; draw(); });
      draw();
      return { data: () => ({ url: url.value, topic: topic.value, auth: auth.value, user: user.value, secret: key.value, priority: +priority.value }), body: [
        row(field(_("Adresse du serveur"), url, _("Son adresse directe marche même si le reverse proxy est en panne.")), field(_("Sujet"), topic, _("Celui auquel votre téléphone est abonné."))),
        row(field(_("Connexion"), auth), field(_("Priorité des pannes"), priority)), userRow, keyRow] };
    },
    mail() {
      const known = MAILERS.find((x) => x[1] === m.host);
      const maker = pick(known ? known[0] : "", [["", _("Autre serveur")], ...MAILERS.map(([name]) => [name, name])]);
      const host = line(m.host, { placeholder: _("smtp.exemple.fr"), autocapitalize: "none" }), port = line(m.port, { inputmode: "numeric", maxlength: "5" });
      const security = pick(m.security, [["tls", _("TLS (port 465)")], ["starttls", _("STARTTLS (port 587)")], ["none", _("Aucun")]]);
      const user = line(m.user, { autocapitalize: "none" }), key = secret(m.secret), sender = line(m.sender, { inputmode: "email", autocapitalize: "none", placeholder: _("moi@exemple.fr") }), to = line(m.to.join(", "), { inputmode: "email", autocapitalize: "none" });
      const clear = h("p", { class: "avertissement" }, _("Sans chiffrement, le message et le mot de passe circulent en clair. À réserver à un serveur de votre réseau."));
      const hint = h("small", {}), keyRow = field(_("Mot de passe"), key);
      keyRow.append(hint);
      const draw = () => { const x = MAILERS.find((y) => y[0] === maker.value); clear.hidden = security.value !== "none"; hint.textContent = x && x[4] ? _("{0} demande un « mot de passe d'application », à créer dans votre compte, réglages de sécurité.", x[0]) : ""; };
      maker.addEventListener("change", () => { const x = MAILERS.find((y) => y[0] === maker.value); if (x) { host.value = x[1]; port.value = x[2]; security.value = x[3]; } draw(); });
      security.addEventListener("change", () => { port.value = { tls: 465, starttls: 587, none: 25 }[security.value]; draw(); });
      user.addEventListener("change", () => { if (!sender.value && user.value.includes("@")) sender.value = user.value; if (!to.value) to.value = sender.value; });
      draw();
      return { data: () => ({ host: host.value, port: port.value, security: security.value, user: user.value, secret: key.value, sender: sender.value, to: to.value }), body: [
        row(field(_("Fournisseur"), maker), field(_("Serveur d'envoi (SMTP)"), host)), row(field(_("Chiffrement"), security), field(_("Port"), port)), clear,
        row(field(_("Identifiant"), user, _("Souvent l'adresse e-mail complète. Vide si le serveur n'en demande pas.")), keyRow),
        row(field(_("Expéditeur"), sender), field(_("Destinataires"), to, _("Séparés par des virgules.")))] };
    },
    webhook() {
      const url = line(w.url, { inputmode: "url", placeholder: "http://192.168.1.11:5678/webhook/homenetwork" });
      return { data: () => ({ url: url.value }), body: [
        field(_("Adresse du webhook"), url, _("Dans n8n : nœud « Webhook », méthode POST, copiez « Production URL », puis activez le workflow. Préférez son adresse directe, qui marche même si le reverse proxy est en panne.")),
        h("p", { class: "faible petit" }, _("Le message contient « title » et « message », prêts à être envoyés, et le détail dans « events »."))] };
    },
  };

  const tester = (id, f) => { const b = h("button", { class: "btn", type: "button", onclick: () => busy(b, _("Envoi…"), async () => { try { await api("alerts/test", { channel: id, settings: f.data() }); toast(_("Message d'essai envoyé.")); } catch (e) { showError(e, _("Essai refusé")); } }) }, _("Envoyer un essai")); return b; };
  if (only) {
    const f = forms[only]();
    return { nodes: [f.body, h("div", {}, tester(only, f))], save: () => api("alerts", { channels: { [only]: { on: true, ...f.data() } } }) };
  }
  const parts = Object.entries(forms).map(([id, make]) => {
    const on = h("input", { type: "checkbox", checked: a.channels[id].on }), f = make();
    const inside = h("div", { class: "canal-corps" }, f.body, h("div", {}, tester(id, f)));
    const draw = () => { inside.hidden = !on.checked; };
    on.addEventListener("change", draw);
    draw();
    return { id, on, f, node: h("section", { class: "canal", "data-canal": id }, h("label", { class: "coche" }, on, h("span", {}, CHANNEL_TITLE[id]())), inside) };
  });
  return { nodes: [parts.map((p) => p.node), h("p", { class: "faible petit" }, _("Tout est annoncé au départ : pannes, disque plein, nouvel appareil… Le détail se choisit ensuite, page Notifications."))],
    save: () => api("alerts", { channels: Object.fromEntries(parts.map((p) => [p.id, { on: p.on.checked, ...p.f.data() }])) }) };
}

/** Résumé des notifications, page Service : tout se règle sur leur propre page. */
function alertBox() {
  const text = h("div", { class: "envois" }), box = h("section", { class: "maj" }, h("h2", { icon: "bell" }, _("Notifications")), text, h("div", { class: "outils" }, h("a", { class: "btn", href: "#notifications" }, _("Régler les notifications"))));
  api("alerts").then((a) => {
    const used = Object.entries(a.channels).filter(([, c]) => c.on), bad = used.filter(([, c]) => c.error);
    text.replaceChildren(...[h("p", {}, used.length ? _("Envoyées par {0}.", used.map(([id]) => CHANNEL_TITLE[id]()).join(", ")) : _("HomeNetwork peut vous prévenir par ntfy, par e-mail ou par un webhook : panne d'un service, nouvel appareil, dnsmasq arrêté.")),
      ...bad.map(([id, c]) => h("p", { class: "avertissement" }, h("strong", {}, CHANNEL_TITLE[id]()), _(" : {0}.", c.error.replace(/\.$/, "")))), a.broken && h("p", { class: "erreur" }, a.broken)].filter(Boolean));
  }).catch(() => {});
  return box;
}

/** Toute la configuration dans un fichier : l'exporter d'ici, ou importer celle d'un autre serveur. */
function configBox() {
  const last = h("p", { class: "faible petit" });
  const draw = () => api("export").then((x) => { last.textContent = x.last ? _("Dernier export le {0}.", dateTime(x.last)) : _("Aucun export pour l'instant."); }).catch(() => {});
  /** Comme api(), pour ce qui n'est pas du JSON. */
  const send = async (path, options) => {
    const res = await fetch("/api/" + path, { method: "POST", ...options, headers: { "X-Requested-With": "homenetwork", "X-Language": LANG, ...options.headers } }).catch(() => { throw new Error(_("L'interface ne répond plus.")); });
    if (res.ok) return res;
    const out = await res.json().catch(() => ({}));
    if (out.confirm) { await proveMyself(out.confirm); return send(path, options); }
    if (res.status === 413) await api("me");         // sans session, les gros envois sont refusés : ramène à la page de connexion
    throw new Error(out.error || (res.status === 413 ? _("Ce fichier est trop gros pour être un export.") : _("Réponse inattendue du serveur ({0}).", res.status)));
  };
  draw();

  function exportForm() {
    const password = () => h("input", { type: "password", autocomplete: "new-password" }), a = password(), b = password();
    formDialog({ title: _("Exporter la configuration"), action: _("Exporter"), working: _("Préparation…"), body: [
      h("p", {}, _("Un fichier avec tout : dnsmasq, baux, comptes, reverse proxies, accueil, connexions SSH et historique. Vous pourrez l'importer sur ce serveur ou sur un autre.")),
      field(_("Phrase de passe"), a, _("10 caractères au minimum. Elle protège les mots de passe contenus dans le fichier : sans elle, il est inutilisable.")), field(_("Encore une fois"), b)],
      save: async () => {
        if (a.value !== b.value) throw new Error(_("Les deux phrases de passe sont différentes."));
        const res = await send("export", { headers: { "Content-Type": "application/json" }, body: JSON.stringify({ phrase: a.value }) });
        download(await res.blob(), /filename="([^"]+)"/.exec(res.headers.get("Content-Disposition"))[1]);
        draw();
        toast(_("Fichier téléchargé. Rangez-le ailleurs que sur ce serveur, et gardez la phrase de passe à part."));
        const left = JSON.parse(decodeURIComponent(res.headers.get("X-Left-Out") || "[]"));
        if (left.length) toast(_("Trop gros, ces fichiers ne sont pas dans l'export : {0}. Gardez-en une copie à part.", left.join(", ")), "panne");
      } });
    a.focus();
  }

  function importForm() {
    const file = h("input", { type: "file", accept: ".json" }), phrase = h("input", { type: "password", autocomplete: "off" });
    formDialog({ title: _("Importer une configuration"), action: _("Ouvrir"), body: [
      h("p", {}, _("Le fichier créé par « Exporter la configuration », sur ce serveur ou sur un autre. Rien n'est remplacé à cette étape.")),
      field(_("Fichier d'export"), file), field(_("Phrase de passe"), phrase, _("Celle choisie à l'export."))],
      save: async () => {
        if (!file.files.length) throw new Error(_("Choisissez le fichier d'export."));
        const data = new FormData();
        data.append("file", file.files[0]);
        data.append("phrase", phrase.value);
        confirmImport(await (await send("import/open", { body: data })).json());
      } });
  }

  /** Ce que contient le fichier, et les questions que pose cette machine-ci. */
  function confirmImport(x) {
    const was = x.expected.join(_(" et ")), radio = (value, checked) => h("input", { type: "radio", name: "adresse", value, checked });
    const take = radio("take", true), keep = radio("keep", false);
    const option = (box, label, hint) => h("label", { class: "coche" }, box, h("span", {}, label, h("small", { class: "faible" }, hint)));
    formDialog({ title: _("Importer la configuration de {0} ?", x.host), action: _("Importer et redémarrer"), working: "…", body: [
      h("p", {}, _("Export du {0}, HomeNetwork {1} : {2}, {3}, {4}.", dateTime(x.time), x.version, plural(x.files, _("fichier de configuration"), _("fichiers de configuration")), plural(x.users, _("compte"), _("comptes")), plural(x.ssh, _("connexion SSH"), _("connexions SSH")))),
      h("p", { class: "avertissement" }, _("Toute la configuration de ce serveur est remplacée, comptes compris : vous vous connecterez ensuite avec ceux de l'export. Une copie de l'actuelle est gardée.")),
      !x.home && x.new && h("fieldset", { class: "cases seule" }, h("legend", {}, _("L'ancien serveur avait l'adresse {0}, celui-ci a {1}", was, x.own.join(_(" et ")))),
        option(take, _("Reprendre {0} (conseillé)", was), _("Rien à changer sur vos appareils. dnsmasq démarrera tout seul quand cette machine aura cette adresse.")),
        option(keep, _("Garder {0}", x.new), _("L'ancienne adresse est remplacée partout. Les appareils réglés à la main sur {0} seront à changer.", was))),
      !x.home && !x.new && h("p", { class: "avertissement" }, _("L'ancien serveur avait l'adresse {0}, celui-ci a {1}. ", was, x.own.join(_(" et ")) || _("aucune adresse")) +
        (x.far ? _("C'est un autre réseau : les plages DHCP et les adresses fixes seront à corriger. ") : "") + _("dnsmasq démarrera quand cette machine aura l'adresse {0}.", was)),
      x.programs.length > 0 && h("div", { class: "avertissement" }, h("p", {}, _("Cet export fait lancer des programmes en root par dnsmasq. Ne continuez que si vous les connaissez :")), h("ul", { class: "liste" }, x.programs.map((p) => h("li", {}, h("code", {}, p))))),
      x.others.length > 0 && h("div", { class: "avertissement" }, h("p", {}, _("Il écrit aussi des fichiers hors des dossiers habituels de dnsmasq :")), h("ul", { class: "liste" }, x.others.map((p) => h("li", {}, h("code", {}, p))))),
      x.alive.length > 0 && h("p", { class: "avertissement bleu" }, _("L'ancien serveur ({0}) répond encore. dnsmasq ne démarrera pas ici tant qu'il est allumé.", x.alive.join(", "))),
      x.cards.map((c) => h("p", { class: "avertissement bleu" }, c.new ? _("La carte réseau {0} s'appelle {1} ici : la configuration sera adaptée.", c.old, c.new) : _("La carte réseau {0} n'existe pas ici : à corriger ensuite, page Réglages.", c.old)))],
      save: async () => { await api("import/run", { id: x.id, keep: keep.checked }); waitImport(x); } });
  }

  /** L'import arrête HomeNetwork, puis le relance : on attend son compte rendu, à travers la coupure. */
  function waitImport(x) {
    const text = h("p", { role: "status" }, _("HomeNetwork s'arrête, remplace la configuration et redémarre. Laissez cette page ouverte."));
    const d = openDialog(h("div", { class: "contenu" }, h("h2", {}, _("Import en cours")), text));
    d.addEventListener("cancel", (e) => e.preventDefault());
    if (x.port) text.replaceChildren(_("HomeNetwork écoutera sur le port {0}, comme l'ancien serveur. Dans une dizaine de secondes, ouvrez ", x.port), h("a", { href: `http://${location.hostname}:${x.port}/` }, `http://${location.hostname}:${x.port}`), ".");
    const end = Date.now() + 120000;
    const t = setInterval(async () => {
      const r = await fetch("/api/import/result?id=" + x.id).then((res) => res.json()).catch(() => null);
      if (r && r.result) { clearInterval(t); d.close(); report(r.result); }
      else if (Date.now() > end && !x.port) { clearInterval(t); text.textContent = _("Toujours pas de réponse. Sur le serveur : journalctl -u homenetwork -u homenetwork-import"); }
    }, 1500);
  }

  function report(r) {
    dirty = false;
    const list = (items) => h("ul", { class: "liste" }, items.map((x) => h("li", {}, x)));
    const d = openDialog(h("div", { class: "contenu" }, h("h2", {}, r.failed ? _("Import annulé") : _("Configuration importée")),
      r.done.map((x) => h("p", {}, x)), r.warn.map((x) => h("p", { class: "avertissement" }, x)),
      r.todo.length > 0 && [h("p", {}, h("strong", {}, _("Il vous reste à faire :"))), list(r.todo)], r.log && h("pre", { class: "petit" }, r.log),
      h("div", { class: "boutons" }, h("button", { class: "btn fort", onclick: () => location.reload() }, _("Continuer")))));
    d.addEventListener("close", () => location.reload());
  }

  const box = h("section", { class: "maj" }, h("h2", { icon: "archive" }, _("Configuration complète")), h("p", {}, _("Tout ce serveur dans un fichier chiffré, à importer ici ou sur une autre machine.")), last,
    h("div", { class: "outils" }, h("button", { class: "btn", onclick: exportForm }, _("Exporter la configuration")), h("button", { class: "btn", onclick: importForm }, _("Importer une configuration"))));
  return Object.assign(box, { importForm });
}

function diagnosticBox() {
  const check = (label, checked, hint) => { const box = h("input", { type: "checkbox", checked }); return [box, h("label", { class: "coche" }, box, h("span", {}, label, h("small", { class: "faible" }, hint)))]; };
  function ask() {
    const [devices, devicesRow] = check(_("Appareils et baux"), true, _("Noms, adresses et dates de passage."));
    const [journal, journalRow] = check(_("Journaux de dnsmasq et de HomeNetwork"), true, _("Sans les requêtes DNS, qui disent qui visite quoi."));
    const [mask, maskRow] = check(_("Masquer les adresses MAC"), true, _("Remplacées par des fausses, toujours les mêmes."));
    formDialog({ title: _("Préparer un diagnostic"), action: _("Préparer"), body: [
      h("p", { class: "faible petit" }, _("Rassemble les fichiers de configuration de dnsmasq, l'état du service, les reverse proxies et une vérification de chaque nom DNS. Jamais les comptes, les mots de passe ni les jetons.")),
      devicesRow, journalRow, maskRow],
      save: async () => show(await api("diagnostic", { devices: devices.checked, journal: journal.checked, mask: mask.checked })) });
  }
  function show(d) {
    const dialog = openDialog(h("div", { class: "contenu" }, h("h2", {}, _("Diagnostic prêt")),
      h("p", {}, _("Relisez-le avant de l'envoyer : vos noms de machines et vos commentaires y figurent.")),
      h("div", { class: "dossier" }, d.files.map((f) => h("details", {}, h("summary", {}, f.name), h("pre", { class: "petit" }, f.text)))),
      h("div", { class: "boutons" }, h("button", { class: "lien gauche", onclick: () => download(new Blob([d.files.map((f) => `===== ${f.name} =====\n${f.text}\n`).join("\n")], { type: "text/plain" }), d.name + ".txt") }, _("En un seul fichier texte")),
        h("button", { class: "btn", onclick: () => dialog.close() }, _("Fermer")),
        h("button", { class: "btn fort", onclick: () => download(new Blob([Uint8Array.from(atob(d.zip), (c) => c.charCodeAt(0))], { type: "application/zip" }), d.name + ".zip") }, _("Télécharger le ZIP")))), true);
  }
  return h("section", { class: "maj" }, h("h2", { icon: "stethoscope" }, _("Diagnostic")), h("p", {}, _("Un dossier à joindre pour demander de l'aide ou faire évoluer HomeNetwork. Rien n'est envoyé automatiquement.")),
    h("div", { class: "outils" }, h("button", { class: "btn", onclick: ask }, _("Préparer un diagnostic"))));
}

/** Les nouveautés d'une version : en anglais, puis en français sous ce titre (outils/controles.py). */
const ownNotes = (text) => { const [en, fr] = text.split("\n### Français\n"); return (LANG === "fr" && fr || en).trim(); };

/** Version de dnsmasq : recherche et mise à jour se font sur le serveur, cette page n'en montre que l'avancement. */
function packageBox() {
  const box = h("section", { class: "maj" });
  let x, timer = null;
  const read = async () => { x = await api("dnsmasq"); draw(); };
  const run = async (action) => { x = await api("dnsmasq/" + action, {}); draw(); };

  function draw() {
    const f = x.found.version ? x.found : null, last = x.last, version = (!x.version ? _("Version inconnue.") : x.package ? _("Version {0} installée (paquet {1}).", x.version, x.package) : _("Version {0} installée.", x.version)) + " ";
    const tools = x.step ? h("p", { class: "encours", role: "status" }, x.step) : x.managed && h("div", { class: "outils" },
      f && !f.problem && h("button", { class: "btn fort", onclick: () => ask(f) }, _("Mettre à jour dnsmasq")),
      h("button", { class: f ? "btn" : "btn fort", onclick: () => run("check").catch(showError) }, _("Rechercher une mise à jour")));
    box.replaceChildren(...[h("h2", { icon: "package-open" }, _("Version de dnsmasq"), f && f.security && h("span", { class: "marque attente" }, _("sécurité"))),
      h("p", {}, version, f ? h("strong", {}, _("La {0} est disponible.", f.version)) : x.checked ? _("C'est la plus récente (vérifié le {0}).", dateTime(x.checked)) : ""),
      f && (f.problem ? h("p", { class: "erreur" }, _("Elle ne veut pas de votre configuration. {0}", f.problem))
        : f.tried && h("p", { class: "bien" }, _("Votre configuration a été essayée avec elle : elle convient."))),
      f && f.notes && h("details", {}, h("summary", {}, _("Ce qui change (en anglais)")), h("pre", { class: "petit notes" }, f.notes)),
      x.error && h("p", { class: "erreur", role: "alert" }, x.error),
      x.warn && !x.error && h("p", { class: "avertissement" }, x.warn),
      last && !last.ok && h("details", { class: "erreur" }, h("summary", {}, _("{0} Le {1}.", last.text, dateTime(last.time))), last.log && h("pre", { class: "petit" }, last.log)),
      last && last.ok && !f && h("p", { class: "faible petit" }, last.user ? _("{0} Le {1}, par {2}.", last.text, dateTime(last.time), last.user) : _("{0} Le {1}.", last.text, dateTime(last.time))),
      tools,
      h("p", { class: "faible petit" }, x.managed ? _("Recherche automatique une fois par jour, dans les dépôts de {0}. Ils corrigent les failles sans changer de numéro principal : celui-ci change avec la version du système.", x.system || _("votre système"))
        : _("dnsmasq n'a pas été installé par un paquet de ce système : HomeNetwork ne peut pas le mettre à jour."))].filter(Boolean));
    clearTimeout(timer);
    if (x.step) timer = setTimeout(follow, 1200);
  }

  /** dnsmasq redémarre pendant la mise à jour : une requête perdue n'est pas une erreur. */
  async function follow() {
    if (!box.isConnected) return;
    try { await read(); } catch { timer = setTimeout(follow, 2000); return; }
    if (!x.step) reload().catch(() => {});
  }

  function ask(f) {
    confirmDialog({ title: _("Passer dnsmasq à la {0} ?", f.version), danger: false, action: _("Mettre à jour"), working: _("Préparation…"),
      text: _("Le DNS et le DHCP s'arrêtent quelques secondes, le temps que dnsmasq redémarre. Votre configuration et vos baux sont gardés. S'il ne repart pas, l'ancienne version est remise, si les dépôts l'ont encore.") +
        (f.others && f.others.length ? _(" Paquets mis à jour en même temps : {0}.", f.others.join(", ")) : ""),
      run: () => run("update") });
  }

  read().catch((e) => { if (!e.silent) box.replaceChildren(h("p", { class: "erreur" }, e.message)); });
  return box;
}

const CHANNELS = [["stable", () => _("Stable")], ["early", () => _("Early adopter")]];

function updateBox() {
  const box = h("section", { class: "maj" });
  let u;
  const load = async (path, data) => { u = await api("update" + path, data); draw(); refreshState().catch(() => {}); };

  function draw() {
    const l = u.latest, fresh = u.available, waiting = u.beta && u.channel === "stable";
    const look = h("button", { class: fresh ? "btn" : "btn fort", onclick: () => busy(look, _("Recherche…"), () => load("/check", {}).catch((e) => showError(e, _("Recherche impossible")))) }, _("Rechercher une mise à jour"));
    const last = u.last;
    box.replaceChildren(...[h("h2", { icon: "circle-arrow-up" }, _("Mise à jour de HomeNetwork")),
      h("p", {}, _("Version {0} installée.", u.version) + " ", fresh ? h("strong", {}, _("La version {0} est disponible.", fresh))
        : l ? (waiting ? _("La prochaine version stable la remplacera (vérifié le {0}).", dateTime(l.checked)) : _("C'est la plus récente (vérifié le {0}).", dateTime(l.checked))) : "",
        u.beta && h("span", { class: "marque attente" }, _("version d'essai"))),
      fresh && l.notes && h("div", { class: "notes" }, ownNotes(l.notes)),
      last && !last.ok && h("details", { class: "erreur", open: true }, h("summary", {}, _("Passage à la {0} échoué le {1}", last.to, dateTime(last.time))),
        h("p", {}, last.error), last.log && h("pre", { class: "petit" }, last.log)),
      h("div", { class: "outils" },
        fresh && h("button", { class: "btn fort", onclick: () => ask("install", fresh) }, _("Installer la {0}", fresh)), look,
        u.previous && h("button", { class: "lien", onclick: () => ask("rollback", u.previous) }, _("Revenir à la {0}", u.previous)),
        u.stable && h("button", { class: "lien", onclick: leave }, _("Revenir à la stable {0}", u.stable.version))),
      h("h3", { id: "canal" }, _("Versions proposées")),
      h("div", { class: "choix", role: "group", "aria-labelledby": "canal" }, CHANNELS.map(([id, name]) => h("button", { "aria-pressed": String(u.channel === id), onclick: () => u.channel !== id && choose(id) }, name()))),
      h("p", { class: "faible petit" }, u.channel === "early" ? _("Early adopter : les nouveautés en avant-première, dans des versions d'essai, et les versions stables dès qu'elles sortent.")
        : _("Stable : seulement les versions terminées."))].filter(Boolean));
  }

  /** Changer de canal n'installe rien. Seul le passage aux versions d'essai demande confirmation. */
  function choose(id) {
    const go = () => load("/channel", { channel: id });
    if (id === "stable") { go().catch(showError); return; }
    confirmDialog({ title: _("Recevoir les versions d'essai ?"), danger: false, action: _("Devenir early adopter"), working: _("Recherche…"), run: go,
      text: _("Elles sont testées, mais peuvent encore avoir des défauts. Rien ne s'installe sans votre accord, et vos données sont gardées avant la première : vous pourrez revenir à la version stable.") });
  }

  /** Retour à la stable quittée pour les versions d'essai, avec ses données. */
  function leave() {
    confirmDialog({ title: _("Revenir à la version stable {0} ?", u.stable.version), action: _("Revenir et redémarrer"), working: _("Préparation…"),
      text: _("HomeNetwork retrouve ses données du {0} : tout ce qui a été réglé depuis dans l'interface est perdu, comptes et mots de passe compris. La configuration de dnsmasq, ses baux et son historique ne changent pas. Pour ne rien perdre, choisissez plutôt « Stable » et attendez la prochaine version.", dateTime(u.stable.time)),
      run: async () => { const before = u.last ? u.last.time : 0, version = u.stable.version; await api("update/stable", {}); wait(version, before); } });
  }

  function ask(action, version) {
    confirmDialog({ title: action === "install" ? _("Installer HomeNetwork {0} ?", version) : _("Revenir à HomeNetwork {0} ?", version), danger: false,
      action: action === "install" ? _("Installer et redémarrer") : _("Revenir et redémarrer"), working: _("Préparation…"),
      text: _("L'interface redémarre, quelques secondes. dnsmasq continue de tourner : ni le DNS ni le DHCP ne sont coupés. ") +
        _("Si cette version ne démarre pas, l'actuelle est remise automatiquement."),
      run: async () => { const before = u.last ? u.last.time : 0; await api("update/" + action, {}); wait(version, before); } });
  }

  /** Attend le résultat écrit par le programme de mise à jour, à travers la coupure. */
  function wait(version, before) {
    const text = h("p", { role: "status" }, _("HomeNetwork redémarre. Cette page se rechargera toute seule."));
    const d = openDialog(h("div", { class: "contenu" }, h("h2", {}, _("Passage à la version {0}", version)), text));
    d.addEventListener("cancel", (e) => e.preventDefault());
    const end = Date.now() + 90000;
    const t = setInterval(async () => {
      let now = null;
      try { now = await api("update"); } catch { /* coupure attendue pendant le redémarrage */ }
      if (now && now.last && now.last.time > before) {
        clearInterval(t);
        if (now.last.ok) { dirty = false; location.reload(); } else { d.close(); u = now; draw(); box.scrollIntoView(); }
      } else if (Date.now() > end) {
        clearInterval(t);
        text.textContent = _("Toujours pas de réponse. Sur le serveur : journalctl -u homenetwork -u homenetwork-update");
      }
    }, 1500);
  }

  load("").catch((e) => { if (!e.silent) box.replaceChildren(h("p", { class: "erreur" }, e.message)); });
  return box;
}

// ---------------------------------------------------------------- page Connexions

/** Identifiants des connexions à distance, et machines qui s'en servent. */
async function pageRemote(root, page) {
  let data;
  const logins = h("section", {}), machines = h("section", { class: "suite" }), keys = h("section", { class: "suite" });
  root.append(h("div", { class: "entete" }, h("div", {}, h("h1", {}, _("Connexions")), h("p", {}, _("Un identifiant sert à autant de machines que vous voulez : son mot de passe n'est à mettre à jour qu'ici.")))), logins, machines, keys);
  const dot = (x) => x.ip && hostPoint(x.ip, "devant");
  const link = (text, run, danger) => h("button", { class: danger ? "lien danger" : "lien", onclick: run }, text);
  const table = (heads, rows) => h("div", { class: "cadre" }, h("table", {}, h("thead", {}, h("tr", {}, heads.map((t) => h("th", {}, t)))), h("tbody", {}, rows)));

  function draw() {
    logins.replaceChildren(h("div", { class: "outils" }, h("h2", {}, _("Identifiants")), h("button", { class: "btn", icon: "plus", onclick: () => loginForm() }, _("Ajouter un identifiant"))),
      data.logins.length ? table([_("Nom"), _("Compte"), _("Accès"), _("Machines"), ""], data.logins.map((k) => h("tr", {}, h("td", {}, h("strong", {}, k.name)), h("td", { class: "mono" }, k.user),
        h("td", {}, [k.key && _("Clé « {0} »", k.key_name), k.saved ? _("Mot de passe enregistré") : !k.key && _("Mot de passe demandé à chaque connexion")].filter(Boolean).join(", ")), h("td", {}, k.count ? plural(k.count, _("machine"), _("machines")) : h("span", { class: "faible" }, _("Aucune"))),
        h("td", { class: "actions" }, link(_("Modifier"), () => loginForm(k)), link(_("Supprimer"), () => dropLogin(k), true)))))
        : h("div", { class: "cadre vide" }, _("Aucun identifiant pour l'instant. Ajoutez-en un, puis choisissez les machines qui s'en servent.")));
    machines.replaceChildren(h("div", { class: "outils" }, h("h2", {}, _("Machines")), h("button", { class: "btn", icon: "plus", onclick: addForm }, _("Ajouter des machines"))),
      data.machines.length ? table([_("Machine"), _("Adresse"), _("Identifiant"), ""], data.machines.map((x) => h("tr", {}, h("td", {}, dot(x), h("strong", {}, shortName(x.host, data.domain))), h("td", { class: "mono" }, x.ip || h("span", { class: "avertissement" }, _("nom inconnu du DNS"))),
        h("td", {}, x.name, h("span", { class: "sous" }, [x.name.toLowerCase() !== x.user.toLowerCase() && _("compte {0}", x.user), x.port !== 22 && _("port {0}", x.port)].filter(Boolean).join(", "))),
        h("td", { class: "actions" }, x.ip && h("button", { class: "lien", onclick: () => openShell(x.host) }, _("Terminal")), link(_("Modifier"), () => sshForm({ suggested: x.host, names: [x.host], logins: data.logins, keys: data.keys }, x)), link(_("Oublier"), () => dropShell(x), true)))))
        : h("div", { class: "cadre vide" }, _("Aucune machine pour l'instant.")));
    keys.replaceChildren(h("div", { class: "outils" }, h("h2", {}, _("Clés SSH")), h("button", { class: "btn", icon: "plus", onclick: () => keyForm() }, _("Ajouter une clé")),
      data.keys.length > 0 && h("button", { class: "btn fort", onclick: installForm }, _("Installer sur des machines"))),
      data.keys.length ? table([_("Nom"), _("Empreinte"), _("Identifiants"), ""], data.keys.map((k) => h("tr", {}, h("td", {}, h("strong", {}, k.name), h("span", { class: "sous" }, k.type)), h("td", { class: "mono empreinte" }, k.seal),
        h("td", {}, k.logins.length ? k.logins.join(", ") : h("span", { class: "faible" }, _("Aucun"))),
        h("td", { class: "actions" }, link(_("Copier la clé publique"), () => copy(k.public, _("Clé publique"))), link(_("Renommer"), () => keyForm(k)), link(_("Supprimer"), () => dropKey(k), true)))))
        : h("div", { class: "cadre vide" }, _("Aucune clé pour l'instant. Avec une clé, HomeNetwork entre sur vos machines sans mot de passe.")));
  }

  function keyForm(k) {
    const name = plainInput(k ? k.name : "", { placeholder: "HomeNetwork" }), text = h("textarea", { class: "code", rows: 6, spellcheck: "false", autocomplete: "off", placeholder: "-----BEGIN OPENSSH PRIVATE KEY-----" }), phrase = h("input", { type: "password", autocomplete: "off" });
    const from = h("select", {}, h("option", { value: "" }, _("Créer une clé neuve")), h("option", { value: "1" }, _("Importer une clé que j'ai déjà")));
    const more = h("div", { class: "saisies", hidden: true }, field(_("Clé privée"), text, _("Au format OpenSSH. Gardée sur ce serveur, lisible par root seulement, jamais réaffichée.")), field(_("Phrase secrète, si elle en a une"), phrase, _("Elle sert une fois, et n'est pas gardée.")));
    from.addEventListener("change", () => { more.hidden = !from.value; });
    formDialog({ title: k ? _("Renommer la clé {0}", k.name) : _("Ajouter une clé"), action: k ? _("Enregistrer") : _("Ajouter"), body: k ? [field(_("Nom"), name)] : [field(_("Nom (facultatif)"), name), field(_("Origine"), from), more],
      save: async () => {
        if (from.value && !text.value.trim()) throw new Error(_("Collez la clé privée."));
        await api("ssh/key", { id: k ? k.id : "", name: name.value, ...(from.value ? { private: text.value, phrase: phrase.value } : {}) });
        toast(k ? _("Clé renommée.") : _("Clé ajoutée. Il reste à l'installer sur vos machines."));
        await page.refresh();
      } });
  }

  function dropKey(k) {
    if (k.logins.length) { showError(new Error(several(k.logins.length, _("Un identifiant s'en sert encore : {1}. Retirez-la-lui d'abord."), _("Des identifiants s'en servent encore : {1}. Retirez-la-leur d'abord."), k.logins.join(", "))), _("Clé utilisée")); return; }
    confirmDialog({ title: _("Supprimer la clé {0} ?", k.name), action: _("Supprimer"), working: "…", text: _("Elle est effacée d'ici pour de bon. Sur les machines où elle est installée, la ligne qui finit par « homenetwork » reste dans ~/.ssh/authorized_keys : elle n'ouvre plus rien, sauf si vous avez une copie de la clé."),
      run: async () => { await api("ssh/key-delete", { id: k.id }); toast(_("Clé supprimée.")); await page.refresh(); } });
  }

  /** Installe une clé : HomeNetwork entre avec l'identifiant actuel de chaque machine, une par une. */
  function installForm() {
    const before = data.logins.find((k) => k.key), key = h("select", {}, data.keys.map((k) => h("option", { value: k.id }, k.name))), user = plainInput(before ? before.user : "", { required: true });
    const limit = h("input", { type: "checkbox", checked: true }), asked = () => ({ key: key.value, user: user.value.trim(), limit: limit.checked });
    const rows = data.machines.map((x) => {
      const c = h("input", { type: "checkbox", disabled: !x.ip || (!x.saved && !x.key) }), told = h("small", { class: "faible" }, !x.ip ? _("nom inconnu du DNS") : c.disabled ? _("{0}, mot de passe non enregistré : utilisez le script", x.name) : _("entre avec {0}", x.name));
      return { x, c, told, row: h("label", { class: "coche" }, c, h("span", {}, dot(x), shortName(x.host, data.domain), told)) };
    });
    const tell = (r, text, look) => { r.told.className = look; r.told.textContent = text; };
    const script = h("button", { class: "btn gauche", type: "button", onclick: async () => {
      try { showScript((await api("ssh/script", asked())).text, user.value.trim()); } catch (e) { showError(e); }
    } }, _("Voir le script"));
    const d = formDialog({ title: _("Installer une clé"), action: _("Installer"), working: _("Installation…"), extra: script, body: [
      data.keys.length > 1 && field(_("Clé"), key), field(_("Compte"), user, _("Celui qui recevra la clé. Il est créé s'il n'existe pas ; s'il existe, il garde ses fichiers, ses clés et son mot de passe. Il pourra passer root sans mot de passe, avec sudo -i. Pour root, seule la clé est ajoutée.")),
      h("label", { class: "coche" }, limit, h("span", {}, _("N'accepter cette clé que depuis ce serveur"), h("small", { class: "faible" }, _("{0}. Si cette adresse change un jour, il faudra réinstaller la clé.", data.own.join(", "))))),
      rows.length ? h("fieldset", { class: "cases longue seule" }, h("legend", {}, _("Machines")), rows.map((r) => r.row)) : null,
      h("p", { class: "faible petit" }, _("Une machine qui n'est pas dans cette liste, ou qui refuse : « Voir le script », et lancez-le dans sa console, en root. Ajoutez-la ensuite avec un identifiant qui a cette clé."))],
      save: async () => {
        const chosen = rows.filter((r) => r.c.checked);
        if (!user.value.trim()) throw new Error(_("Indiquez le compte qui recevra la clé."));
        if (!chosen.length) throw new Error(_("Cochez au moins une machine."));
        let failed = 0, notice = false;
        chosen.forEach((r) => tell(r, _("en attente"), "faible"));
        for (const r of chosen) {
          if (!d.isConnected) return false;
          tell(r, _("installation en cours…"), "faible");
          try {
            const { job } = await api("ssh/install", { host: r.x.host, ...asked() });
            let state;
            do { await new Promise((ok) => setTimeout(ok, 1000)); state = await api("ssh/install/" + job); } while (!state.done);
            if (!state.ok) throw new Error(state.text);
            notice = notice || state.notice;          // quelque chose à lire : la fenêtre reste ouverte
            r.c.checked = false;
            tell(r, [state.text + ".", ...state.lines].join(" "), "bien");
          } catch (e) { failed++; tell(r, e.message, "avert"); }
        }
        await page.refresh();
        if (failed) throw new Error(several(failed, _("{0} machine n'a pas reçu la clé. Son identifiant n'a pas changé."), _("{0} machines n'ont pas reçu la clé. Leur identifiant n'a pas changé.")));
        toast(_("Clé installée sur {0}.", plural(chosen.length, _("machine"), _("machines"))));
        return !notice;
      } });
  }

  function showScript(text, name) {
    const end = "FIN_DU_SCRIPT", d = openDialog(h("div", { class: "contenu" }, h("h2", {}, _("Script à lancer en root")),
      h("p", {}, _("« Copier » donne une commande à coller telle quelle dans la console de la machine. Le script prépare le compte {0} et sa clé ; il peut être relancé sans risque. Il ne contient aucun secret.", name)),
      h("pre", { class: "petit script" }, text),
      h("div", { class: "boutons" }, h("button", { class: "btn", onclick: () => d.close() }, _("Fermer")), h("button", { class: "btn", onclick: () => download(new Blob([text], { type: "text/x-shellscript" }), "preparer-ssh.sh") }, _("Télécharger")),
        h("button", { class: "btn fort", onclick: async (e) => { const button = e.target; await copy(`cat > /root/preparer-ssh.sh <<'${end}'\n${text.trimEnd()}\n${end}\nsh /root/preparer-ssh.sh\n`, _("Commande")); button.textContent = _("Copiée"); } }, _("Copier")))), true);
  }

  function loginForm(k) {
    const f = loginFields(k, data.keys);
    formDialog({ title: k ? _("Identifiant {0}", k.name) : _("Ajouter un identifiant"), action: k ? _("Enregistrer") : _("Ajouter"), body: [
      k && k.count > 0 && h("p", { class: "faible" }, several(k.count, _("Utilisé par {0} machine. Changer le mot de passe ici ne le change pas sur la machine."), _("Utilisé par {0} machines. Changer le mot de passe ici ne le change pas sur les machines."))), ...f.rows],
      save: async () => { await api("ssh/login", { id: k ? k.id : "", ...f.values() }); toast(k ? _("Identifiant modifié.") : _("Identifiant ajouté.")); await page.refresh(); } });
  }

  function dropLogin(k) {
    if (k.count) { showError(new Error(several(k.count, _("{0} machine s'en sert encore. Donnez-lui un autre identifiant d'abord."), _("{0} machines s'en servent encore. Donnez-leur un autre identifiant d'abord."))), _("Identifiant utilisé")); return; }
    confirmDialog({ title: _("Supprimer l'identifiant {0} ?", k.name), action: _("Supprimer"), working: "…", text: _("Le compte et le mot de passe sont effacés de HomeNetwork."),
      run: async () => { await api("ssh/login-delete", { id: k.id }); toast(_("Identifiant supprimé.")); await page.refresh(); } });
  }

  function addForm() {
    if (!data.free.length) { toast(_("Toutes les machines qui ont un nom dans le DNS sont déjà là.")); return; }
    const login = loginPicker(data.logins, data.logins.length ? data.logins[0].id : "", data.keys), port = plainInput(22, { inputmode: "numeric" }), find = h("input", { type: "search", placeholder: _("Filtrer"), "aria-label": _("Filtrer les machines") });
    const boxes = data.free.map((x) => { const c = h("input", { type: "checkbox" }), others = x.names.filter((n) => n !== x.host).map((n) => shortName(n, data.domain));
      return { x, c, text: `${x.names.join(" ")} ${x.ip}`.toLowerCase(), row: h("label", { class: "coche" }, c, h("span", {}, dot(x), shortName(x.host, data.domain), h("small", { class: "faible" }, [x.ip, ...others.slice(0, 4)].join(", ")))) }; });
    const seen = () => boxes.filter((b) => !b.row.hidden);
    find.addEventListener("input", () => boxes.forEach((b) => { b.row.hidden = !b.text.includes(find.value.trim().toLowerCase()); }));
    const all = h("button", { class: "lien", type: "button", onclick: () => { const on = !seen().every((b) => b.c.checked); seen().forEach((b) => { b.c.checked = on; }); } }, _("Tout cocher ou décocher"));
    formDialog({ title: _("Ajouter des machines"), action: _("Ajouter"), body: [...login.rows, h("div", { class: "outils serre" }, find, all), h("fieldset", { class: "cases longue" }, h("legend", {}, _("Machines")), boxes.map((b) => b.row)), field(_("Port"), port)],
      save: async () => {
        const hosts = boxes.filter((b) => b.c.checked).map((b) => b.x.host);
        if (!hosts.length) throw new Error(_("Cochez au moins une machine."));
        await api("ssh/save", { hosts, port: port.value, ...login.values() });
        toast(`${plural(hosts.length, _("machine ajoutée"), _("machines ajoutées"))}.`);
        await page.refresh();
      } });
  }

  page.refresh = async () => { data = await api("ssh"); show(data.presence, new Set([...data.machines, ...data.free].map((x) => x.ip))); draw(); };
  await page.refresh();
  every(page, 15, page.refresh);
}

// ---------------------------------------------------------------- page Historique

async function pageHistory(root, page) {
  const list = h("div", {});
  root.append(h("div", { class: "entete" }, h("div", {}, h("h1", {}, _("Historique")),
    h("p", {}, _("Chaque application de modifications est gardée, les 100 dernières.")))), list);
  page.refresh = async () => {
    const { versions } = await api("history");
    if (!versions.length) { list.replaceChildren(h("div", { class: "cadre vide" }, _("Rien pour l'instant. La première application de modifications apparaîtra ici."))); return; }
    list.replaceChildren(...versions.map((v) => h("article", { class: "version" },
      h("header", {}, h("h2", {}, dateTime(v.time)), v.user && h("span", { class: "faible" }, _("par {0}", v.user)), h("button", { class: "lien ecrit", onclick: () => confirmDialog({
        title: _("Revenir à l'état d'avant ?"), danger: false, action: _("Préparer le retour"), working: "…",
        text: _("Les fichiers reprendront leur contenu d'avant le {0}. Vous verrez les changements avant de les appliquer.", dateTime(v.time)),
        run: async () => { await api(`history/${v.id}/restore`, {}); await reload(); } }) }, _("Revenir à l'état d'avant"))),
      h("ul", { class: "liste" }, v.labels.map((l) => h("li", {}, l))),
      h("details", {}, h("summary", {}, plural(v.files.length, _("fichier modifié"), _("fichiers modifiés"))),
        v.files.map((f) => [h("p", { class: "petit mono" }, f.file), diffNode(f.diff)])))));
  };
  await page.refresh();
}

// ---------------------------------------------------------------- page Comptes

const ROLE_TEXT = { admin: _("Administrateur"), lecture: _("Lecture seule") };

async function pageAccounts(root, page) {
  const me = state.user, list = h("div", {});
  const roles = (value) => h("select", {}, Object.entries(ROLE_TEXT).map(([id, label]) => h("option", { value: id, selected: id === value }, label)));

  function userForm(u) {
    const name = h("input", { autocomplete: "off", autocapitalize: "none", spellcheck: "false" });
    const pass = newPassword(), role = roles(u ? u.role : "lecture");
    formDialog({ title: u ? _("Modifier {0}", u.name) : _("Ajouter un compte"), action: u ? _("Enregistrer") : _("Ajouter"), body: [
      !u && field(_("Identifiant"), name),
      field(_("Rôle"), role, _("Un administrateur peut tout faire, y compris gérer les comptes. En lecture seule, on voit tout sans rien pouvoir changer.")),
      field(u ? _("Nouveau mot de passe (facultatif)") : _("Mot de passe"), pass, u ? _("Laissez vide pour ne pas le changer.") : LENGTH)],
      save: async () => {
        await api(u ? "users/" + encodeURIComponent(u.name) : "users", { name: name.value, password: pass.value, role: role.value });
        toast(u ? _("Compte modifié.") : _("Compte ajouté."));
        await page.refresh();
      } });
  }

  root.append(h("div", { class: "entete" }, h("div", {}, h("h1", {}, _("Comptes")),
    h("p", {}, _("Tous les comptes de HomeNetwork. Le vôtre se règle dans le menu à votre nom, en haut à droite.")))),
    h("div", { class: "outils" },
      h("button", { class: "btn fort", icon: "plus", onclick: () => userForm() }, _("Ajouter un compte"))), list);

  page.refresh = async () => {
    if (!canEdit()) return;
    const { users } = await api("users");
    list.replaceChildren(h("div", { class: "cadre" }, h("table", {},
      h("thead", {}, h("tr", {}, [_("Identifiant"), _("Rôle"), _("Créé le"), _("Dernière connexion"), ""].map((t) => h("th", {}, t)))),
      h("tbody", {}, users.map((u) => h("tr", {}, h("td", {}, h("strong", {}, u.name), u.name === me.name && h("span", { class: "faible" }, _(" (vous)")), u.label && h("span", { class: "sous" }, u.label)),
        h("td", {}, ROLE_TEXT[u.role], u.otp && h("span", { class: "sous" }, _("Double authentification"))), h("td", { class: "faible" }, u.created ? dateTime(u.created) : ""), h("td", { class: "faible" }, u.last ? dateTime(u.last) : ""),
        h("td", { class: "actions" }, u.name !== me.name && [h("button", { class: "lien", onclick: () => userForm(u) }, _("Modifier")),
          h("button", { class: "lien danger", onclick: () => confirmDialog({ title: _("Supprimer le compte {0} ?", u.name), action: _("Supprimer"), working: "…",
            text: _("Cette personne sera déconnectée aussitôt."),
            run: async () => { await api(`users/${encodeURIComponent(u.name)}/delete`, {}); toast(_("Compte supprimé.")); await page.refresh(); } }) }, _("Supprimer"))])))))));
  };
  await page.refresh();
}

// ---------------------------------------------------------------- démarrage

async function start() {
  try {
    const first = await api("state");
    frame();
    state = first;
    homeOn = state.home;
    current = null;
    // Serveur neuf : l'assistant s'ouvre tout seul. Pas pendant une reprise, où la configuration est déjà là.
    // Une langue vient d'être choisie sur la page de connexion : c'est celle du compte.
    if (kept("langue-choisie")) { localStorage.removeItem("langue-choisie"); state.user.lang = LANG; api("me/look", { lang: LANG }).catch(() => {}); }
    if (wear(state.user, state.look)) return;
    if (state.setup === "new" && !(state.address && state.address.waiting) && pageId() !== "assistant") history.replaceState(null, "", "#assistant");
    await Promise.all([refreshState(), beat()]);
    await route();
  } catch (e) {
    if (!e.silent) $("#app").replaceChildren(h("main", {}, h("p", { class: "erreur" }, e.message)));
  }
}

window.addEventListener("hashchange", route);
window.addEventListener("beforeunload", (e) => { if (dirty) e.preventDefault(); });
setInterval(() => { if (state && !document.hidden) refreshState().catch(() => {}); }, 10000);
let beating = false;
const beat = async () => { if (!beating && state && !document.hidden) { beating = true; try { await pulse(); } catch { /* le prochain essai suffira */ } beating = false; } };
setInterval(beat, 3000);
// On revient sur cet onglet, souvent parce qu'une alerte vient d'arriver : tout se relit sans attendre.
document.addEventListener("visibilitychange", () => { if (document.hidden) return; beat(); if (state) refreshState().catch(() => {}); wakers.forEach((run) => run()); });
start();
