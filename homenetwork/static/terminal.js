/* Terminal SSH. La machine est donnée par l'adresse de la page : /terminal#nas.ip.exemple.fr
 * L'affichage arrive par des requêtes qui attendent du nouveau ; les touches partent dans l'ordre, une requête à la fois. */
"use strict";

const $ = (id) => document.getElementById(id);
const host = decodeURIComponent(location.hash.slice(1));
const light = document.documentElement.dataset.theme === "light";
/** Une couleur du thème, en #rrggbb : xterm ne connaît ni light-dark() ni oklch(). */
const paint = (color) => {
  const probe = document.createElement("i"), g = Object.assign(document.createElement("canvas"), { width: 1, height: 1 }).getContext("2d");
  probe.style.color = color;
  document.body.append(probe);
  g.fillStyle = getComputedStyle(probe).color;
  probe.remove();
  g.fillRect(0, 0, 1, 1);
  return "#" + [...g.getImageData(0, 0, 1, 1).data].slice(0, 3).map((n) => n.toString(16).padStart(2, "0")).join("");
};
const term = new Terminal({ fontFamily: '"Atkinson Mono", ui-monospace, Consolas, monospace', fontSize: 15, scrollback: 5000, cursorBlink: true,
  theme: { background: paint("var(--ecran)"), foreground: paint("var(--encre)"), cursor: paint("var(--accent)"), selectionBackground: paint(`color-mix(in srgb, var(--accent) ${light ? 32 : 38}%, var(--ecran))`),
    ...(light && { white: "#6b625b", brightWhite: "#3b332e", yellow: "#7a5b00", brightYellow: "#8a6700" }) } });
const fit = new FitAddon.FitAddon();
let session = "", ctrl = false;

async function call(path, data) {
  const res = await fetch(path[0] === "/" ? path : "/api/ssh/" + path, data === undefined ? { headers: { "X-Language": LANG } } : {
    method: "POST", headers: { "Content-Type": "application/json", "X-Requested-With": "homenetwork", "X-Language": LANG }, body: JSON.stringify(data) });
  if (res.ok) return res;
  const out = await res.json().catch(() => ({ error: _("Réponse inattendue du serveur ({0}).", res.status) }));
  throw Object.assign(new Error(out.error), { login: res.status === 401, confirm: out.confirm, final: true });
}

function button(text, run, strong) {
  const b = document.createElement("button");
  b.textContent = text;
  if (strong) b.className = "fort";
  b.addEventListener("click", run);
  return b;
}

/** Bandeau de fin : ce qui s'est passé, et ce qu'on peut faire. */
function finish(text, alarm, ...buttons) {
  session = "";
  $("etat").textContent = _("Déconnecté");
  const p = document.createElement("p"), row = document.createElement("div");
  p.textContent = text;
  p.className = alarm ? "alerte" : "";
  row.append(...buttons, button(_("Fermer l'onglet"), () => { window.close(); location.href = "/"; }));
  $("fin").replaceChildren(p, row);
  $("fin").hidden = false;
  fit.fit();
}

/** Oublie l'ancienne identité de la machine. Le serveur redemande le mot de passe : celui de la machine partirait sinon à une inconnue. */
async function accept() {
  try { await call("forget", { host }); } catch (e) { return e.confirm ? prove(e.confirm, e.confirm === "code" ? _("Confirmez avec un code à six chiffres.") : _("Confirmez votre mot de passe HomeNetwork.")) : finish(e.message, true, button(_("Réessayer"), accept, true)); }
  term.reset();
  connect();
}

