/* Choosing lots for a run: shows what is chosen for each component while the amounts are typed.
   The server checks the amounts again; this only saves a round trip to see the total. */
(function () {
  "use strict";
  Array.prototype.forEach.call(document.querySelectorAll(".lot-group"), function (group) {
    var inputs = group.querySelectorAll('input[name^="lot_"]');
    var shown = group.querySelector("[data-chosen]");
    var need = parseFloat(group.getAttribute("data-need")) || 0;
    var unit = group.getAttribute("data-unit") || "";
    var extra = group.hasAttribute("data-extra");
    group.addEventListener("input", function () {
      var total = 0;
      var valid = true;
      Array.prototype.forEach.call(inputs, function (input) {
        var text = input.value.trim().replace(",", ".");
        var value = text === "" ? 0 : Number(text);
        var bad = !isFinite(value) || value < 0;
        input.setAttribute("aria-invalid", bad ? "true" : "false");
        if (bad) valid = false; else total += value;
      });
      shown.textContent = valid ? total.toLocaleString("en-US", { maximumFractionDigits: 6 }) + " " + unit : "—";
      group.classList.toggle("is-off", !extra && (!valid || Math.abs(total - need) > 0.00001));
    });
  });
})();
