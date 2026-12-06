/*
 * Delegated replacements for inline event handlers (onclick="..." etc.), which
 * the Content-Security-Policy forbids. Templates declare behaviour with data
 * attributes instead:
 *
 *   data-click="fnName"      call window.fnName(...args, event, element) on click
 *   data-change="fnName"     same, on change
 *   data-args='[1, "x"]'     JSON array of arguments (use |tojson in a
 *                            single-quoted attribute, which also escapes quotes)
 *   data-prevent             preventDefault() on the click (the old "return false")
 *   data-confirm="Sure?"     ask before a click or form submit; cancel aborts it
 *   data-autosubmit          submit the enclosing form when the field changes
 */
(function () {
  'use strict';

  function callNamed(el, attr, event) {
    var name = el.getAttribute(attr);
    var fn = window[name];
    if (typeof fn !== 'function') {
      console.error('ui-actions: no global function named', name);
      return undefined;
    }
    var args = [];
    var raw = el.getAttribute('data-args');
    if (raw) {
      try { args = JSON.parse(raw); } catch (e) { console.error('ui-actions: bad data-args', raw); return undefined; }
    }
    return fn.apply(el, args.concat([event, el]));
  }

  document.addEventListener('click', function (event) {
    var confirmEl = event.target.closest('[data-confirm]');
    // Forms are confirmed on submit instead; a submit button inside one is not intercepted here.
    if (confirmEl && confirmEl.tagName !== 'FORM' && !window.confirm(confirmEl.getAttribute('data-confirm'))) {
      event.preventDefault();
      event.stopImmediatePropagation();
      return;
    }
    var el = event.target.closest('[data-click]');
    if (!el) return;
    var result = callNamed(el, 'data-click', event);
    if (result === false || el.hasAttribute('data-prevent')) event.preventDefault();
  });

  document.addEventListener('change', function (event) {
    var auto = event.target.closest('[data-autosubmit]');
    if (auto && auto.form) { auto.form.submit(); return; }
    var el = event.target.closest('[data-change]');
    if (el) callNamed(el, 'data-change', event);
  });

  document.addEventListener('submit', function (event) {
    var form = event.target;
    if (form.hasAttribute && form.hasAttribute('data-confirm') &&
        !window.confirm(form.getAttribute('data-confirm'))) {
      event.preventDefault();
    }
  });
})();
