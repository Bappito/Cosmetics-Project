// Reorder the top menu in place: drag a tab to its new spot (or move it with the arrow keys), then save.
(function () {
  var header = document.querySelector('.topnav');
  var start = header && header.querySelector('.menu-edit-start');
  var bar = header && header.querySelector('.menu-edit-bar');
  if (!start || !bar) return;

  var TABS = '.topnav-group, .topnav-screens .nav-item';
  var areas = header.querySelector('.topnav-groups');
  var rows = Array.prototype.slice.call(header.querySelectorAll('.topnav-screens'));
  var form = bar.querySelector('form');
  var status = bar.querySelector('[role="status"]');
  var rtl = document.documentElement.dir === 'rtl';
  var editing = false;
  var drag = null;   // the tab being held, and where it was pressed
  var moved = false; // the press turned into a drag, so its click does nothing

  function tabOf(node) {
    var tab = node && node.closest ? node.closest(TABS) : null;
    return tab && header.contains(tab) ? tab : null;
  }

  // Show the screens of one area under the areas, without opening any page.
  function showArea(key) {
    rows.forEach(function (row) { row.hidden = row.dataset.area !== key; });
    Array.prototype.forEach.call(areas.children, function (tab) {
      tab.classList.toggle('is-shown', tab.dataset.area === key);
    });
  }

  function place(tab, other, after) {
    var next = after ? other.nextElementSibling : other;
    if (next === tab || (after && other.nextElementSibling === tab)) return false;
    tab.parentElement.insertBefore(tab, next);
    return true;
  }

  function announce(tab) {
    var tabs = Array.prototype.slice.call(tab.parentElement.children);
    status.textContent = tab.textContent.trim() + ' · ' + (tabs.indexOf(tab) + 1) + '/' + tabs.length;
  }

  // Put the held tab where the pointer is now.
  function follow(e) {
    if (!moved && Math.abs(e.clientX - drag.x) + Math.abs(e.clientY - drag.y) < 6) return;
    moved = true;
    drag.tab.classList.add('is-dragging');
    var other = tabOf(document.elementFromPoint(e.clientX, e.clientY));
    // A tab moves within its own row: areas among areas, screens within their area.
    if (!other || other === drag.tab || other.parentElement !== drag.tab.parentElement) return;
    var box = other.getBoundingClientRect();
    var middle = box.left + box.width / 2;
    place(drag.tab, other, rtl ? e.clientX < middle : e.clientX > middle);
  }

  function finish(e) {
    if (!drag) return;
    // A quick drag can end beyond the last movement the browser reported.
    if (e.type === 'pointerup') follow(e);
    drag.tab.classList.remove('is-dragging');
    if (moved) announce(drag.tab);
    drag = null;
  }

  function begin() {
    editing = true;
    header.classList.add('is-editing');
    bar.hidden = false;
    start.setAttribute('aria-pressed', 'true');
    var open = areas.querySelector('.active') || areas.firstElementChild;
    showArea(open.dataset.area);
    open.focus();
  }

  // Loading the page again puts everything back as it was saved.
  function cancel() { window.location.reload(); }

  start.addEventListener('click', function () { if (editing) cancel(); else begin(); });
  bar.querySelector('.menu-edit-cancel').addEventListener('click', cancel);

  header.addEventListener('click', function (e) {
    var tab = tabOf(e.target);
    if (!editing || !tab) return;
    e.preventDefault();
    if (!moved && tab.classList.contains('topnav-group')) showArea(tab.dataset.area);
    moved = false;
  }, true);

  header.addEventListener('dragstart', function (e) { if (editing) e.preventDefault(); });

  header.addEventListener('pointerdown', function (e) {
    var tab = tabOf(e.target);
    if (!editing || !tab || e.button !== 0) return;
    moved = false;
    drag = { tab: tab, x: e.clientX, y: e.clientY };
  });

  window.addEventListener('pointermove', function (e) {
    if (drag) follow(e);
  });

  window.addEventListener('pointerup', finish);
  window.addEventListener('pointercancel', finish);

  document.addEventListener('keydown', function (e) {
    if (!editing) return;
    if (e.key === 'Escape') { cancel(); return; }
    var tab = tabOf(e.target);
    if (!tab || (e.key !== 'ArrowLeft' && e.key !== 'ArrowRight')) return;
    e.preventDefault();
    var later = e.key === (rtl ? 'ArrowLeft' : 'ArrowRight');
    var other = later ? tab.nextElementSibling : tab.previousElementSibling;
    if (other && place(tab, other, later)) {
      tab.focus();
      announce(tab);
    }
  });

  form.addEventListener('submit', function () {
    function keys(nodes, name) {
      return Array.prototype.map.call(nodes, function (node) { return node.dataset[name]; }).join(',');
    }
    form.elements.areas.value = keys(areas.children, 'area');
    form.elements.items.value = keys(header.querySelectorAll('.topnav-screens .nav-item'), 'screen');
  });
})();
