// Small interaction effects: hold to confirm, magnetic buttons, tab pill glide, button progress, loading skeleton.
// Loaded in <head> without defer, so the page-transition events below are heard before the first paint.
(function () {
  'use strict';
  var root = document.documentElement;
  var calm = window.matchMedia('(prefers-reduced-motion: reduce)').matches;

  // Tab pill glide: the chosen tab carries the same name on both pages, so the browser slides it across.
  function namePills() {
    document.querySelectorAll('.content :is(.seg.active, .dash-tab.active, .tab.active, .tabs a.active)').forEach(function (el, i) {
      el.style.viewTransitionName = 'pill-' + i;
    });
  }
  window.addEventListener('pageswap', namePills);
  window.addEventListener('pagereveal', namePills);

  // Menu glide: the highlight starts where the last page had it, when that link is in the same menu.
  document.addEventListener('DOMContentLoaded', function () {
    ['.topnav-group', '.topnav-screens:not([hidden]) a'].forEach(function (selector) {
      var now = document.querySelector(selector + '.active');
      if (!now) return;
      var href = now.getAttribute('href'), last = null;
      try { last = sessionStorage.getItem(selector); sessionStorage.setItem(selector, href); } catch (e) {}
      var was = last && last !== href && now.parentElement.querySelector('a[href="' + last + '"]');
      if (calm || !was) return;
      var from = was.getBoundingClientRect(), to = now.getBoundingClientRect();
      now.animate([
        { left: (from.left - to.left) + 'px', right: 'auto', width: from.width + 'px' },
        { left: '0px', right: 'auto', width: to.width + 'px' }
      ], { duration: 340, easing: 'cubic-bezier(.65, 0, .25, 1)', pseudoElement: '::before' });
    });
  });

  // Hold to confirm: a button with data-hold acts only after it is held down.
  var HOLD = 1000, held = null, timer = 0;
  function start(button) {
    if (held) return;
    held = button;
    button.classList.add('is-holding');
    timer = setTimeout(function () {
      var b = held;
      stop();
      b.fxDone = true;
      b.click();
      b.fxDone = false;
    }, HOLD);
  }
  function stop() {
    clearTimeout(timer);
    if (held) held.classList.remove('is-holding');
    held = null;
  }
  function holder(e) { return e.target.closest && e.target.closest('[data-hold]'); }
  document.addEventListener('pointerdown', function (e) { var b = holder(e); if (b && e.button === 0) start(b); });
  document.addEventListener('keydown', function (e) {
    var b = holder(e);
    if (b && (e.key === 'Enter' || e.key === ' ')) { e.preventDefault(); if (!e.repeat) start(b); }
  });
  ['pointerup', 'pointercancel', 'keyup'].forEach(function (name) { document.addEventListener(name, stop); });
  document.addEventListener('pointerout', function (e) { if (held && !held.contains(e.relatedTarget)) stop(); });
  document.addEventListener('click', function (e) {
    var b = holder(e);
    if (b && !b.fxDone) { e.preventDefault(); e.stopPropagation(); }
  }, true);

  // Magnetic buttons: the main buttons lean a few pixels towards the pointer.
  var magnet = null;
  if (!calm && window.matchMedia('(hover: hover) and (pointer: fine)').matches) {
    document.addEventListener('pointermove', function (e) {
      var b = e.target.closest && e.target.closest('.content button[type="submit"]:not(.btn-ghost):not(td button), .content .btn-primary');
      if (magnet && magnet !== b) { magnet.style.translate = ''; magnet = null; }
      if (!b) return;
      magnet = b;
      b.classList.add('fx-magnet');
      var r = b.getBoundingClientRect();
      b.style.translate = ((e.clientX - r.left - r.width / 2) * 0.16) + 'px ' + ((e.clientY - r.top - r.height / 2) * 0.28) + 'px';
    });
  }

  // Button to progress, and a skeleton when the next page is slow to arrive.
  var wait = 0, giveUp = 0;
  function reset() {
    clearTimeout(wait);
    clearTimeout(giveUp);
    root.classList.remove('fx-loading');
    document.querySelectorAll('.is-busy').forEach(function (b) { b.classList.remove('is-busy'); b.removeAttribute('aria-busy'); });
  }
  function leaving() {
    reset();
    wait = setTimeout(function () { root.classList.add('fx-loading'); }, 250);
    // A response that is a file download never leaves the page.
    giveUp = setTimeout(reset, 8000);
  }
  window.addEventListener('pageshow', reset);
  // On window, so that every other handler has had its chance to cancel.
  window.addEventListener('submit', function (e) {
    var form = e.target, button = e.submitter;
    if (e.defaultPrevented || form.target || /export/.test(button && button.formAction || form.action)) return;
    leaving();
    if (button) { button.classList.add('is-busy'); button.setAttribute('aria-busy', 'true'); }
  });
  window.addEventListener('click', function (e) {
    var a = e.target.closest && e.target.closest('a[href]');
    if (!a || e.defaultPrevented || e.button || e.ctrlKey || e.metaKey || e.shiftKey || e.altKey) return;
    if (a.target || a.hasAttribute('download') || a.origin !== location.origin || /export/.test(a.pathname)) return;
    if (a.pathname === location.pathname && a.search === location.search && a.hash) return;
    leaving();
  });
})();
