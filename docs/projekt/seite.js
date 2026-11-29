/* Zwei kleine Dinge: die Linie links zeigt, wo man gerade ist, und die Wegwahl
   hebt in Abbildung und Tabelle einen der drei Zustellwege hervor. Beides ändert nur einen Zustand,
   nichts bewegt sich von selbst. */
(function () {
  "use strict";
  var links = [].slice.call(document.querySelectorAll(".linie a"));
  var abschnitte = links.map(function (a) { return document.getElementById(a.getAttribute("href").slice(1)); });
  function markiere(id) {
    links.forEach(function (a) { if (a.getAttribute("href") === "#" + id) a.setAttribute("aria-current", "true"); else a.removeAttribute("aria-current"); });
    var aktiv = document.querySelector('.linie a[aria-current="true"]');
    if (aktiv && aktiv.scrollIntoView && window.matchMedia("(max-width: 63.99rem)").matches) {
      var leiste = document.querySelector(".linie");
      leiste.scrollLeft = aktiv.getBoundingClientRect().left - leiste.getBoundingClientRect().left + leiste.scrollLeft - 16;
    }
  }
  if ("IntersectionObserver" in window) {
    var sichtbar = {};
    var io = new IntersectionObserver(function (eintraege) {
      eintraege.forEach(function (e) { sichtbar[e.target.id] = e.isIntersecting; });
      for (var i = 0; i < abschnitte.length; i++) { if (abschnitte[i] && sichtbar[abschnitte[i].id]) { markiere(abschnitte[i].id); return; } }
    }, { rootMargin: "-20% 0px -65% 0px" });
    abschnitte.forEach(function (s) { if (s) io.observe(s); });
  }
  markiere(abschnitte[0] ? abschnitte[0].id : "start");

  [].forEach.call(document.querySelectorAll(".wege"), function (box) {
    var tasten = [].slice.call(box.querySelectorAll(".wegwahl button"));
    tasten.forEach(function (t) {
      t.addEventListener("click", function () {
        var w = t.getAttribute("data-weg");
        var schon = t.getAttribute("aria-pressed") === "true";
        tasten.forEach(function (x) { x.setAttribute("aria-pressed", "false"); });
        if (schon || w === "alle") { box.setAttribute("data-weg", "alle"); tasten[0].setAttribute("aria-pressed", "true"); }
        else { box.setAttribute("data-weg", w); t.setAttribute("aria-pressed", "true"); }
      });
    });
  });
})();
