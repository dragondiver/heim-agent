/* Sprachwahl Deutsch/Englisch. Texte stehen doppelt im HTML (lang="de" / lang="en"),
   das CSS blendet die andere Sprache aus. Attribute (aria-label) stehen als data-aria-de/-en. */
(function () {
  "use strict";
  var root = document.documentElement;
  function gemerkt() { try { var s = localStorage.getItem("ha-sprache"); return s === "de" || s === "en" ? s : null; } catch (e) { return null; } }
  function anfang() {
    var q = /[?&]lang=(de|en)\b/.exec(location.search);
    if (q) return q[1];
    var g = gemerkt(); if (g) return g;
    var l = (navigator.languages && navigator.languages[0]) || navigator.language || "en";
    return /^de\b/i.test(l) ? "de" : "en";
  }
  function anwenden(s) {
    root.setAttribute("data-sprache", s); root.lang = s;
    var t = root.getAttribute("data-titel-" + s); if (t) document.title = t;
    [].forEach.call(document.querySelectorAll("[data-aria-" + s + "]"), function (e) { e.setAttribute("aria-label", e.getAttribute("data-aria-" + s)); });
    [].forEach.call(document.querySelectorAll(".sprachwahl"), function (b) { b.setAttribute("aria-label", s === "de" ? "Switch to English" : "Auf Deutsch umschalten"); });
  }
  var jetzt = anfang();
  root.setAttribute("data-sprache", jetzt); root.lang = jetzt;
  document.addEventListener("DOMContentLoaded", function () {
    anwenden(jetzt);
    [].forEach.call(document.querySelectorAll(".sprachwahl"), function (b) {
      b.addEventListener("click", function () {
        jetzt = jetzt === "de" ? "en" : "de"; anwenden(jetzt);
        try { localStorage.setItem("ha-sprache", jetzt); } catch (e) { /* ohne Speicher gilt die Wahl nur auf dieser Seite */ }
      });
    });
  });
})();
