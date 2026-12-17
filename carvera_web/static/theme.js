"use strict";
// Applied synchronously in <head> so a stored light/dark choice is used before first paint.
// Without a stored choice the CSS follows prefers-color-scheme.
(function () {
  try {
    var t = localStorage.getItem("carvera-hub-theme");
    if (t === "dark" || t === "light") document.documentElement.setAttribute("data-theme", t);
  } catch (e) { /* storage blocked: follow the system */ }
})();