/** `kind` : « password », ou « code » si la double authentification est active. */
function prove(kind, text) {
  const form = document.createElement("form"), pass = document.createElement("input"), ok = button(_("Continuer"), () => {}, true);
  Object.assign(pass, kind === "code" ? { autocomplete: "one-time-code", inputMode: "numeric" } : { type: "password", autocomplete: "current-password" });
  pass.setAttribute("aria-label", kind === "code" ? _("Code à six chiffres") : _("Mot de passe HomeNetwork"));
  form.append(pass, ok);
  form.addEventListener("submit", async (e) => {
    e.preventDefault();
    ok.disabled = true;
    try { await call("/api/me/confirm", { [kind]: pass.value }); } catch (err) { return prove(kind, err.message); }
    accept();
  });
  finish(text, true, form);
  pass.focus();
}

async function connect() {
  $("fin").hidden = true;
  $("etat").textContent = _("Connexion…");
  fit.fit();
  let id, at = 0, changed = false, lost = 0;
  try {
    const x = await (await call("open", { host, cols: term.cols, rows: term.rows })).json();
    id = session = x.id;
    $("titre").textContent = document.title = x.title;
  } catch (e) {
    return finish(e.message, true, ...(e.login ? [button(_("Se connecter"), () => { location.href = "/#reseau"; }, true)] : [button(_("Réessayer"), connect, true)]));
  }
  $("etat").textContent = _("Connecté");
  term.focus();
  while (session === id) {
    try {
      const res = await call(`session/${id}?at=${at}`);
      const data = new Uint8Array(await res.arrayBuffer());
      changed = !!res.headers.get("X-Changed");
      at = +res.headers.get("X-Next");
      if (data.length) await new Promise((ok) => term.write(data, ok));
      if (lost) { lost = 0; $("etat").textContent = _("Connecté"); }
      if (res.headers.get("X-Ended") && !data.length) break;
    } catch (e) {
      if (e.final) return finish(e.message, true, button(_("Se reconnecter"), connect, true));
      // Réseau coupé, téléphone en veille : le serveur garde la suite, on reprend où on en était.
      if (++lost > 60) return finish(_("HomeNetwork ne répond plus."), true, button(_("Se reconnecter"), connect, true));
      $("etat").textContent = _("Connexion perdue, nouvel essai…");
      await new Promise((ok) => setTimeout(ok, 1000));
    }
  }
  if (changed) {
    finish(_("{0} n'a plus la même identité que la dernière fois. C'est normal si vous venez de recréer ou de réinstaller cette machine. Sinon, une autre machine a pris sa place : ne vous connectez pas.", host), true,
      button(_("Je l'ai recréée : accepter sa nouvelle identité"), accept));
  } else finish(_("Connexion terminée."), false, button(_("Se reconnecter"), () => { term.reset(); connect(); }, true));
}

// -- touches : regroupées pendant qu'une requête est en route, pour rester dans l'ordre

let typed = "", sending = false;
async function type(text) {
  if (!session) return;
  if (ctrl && text.length === 1) {
    const code = text.toUpperCase().charCodeAt(0);
    if (code >= 64 && code < 96) text = String.fromCharCode(code - 64);
    hold(false);
  }
  typed += text;
  if (sending) return;
  sending = true;
  while (typed && session) {
    const part = typed.slice(0, 20000);
    typed = typed.slice(part.length);
    try { await call(`session/${session}/type`, { text: part }); } catch { $("etat").textContent = _("Une saisie n'est pas passée"); }
  }
  typed = "";
  sending = false;
}

// -- souris, comme dans PuTTY : sélectionner copie, le clic droit colle

let mine = "", noted = 0;              // dernier texte copié ici, tant qu'on n'a pas quitté la fenêtre
const reads = window.isSecureContext && navigator.clipboard && navigator.clipboard.readText;
const mouseTaken = (e) => term.modes.mouseTrackingMode !== "none" && !e.shiftKey;      // htop, vim… se servent de la souris ; Maj la reprend

function note(text) {
  if (!session) return;
  $("etat").textContent = text;
  clearTimeout(noted);
  noted = setTimeout(() => { if (session) $("etat").textContent = _("Connecté"); }, 2500);
}

