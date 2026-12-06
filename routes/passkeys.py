"""Passkeys (WebAuthn): register, manage and sign in with them.

A passkey login requires user verification (PIN / biometric on the device), so
it counts as both factors and skips the password and TOTP steps. Credentials
are discoverable, which lets the login page offer a "Sign in with a passkey"
button without asking for an email first.
"""
import time

from flask import abort, flash, jsonify, redirect, request, session, url_for
from webauthn import (
    generate_authentication_options,
    generate_registration_options,
    options_to_json,
    verify_authentication_response,
    verify_registration_response,
)
from webauthn.helpers import base64url_to_bytes, bytes_to_base64url
from webauthn.helpers.exceptions import WebAuthnException
from webauthn.helpers.structs import (
    AuthenticatorSelectionCriteria,
    PublicKeyCredentialDescriptor,
    ResidentKeyRequirement,
    UserVerificationRequirement,
)

from core import (
    app,
    clear_failed_logins,
    get_db,
    is_locked,
    limiter,
    login_required,
    start_session,
)

CHALLENGE_TTL_SECONDS = 300
MAX_PASSKEYS_PER_USER = 10


def rp_id():
    """Relying-party id: WEBAUTHN_RP_ID, or the host being served (without port)."""
    return app.config.get('WEBAUTHN_RP_ID') or request.host.split(':')[0]


def expected_origin():
    return app.config.get('WEBAUTHN_ORIGIN') or f"{request.scheme}://{request.host}"


def _stash_challenge(key, challenge):
    session[key] = {'c': bytes_to_base64url(challenge), 't': int(time.time())}


def _take_challenge(key):
    """Pop a stored challenge (single use); None if missing or older than the TTL."""
    data = session.pop(key, None)
    if not data or time.time() - data['t'] > CHALLENGE_TTL_SECONDS:
        return None
    return base64url_to_bytes(data['c'])


def _passkeys_for(db, author_id):
    return db.execute('SELECT * FROM passkeys WHERE author_id = ? ORDER BY created_at', (author_id,)).fetchall()


@app.route('/admin/passkeys/register/options', methods=['POST'])
@login_required
def passkey_register_options():
    db = get_db()
    existing = _passkeys_for(db, session['user_id'])
    if len(existing) >= MAX_PASSKEYS_PER_USER:
        return jsonify({'error': 'Passkey limit reached. Remove one first.'}), 400
    options = generate_registration_options(
        rp_id=rp_id(),
        rp_name=app.config['APP_NAME'],
        user_id=f"author-{session['user_id']}".encode(),
        user_name=session['user_email'],
        user_display_name=session['user_name'],
        authenticator_selection=AuthenticatorSelectionCriteria(
            resident_key=ResidentKeyRequirement.REQUIRED,
            user_verification=UserVerificationRequirement.REQUIRED,
        ),
        exclude_credentials=[PublicKeyCredentialDescriptor(id=base64url_to_bytes(p['credential_id']))
                             for p in existing],
    )
    _stash_challenge('webauthn_reg', options.challenge)
    return app.response_class(options_to_json(options), mimetype='application/json')


@app.route('/admin/passkeys/register/verify', methods=['POST'])
@login_required
def passkey_register_verify():
    body = request.get_json(silent=True) or {}
    challenge = _take_challenge('webauthn_reg')
    if challenge is None or 'credential' not in body:
        return jsonify({'error': 'Registration expired. Please try again.'}), 400
    try:
        verified = verify_registration_response(
            credential=body['credential'],
            expected_challenge=challenge,
            expected_rp_id=rp_id(),
            expected_origin=expected_origin(),
            require_user_verification=True,
        )
    except (WebAuthnException, ValueError, KeyError, TypeError):
        app.logger.warning("Passkey registration rejected", exc_info=True)
        return jsonify({'error': 'Could not verify the passkey.'}), 400

    db = get_db()
    name = (body.get('name') or '').strip()[:60] or 'Passkey'
    try:
        db.execute(
            'INSERT INTO passkeys (author_id, credential_id, public_key, sign_count, name) VALUES (?, ?, ?, ?, ?)',
            (session['user_id'], bytes_to_base64url(verified.credential_id),
             bytes_to_base64url(verified.credential_public_key), verified.sign_count, name))
        db.commit()
    except Exception:
        # UNIQUE(credential_id): this authenticator is already registered.
        return jsonify({'error': 'This passkey is already registered.'}), 400
    flash(f'Passkey "{name}" added.', 'success')
    return jsonify({'ok': True})


@app.route('/admin/passkeys/<int:passkey_id>/delete', methods=['POST'])
@login_required
def passkey_delete(passkey_id):
    db = get_db()
    row = db.execute('SELECT * FROM passkeys WHERE id = ?', (passkey_id,)).fetchone()
    if row is None or row['author_id'] != session['user_id']:
        abort(404)  # also hides other users' passkey ids
    db.execute('DELETE FROM passkeys WHERE id = ?', (passkey_id,))
    db.commit()
    flash('Passkey removed.', 'success')
    return redirect(url_for('admin_2fa_setup'))


@app.route('/admin/passkey/login/options', methods=['POST'])
@limiter.limit("20 per minute")
def passkey_login_options():
    options = generate_authentication_options(
        rp_id=rp_id(),
        user_verification=UserVerificationRequirement.REQUIRED,
    )
    _stash_challenge('webauthn_auth', options.challenge)
    return app.response_class(options_to_json(options), mimetype='application/json')


@app.route('/admin/passkey/login/verify', methods=['POST'])
@limiter.limit("10 per minute")
def passkey_login_verify():
    body = request.get_json(silent=True) or {}
    challenge = _take_challenge('webauthn_auth')
    credential = body.get('credential')
    failure = (jsonify({'error': 'Passkey sign-in failed.'}), 400)
    if challenge is None or not isinstance(credential, dict):
        return failure

    db = get_db()
    row = db.execute('SELECT * FROM passkeys WHERE credential_id = ?', (credential.get('id'),)).fetchone()
    user = db.execute('SELECT * FROM authors WHERE id = ?', (row['author_id'],)).fetchone() if row else None
    if user is None or is_locked(user):
        return failure
    try:
        verified = verify_authentication_response(
            credential=credential,
            expected_challenge=challenge,
            expected_rp_id=rp_id(),
            expected_origin=expected_origin(),
            credential_public_key=base64url_to_bytes(row['public_key']),
            credential_current_sign_count=row['sign_count'],
            require_user_verification=True,
        )
    except (WebAuthnException, ValueError, KeyError, TypeError):
        app.logger.warning("Passkey sign-in rejected for author %s", user['id'], exc_info=True)
        return failure

    db.execute("UPDATE passkeys SET sign_count = ?, last_used_at = CURRENT_TIMESTAMP WHERE id = ?",
               (verified.new_sign_count, row['id']))
    db.commit()
    clear_failed_logins(db, user['id'])
    start_session(user)
    flash('Successfully logged in with a passkey!', 'success')
    return jsonify({'redirect': url_for('admin_dashboard')})
