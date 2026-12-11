"""Access gate for the personalizer (SPEC-KC-ACESSO-001).

Closed by default: without ``PERSONALIZE_ACCESS_TOKEN`` the gated routes answer
404. With it, a request passes only with ``Authorization: Bearer <secret>`` or a
``pz_sessao`` cookie issued by ``POST /personalize/entrar``. The cookie never
holds the secret: it is ``<expires_epoch>.<hmac_sha256_hex>`` keyed by the
secret, validated statelessly, so rotating the secret voids every session.
Query-string values are never read.
"""

from __future__ import annotations

import functools
import hashlib
import hmac
import os
import time
from collections.abc import Callable
from typing import Literal, ParamSpec

import structlog
from flask import Response, abort, jsonify, make_response, redirect, render_template, request
from flask.typing import ResponseReturnValue

log = structlog.get_logger("personalize.acesso")

TOKEN_ENV = "PERSONALIZE_ACCESS_TOKEN"
COOKIE_NAME = "pz_sessao"
SESSION_SECONDS = 12 * 60 * 60
LOGIN_TEMPLATE = "personalize_entrar.html"

P = ParamSpec("P")
Decision = Literal["closed", "denied", "allowed"]


def configured_secret() -> str | None:
    """The access secret, or None when unset/empty (gate closed)."""
    value = os.environ.get(TOKEN_ENV, "").strip()
    return value or None


def is_enabled() -> bool:
    return configured_secret() is not None


def _sign(secret: str, expires: int) -> str:
    return hmac.new(secret.encode(), str(expires).encode(), hashlib.sha256).hexdigest()


def make_session_value(secret: str, now: float | None = None) -> str:
    expires = int(time.time() if now is None else now) + SESSION_SECONDS
    return f"{expires}.{_sign(secret, expires)}"


def session_value_is_valid(value: str | None, secret: str, now: float | None = None) -> bool:
    if not value:
        return False
    expires_txt, sep, signature = value.partition(".")
    if not sep or not (expires_txt.isascii() and expires_txt.isdigit()):
        return False
    expires = int(expires_txt)
    expected = _sign(secret, expires)
    if not hmac.compare_digest(signature.encode(), expected.encode()):
        return False
    return expires > (time.time() if now is None else now)


def _bearer_is_valid(secret: str) -> bool:
    scheme, _, value = request.headers.get("Authorization", "").partition(" ")
    if scheme.lower() != "bearer" or not value.strip():
        return False
    return hmac.compare_digest(value.strip().encode(), secret.encode())


def decide() -> Decision:
    secret = configured_secret()
    if secret is None:
        return "closed"
    if _bearer_is_valid(secret) or session_value_is_valid(request.cookies.get(COOKIE_NAME), secret):
        return "allowed"
    return "denied"


def _login_page(error: bool, status: int) -> Response:
    resp = make_response(render_template(LOGIN_TEMPLATE, error=error), status)
    resp.headers["Cache-Control"] = "no-store"
    return resp


def require_access(
    *, page: bool = False
) -> Callable[[Callable[P, ResponseReturnValue]], Callable[P, ResponseReturnValue]]:
    """Gate a view: 404 when closed, 401 without the secret, else run the view.

    ``page=True`` answers the 401 with the password form instead of JSON.
    """

    def decorator(view: Callable[P, ResponseReturnValue]) -> Callable[P, ResponseReturnValue]:
        @functools.wraps(view)
        def wrapper(*args: P.args, **kwargs: P.kwargs) -> ResponseReturnValue:
            decision = decide()
            if decision == "closed":
                abort(404)
            if decision == "denied":
                log.info("personalize_access_denied", path=request.path)
                if page:
                    return _login_page(error=False, status=401)
                resp = jsonify({"error": "unauthorized"})
                resp.headers["WWW-Authenticate"] = "Bearer"
                return resp, 401
            return view(*args, **kwargs)

        return wrapper

    return decorator


def login() -> ResponseReturnValue:
    """POST /personalize/entrar: exchange the secret (form field) for a session cookie."""
    secret = configured_secret()
    if secret is None:
        abort(404)
    provided = request.form.get("segredo", "")
    if not hmac.compare_digest(provided.encode(), secret.encode()):
        log.warning("personalize_login_failed")
        return _login_page(error=True, status=401)
    resp = redirect("/personalize", code=303)
    resp.set_cookie(
        COOKIE_NAME,
        make_session_value(secret),
        max_age=SESSION_SECONDS,
        path="/",
        secure=True,
        httponly=True,
        samesite="Strict",
    )
    log.info("personalize_login_ok")
    return resp