/** Sans https, le navigateur n'offre que cette voie : répondre nous-mêmes à une demande de copie. */
function copy(text) {
  const give = (e) => { e.clipboardData.setData("text/plain", text); e.preventDefault(); e.stopImmediatePropagation(); };
  document.addEventListener("copy", give, true);
  const good = document.execCommand("copy");
  document.removeEventListener("copy", give, true);
  mine = good ? text : "";
  note(good ? _("Copié") : _("Copie refusée par le navigateur"));
}

function mouse(zone) {
  zone.addEventListener("mousedown", (e) => {
    if (e.button) return;
    // Le bouton peut être relâché hors du terminal.
    document.addEventListener("mouseup", () => setTimeout(() => { if (term.hasSelection()) copy(term.getSelection()); }), { once: true });
  });
  zone.addEventListener("contextmenu", async (e) => {
    if (mouseTaken(e)) { e.preventDefault(); return; }
    if (e.shiftKey) return;                            // Maj + clic droit : le menu du navigateur
    if (reads) {
      e.preventDefault();
      try { term.paste(await navigator.clipboard.readText()); } catch { note(_("Collage refusé : autorisez le presse-papiers pour ce site")); }
    } else if (mine) {
      e.preventDefault();
      term.paste(mine);
    } else note(_("Choisissez « Coller » dans le menu"));
    term.focus();
  });
  // Copié ailleurs entre-temps ? On ne peut pas le savoir sans https : mieux vaut le menu qu'un vieux texte.
  window.addEventListener("blur", () => { mine = ""; });
}

let sizing = 0;
function resize() {
  clearTimeout(sizing);
  sizing = setTimeout(() => {
    fit.fit();
    if (session) call(`session/${session}/size`, { cols: term.cols, rows: term.rows }).catch(() => {});
  }, 120);
}

const ctrlKey = button("Ctrl", () => { hold(!ctrl); term.focus(); });
function hold(on) { ctrl = on; ctrlKey.setAttribute("aria-pressed", on); }
hold(false);
const key = (label, code, name) => { const b = button(label, () => { type(code); term.focus(); }); if (name) b.setAttribute("aria-label", name); return b; };
$("touches").setAttribute("aria-label", _("Touches"));
$("touches").append(key(_("Échap"), "\x1b"), key("Tab", "\t"), ctrlKey, key("^C", "\x03", _("Contrôle C")), key("↑", "\x1b[A", _("Haut")), key("↓", "\x1b[B", _("Bas")), key("←", "\x1b[D", _("Gauche")), key("→", "\x1b[C", _("Droite")));
if (reads) $("touches").append(button(_("Coller"), async () => { try { term.paste(await navigator.clipboard.readText()); } catch { note(_("Collage refusé")); } term.focus(); }));

(async () => {
  await document.fonts.load('15px "Atkinson Mono"').catch(() => {});
  term.loadAddon(fit);
  term.open($("ecran"));
  term.onData(type);
  mouse($("ecran"));
  // Ctrl+C copie s'il y a une sélection, sinon interrompt ; Ctrl+V colle. Le navigateur s'en charge.
  term.attachCustomKeyEventHandler((e) => !((e.ctrlKey || e.metaKey) && !e.altKey && (e.key === "v" || e.key === "V" || ((e.key === "c" || e.key === "C") && term.hasSelection()))));
  new ResizeObserver(resize).observe($("ecran"));
  window.addEventListener("beforeunload", (e) => { if (session) e.preventDefault(); });
  window.addEventListener("pagehide", () => {
    if (session) fetch(`/api/ssh/session/${session}/close`, { method: "POST", keepalive: true, headers: { "Content-Type": "application/json", "X-Requested-With": "homenetwork" }, body: "{}" });
  });
  window.addEventListener("hashchange", () => location.reload());
  if (host) { $("titre").textContent = host; connect(); } else finish(_("Aucune machine n'est indiquée."), true);
})();
