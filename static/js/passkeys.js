/*
 * WebAuthn client for passkey registration (admin/2fa page) and sign-in (login
 * page). Wired up through data-click (see ui-actions.js); the CSRF token comes
 * from the button's data-csrf attribute. Conversion is done by hand rather than
 * with PublicKeyCredential.parse*FromJSON so older browsers work too.
 */
(function () {
  'use strict';

  function b64urlToBuf(s) {
    s = s.replace(/-/g, '+').replace(/_/g, '/');
    while (s.length % 4) s += '=';
    var bin = atob(s), out = new Uint8Array(bin.length);
    for (var i = 0; i < bin.length; i++) out[i] = bin.charCodeAt(i);
    return out.buffer;
  }

  function bufToB64url(buf) {
    var bytes = new Uint8Array(buf), s = '';
    for (var i = 0; i < bytes.length; i++) s += String.fromCharCode(bytes[i]);
    return btoa(s).replace(/\+/g, '-').replace(/\//g, '_').replace(/=+$/, '');
  }

  function showError(msg) {
    var box = document.getElementById('passkeyError');
    if (box) { box.textContent = msg; box.style.display = ''; }
  }

  function post(url, csrf, body) {
    return fetch(url, {
      method: 'POST',
      credentials: 'same-origin',
      headers: { 'Content-Type': 'application/json', 'X-CSRFToken': csrf },
      body: JSON.stringify(body || {})
    }).then(function (r) {
      return r.json().catch(function () { return {}; }).then(function (data) {
        if (!r.ok) throw new Error(data.error || 'Request failed (' + r.status + ')');
        return data;
      });
    });
  }

  function describeError(err) {
    if (err && err.name === 'NotAllowedError') return 'Cancelled or timed out.';
    return (err && err.message) || 'Something went wrong.';
  }

  window.registerPasskey = function (event, btn) {
    btn = btn || event.currentTarget;
    var csrf = btn.getAttribute('data-csrf');
    var nameField = document.getElementById('passkeyName');
    btn.disabled = true;
    post('/admin/passkeys/register/options', csrf).then(function (opts) {
      opts.challenge = b64urlToBuf(opts.challenge);
      opts.user.id = b64urlToBuf(opts.user.id);
      (opts.excludeCredentials || []).forEach(function (c) { c.id = b64urlToBuf(c.id); });
      return navigator.credentials.create({ publicKey: opts });
    }).then(function (cred) {
      return post('/admin/passkeys/register/verify', csrf, {
        name: nameField ? nameField.value : '',
        credential: {
          id: cred.id,
          rawId: bufToB64url(cred.rawId),
          type: cred.type,
          response: {
            clientDataJSON: bufToB64url(cred.response.clientDataJSON),
            attestationObject: bufToB64url(cred.response.attestationObject),
            transports: cred.response.getTransports ? cred.response.getTransports() : []
          },
          clientExtensionResults: cred.getClientExtensionResults ? cred.getClientExtensionResults() : {}
        }
      });
    }).then(function () {
      window.location.reload();
    }).catch(function (err) {
      showError(describeError(err));
      btn.disabled = false;
    });
  };

  window.loginWithPasskey = function (event, btn) {
    btn = btn || event.currentTarget;
    var csrf = btn.getAttribute('data-csrf');
    btn.disabled = true;
    post('/admin/passkey/login/options', csrf).then(function (opts) {
      opts.challenge = b64urlToBuf(opts.challenge);
      (opts.allowCredentials || []).forEach(function (c) { c.id = b64urlToBuf(c.id); });
      return navigator.credentials.get({ publicKey: opts });
    }).then(function (cred) {
      return post('/admin/passkey/login/verify', csrf, {
        credential: {
          id: cred.id,
          rawId: bufToB64url(cred.rawId),
          type: cred.type,
          response: {
            clientDataJSON: bufToB64url(cred.response.clientDataJSON),
            authenticatorData: bufToB64url(cred.response.authenticatorData),
            signature: bufToB64url(cred.response.signature),
            userHandle: cred.response.userHandle ? bufToB64url(cred.response.userHandle) : null
          },
          clientExtensionResults: cred.getClientExtensionResults ? cred.getClientExtensionResults() : {}
        }
      });
    }).then(function (data) {
      window.location.href = data.redirect;
    }).catch(function (err) {
      showError(describeError(err));
      btn.disabled = false;
    });
  };

  // Show the passkey UI only where the browser can do WebAuthn.
  document.addEventListener('DOMContentLoaded', function () {
    var supported = !!(window.PublicKeyCredential && navigator.credentials);
    var show = function (id, on) { var el = document.getElementById(id); if (el) el.style.display = on ? '' : 'none'; };
    show('passkeyLogin', supported);
    show('passkeySupported', supported);
    show('passkeyUnsupported', !supported && !!document.getElementById('passkeyUnsupported'));
  });
})();
