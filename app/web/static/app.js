// Piccoli aiuti dell'interfaccia: funziona tutto anche senza JavaScript.
(function () {
  // Conferma prima delle azioni irreversibili.
  document.querySelectorAll("form[data-confirm]").forEach(function (form) {
    form.addEventListener("submit", function (e) {
      if (!window.confirm(form.dataset.confirm)) e.preventDefault();
    });
  });

  // Avviso personalizzato: scrivere i giorni seleziona l'opzione "Personalizzato".
  document.querySelectorAll("[data-enable-for]").forEach(function (input) {
    var radio = input.form.querySelector('input[name="alert_mode"][value="' + input.dataset.enableFor + '"]');
    function pick() { if (radio) radio.checked = true; }
    input.addEventListener("focus", pick);
    input.addEventListener("input", pick);
  });

  // Aggiunta: se il nome corrisponde a un prodotto noto, propone categoria e unità.
  var data = document.getElementById("known-products");
  var form = document.getElementById("add-form");
  if (data && form) {
    var known = {};
    JSON.parse(data.textContent).forEach(function (p) { known[p.name.toLowerCase()] = p; });
    var name = form.elements.name, hint = document.getElementById("known-hint");
    var unit = form.elements.unit, category = form.elements.category_id;
    var manual = { unit: unit.value, category: category.value }, filled = false;
    unit.addEventListener("change", function () { manual.unit = unit.value; });
    category.addEventListener("change", function () { manual.category = category.value; });
    function check() {
      var p = known[name.value.trim().toLowerCase()];
      hint.hidden = !p;
      if (p) {
        category.value = String(p.category_id);
        unit.value = p.unit;
        filled = true;
      } else if (filled) {
        // il nome non corrisponde più: torna alle scelte fatte a mano
        category.value = manual.category;
        unit.value = manual.unit;
        filled = false;
      }
    }
    name.addEventListener("input", check);
    name.addEventListener("change", check);
    check();
  }
})();
