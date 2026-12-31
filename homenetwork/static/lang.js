/* Langue de la page. Le français est écrit dans le code et sert de clé : _("Compte {0} créé", nom). Les traductions sont dans lang/<langue>.json,
 * lues aussi par le serveur (lang.py). Ce fichier charge celle qu'il faut, puis les scripts de la page (attribut data-suite). */
"use strict";

const LANGS = { en: "English", fr: "Français", es: "Español", it: "Italiano", de: "Deutsch", pt: "Português" };
/** Un choix gardé dans ce navigateur. Rien en navigation privée. */
function kept(key) { try { return localStorage.getItem(key); } catch { return null; } }
function keep(key, value) { try { localStorage.setItem(key, value); } catch { /* navigation privée */ } return kept(key) === value; }

/** Celle choisie ici, sinon celle du serveur, écrite dans la page. */
const LANG = [kept("lang"), document.documentElement.lang, "en"].find((x) => x in LANGS);
/** Pour les dates et les nombres. */
const LOCALE = { en: "en-GB", fr: "fr-FR", es: "es-ES", it: "it-IT", de: "de-DE", pt: "pt-PT" }[LANG];
document.documentElement.lang = LANG;
let TEXTS = {};

const fillIn = (text, args) => (args.length ? text.replace(/\{(\d+)\}/g, (all, i) => (i < args.length ? args[i] : all)) : text);
/** Le texte dans la langue de la page, {0} et la suite remplacés par `args`. */
const _ = (text, ...args) => fillIn(Object.hasOwn(TEXTS, text) && TEXTS[text] || text, args);

(async (next) => {
  // Fichier absent ou abîmé : la page s'affiche quand même, en français.
  try { TEXTS = await (await fetch(`/static/lang/${LANG}.json`)).json(); } catch { /* voir au-dessus */ }
  for (const src of next) {
    const script = Object.assign(document.createElement("script"), { src });
    const done = new Promise((ok) => { script.onload = script.onerror = ok; });
    document.body.append(script);
    await done;
  }
})(document.currentScript.dataset.suite.split(" "));
