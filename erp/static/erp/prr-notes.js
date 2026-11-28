// PRR notes: a note is saved when the user leaves its field.
(function () {
  var script = document.currentScript;
  var url = script.dataset.url;
  var token = document.body.dataset.csrf;

  Array.prototype.forEach.call(document.querySelectorAll('.prr-note-input'), function (field) {
    var cell = field.closest('td');
    var status = cell.querySelector('.prr-note-status');
    var auto = cell.querySelector('.prr-note-auto');
    var saved = field.value;
    var queue = Promise.resolve();  // saves of one field run in the order they were made

    function show(text, failed) {
      status.textContent = text;
      status.classList.toggle('is-failed', !!failed);
    }

    function save(value) {
      var body = new URLSearchParams({ sku: field.dataset.sku, note: value });
      show(script.dataset.saving);
      return fetch(url, { method: 'POST', headers: { 'X-CSRFToken': token }, body: body, credentials: 'same-origin' })
        .then(function (response) {
          var type = response.headers.get('Content-Type') || '';
          if (type.indexOf('json') === -1) throw new Error(script.dataset.failed);
          return response.json().then(function (data) {
            if (!response.ok) throw new Error(data.error || script.dataset.failed);
            return data;
          });
        })
        .then(function (data) {
          saved = data.note;
          // Keep what the user typed meanwhile.
          if (field.value === value) field.value = data.note;
          auto.hidden = !(data.typed && data.auto);
          auto.querySelector('span').textContent = data.auto;
          show(script.dataset.saved);
        })
        .catch(function (error) {
          show(error.message && error.message !== 'Failed to fetch' ? error.message : script.dataset.failed, true);
        });
    }

    field.addEventListener('input', function () { show(''); });
    field.addEventListener('change', function () {
      var value = field.value;
      if (value === saved) return;
      queue = queue.then(function () { return save(value); });
    });
  });

  // Leaving the page with the cursor still in a field saves it first.
  window.addEventListener('beforeunload', function () {
    var active = document.activeElement;
    if (active && active.classList.contains('prr-note-input')) active.blur();
  });
})();
