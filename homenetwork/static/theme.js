// Chargé avant l'affichage pour éviter un flash. Sombre par défaut ; clair ou sombre reste dans ce navigateur. La couleur suit le compte, et ce navigateur s'en souvient.
"use strict";
function setTheme(name) {
  document.documentElement.dataset.theme = name;
  try { localStorage.setItem("theme", name); } catch { /* navigation privée */ }
}
function setColor(name) {
  document.documentElement.dataset.couleur = name;
  try { localStorage.setItem("couleur", name); } catch { /* navigation privée */ }
}
(() => {
  const root = document.documentElement.dataset;
  let theme = null, color = null;
  try { theme = localStorage.getItem("theme"); color = localStorage.getItem("couleur"); } catch { /* navigation privée */ }
  root.theme = theme === "light" ? "light" : "dark";
  if (color) root.couleur = color;
})();
