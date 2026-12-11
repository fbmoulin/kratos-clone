"""SPEC-KC-ACESSO-001 — access gate for the personalizer routes.

R1 closed by default (404 + no CTA on /), R2 401 without the secret and no OpenAI
call, R3 Bearer header or signed `pz_sessao` cookie (never the query string),
R5 login rate limit, R6 PERSONALIZE_MAX_USD per-run cap.
"""

from __future__ import annotations

import io
import json
import shutil
import time
from pathlib import Path
from unittest.mock import patch

import pytest
from PIL import Image

from personalize import acesso
from personalize.pipeline import run_max_usd_from_env

SECRET = "segredo-de-teste"
FIXTURE_DIR = Path(__file__).parent / "fixtures"
BRIEF = {
    "company": "Acme",
    "tagline": "Move fast",
    "audience": "indie devs",
    "category": "developer tools",
    "tone": ["friendly", "direct"],
}


def _png_bytes() -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (16, 16), "blue").save(buf, format="PNG")
    return buf.getvalue()


def _run_form(html_dir: str = "cap1") -> dict:
    return {
        "brief": json.dumps(BRIEF),
        "html_dir": html_dir,
        "logo": (io.BytesIO(_png_bytes()), "logo.png"),
    }


def _hit(client, route: str, html_dir: str = "cap1", **kwargs):
    """Call one of the gated routes with a well-formed request."""
    if route == "page":
        return client.get("/personalize", **kwargs)
    if route == "structure":
        return client.post(
            "/api/personalize/structure",
            data=json.dumps({"brief": "We make tools for indie devs."}),
            content_type="application/json",
            **kwargs,
        )
    if route == "screenshot":
        return client.get(f"/api/personalize/screenshot/{html_dir}?which=before", **kwargs)
    if route == "run":
        return client.post(
            "/api/personalize/run",
            data=_run_form(html_dir),
            content_type="multipart/form-data",
            **kwargs,
        )
    if route == "preview":
        return client.get(f"/personalize/preview/{html_dir}/index.html", **kwargs)
    raise AssertionError(route)


GATED = ["page", "structure", "run", "preview", "screenshot"]


@pytest.fixture
def no_openai():
    """Replace every OpenAI client entry point with a mock that fails if called."""
    boom = AssertionError("OpenAI client must not be constructed")
    with (
        patch("personalize.openai_client.OpenAIBrandClient", side_effect=boom) as direct,
        patch("personalize.pipeline.OpenAIBrandClient", side_effect=boom) as via_pipeline,
    ):
        yield direct, via_pipeline
    assert not direct.called
    assert not via_pipeline.called


@pytest.fixture
def gate_open(monkeypatch):
    monkeypatch.setenv("PERSONALIZE_ACCESS_TOKEN", SECRET)
    return SECRET


# ── R1: closed by default ───────────────────────────────────────────────────


@pytest.mark.parametrize("env_value", [None, "", "   "])
@pytest.mark.parametrize("route", GATED)
def test_gated_routes_404_when_token_unset(
    client, tmp_capture, monkeypatch, no_openai, route, env_value
):
    if env_value is None:
        monkeypatch.delenv("PERSONALIZE_ACCESS_TOKEN", raising=False)
    else:
        monkeypatch.setenv("PERSONALIZE_ACCESS_TOKEN", env_value)
    resp = _hit(client, route, headers={"Authorization": f"Bearer {SECRET}"})
    assert resp.status_code == 404


def test_login_404_when_token_unset(client, monkeypatch):
    monkeypatch.delenv("PERSONALIZE_ACCESS_TOKEN", raising=False)
    resp = client.post("/personalize/entrar", data={"segredo": SECRET})
    assert resp.status_code == 404
    assert "Set-Cookie" not in resp.headers


def test_index_hides_personalize_card_when_token_unset(client, monkeypatch):
    monkeypatch.delenv("PERSONALIZE_ACCESS_TOKEN", raising=False)
    html = client.get("/").data.decode("utf-8")
    assert 'id="personalize-cta"' not in html
    assert 'href="/personalize"' not in html


def test_index_shows_personalize_card_when_token_set(client, gate_open):
    html = client.get("/").data.decode("utf-8")
    assert 'id="personalize-cta"' in html
    assert 'href="/personalize"' in html


# ── R2: 401 without the right secret, OpenAI never reached ──────────────────


@pytest.mark.parametrize(
    "headers",
    [
        {},
        {"Authorization": "Bearer errado"},
        {"Authorization": f"Bearer {SECRET}x"},
        {"Authorization": f"Basic {SECRET}"},
        {"Authorization": SECRET},
    ],
    ids=["none", "wrong", "prefix-extended", "wrong-scheme", "no-scheme"],
)
@pytest.mark.parametrize("route", GATED)
def test_gated_routes_401_without_valid_secret(
    client, tmp_capture, gate_open, no_openai, route, headers
):
    resp = _hit(client, route, headers=headers)
    assert resp.status_code == 401


@pytest.mark.parametrize("route", ["structure", "run", "preview"])
def test_api_401_is_json_with_bearer_challenge(client, tmp_capture, gate_open, no_openai, route):
    resp = _hit(client, route)
    assert resp.status_code == 401
    assert resp.get_json() == {"error": "unauthorized"}
    assert resp.headers["WWW-Authenticate"] == "Bearer"


def test_page_401_shows_password_form_not_intake(client, gate_open):
    resp = client.get("/personalize")
    assert resp.status_code == 401
    html = resp.data.decode("utf-8")
    assert '<form method="post" action="/personalize/entrar">' in html
    assert 'type="password"' in html
    assert 'name="segredo"' in html
    assert "Personalizar site" not in html  # intake form text from personalize.html
    assert SECRET not in html


# ── R3: Bearer header ───────────────────────────────────────────────────────


def test_bearer_opens_page(client, gate_open):
    resp = client.get("/personalize", headers={"Authorization": f"Bearer {SECRET}"})
    assert resp.status_code == 200
    assert b"Personalizar site" in resp.data


def test_bearer_opens_structure(client, gate_open):
    with patch("personalize.openai_client.OpenAIBrandClient") as Mocked:
        Mocked.return_value.structure_brief.return_value = BRIEF
        resp = _hit(client, "structure", headers={"Authorization": f"Bearer {SECRET}"})
    assert resp.status_code == 200
    assert resp.get_json() == BRIEF


def test_bearer_opens_run(client, tmp_capture, gate_open, capture_root):
    with patch("personalize.pipeline.run_pipeline") as mock_run:
        mock_run.return_value = capture_root / tmp_capture / "personalized.html"
        resp = _hit(client, "run", headers={"Authorization": f"Bearer {SECRET}"})
    assert resp.status_code == 200
    assert mock_run.called


def test_bearer_opens_preview(client, tmp_capture, gate_open):
    resp = _hit(client, "preview", headers={"Authorization": f"Bearer {SECRET}"})
    assert resp.status_code == 200
    assert b"<title>orig</title>" in resp.data


# ── R3: cookie from /personalize/entrar ─────────────────────────────────────


def test_login_sets_signed_cookie_and_cookie_opens_routes(client, tmp_capture, gate_open):
    resp = client.post("/personalize/entrar", data={"segredo": SECRET})
    assert resp.status_code == 303
    assert resp.headers["Location"].endswith("/personalize")

    set_cookie = resp.headers["Set-Cookie"]
    attrs = [part.strip() for part in set_cookie.split(";")]
    assert attrs[0].startswith("pz_sessao=")
    assert "HttpOnly" in attrs
    assert "Secure" in attrs
    assert "SameSite=Strict" in attrs
    assert "Max-Age=43200" in attrs
    assert "Path=/" in attrs

    value = attrs[0].split("=", 1)[1]
    assert SECRET not in value
    expires_txt, signature = value.split(".")
    assert int(expires_txt) - time.time() == pytest.approx(12 * 3600, abs=60)
    assert len(signature) == 64  # hex SHA-256

    # The test client keeps the cookie: every gated route now passes.
    assert client.get("/personalize").status_code == 200
    assert _hit(client, "preview").status_code == 200


def test_login_with_wrong_secret_is_401_without_cookie(client, gate_open):
    resp = client.post("/personalize/entrar", data={"segredo": "errado"})
    assert resp.status_code == 401
    assert "Set-Cookie" not in resp.headers
    assert "Senha incorreta" in resp.data.decode("utf-8")


def test_login_with_empty_form_is_401(client, gate_open):
    resp = client.post("/personalize/entrar", data={})
    assert resp.status_code == 401


def _with_cookie(client, value: str):
    client.set_cookie("pz_sessao", value)
    return client.get("/personalize")


def test_expired_cookie_is_rejected(client, gate_open):
    stale = acesso.make_session_value(SECRET, now=time.time() - 12 * 3600 - 5)
    assert _with_cookie(client, stale).status_code == 401


def test_cookie_with_extended_expiry_is_rejected(client, gate_open):
    expires, signature = acesso.make_session_value(SECRET).split(".")
    forged = f"{int(expires) + 86400}.{signature}"
    assert _with_cookie(client, forged).status_code == 401


def test_cookie_with_altered_signature_is_rejected(client, gate_open):
    expires, signature = acesso.make_session_value(SECRET).split(".")
    flipped = ("0" if signature[-1] != "0" else "1") + signature[1:]
    assert _with_cookie(client, f"{expires}.{flipped}").status_code == 401


def test_cookie_signed_with_old_secret_is_rejected(client, gate_open):
    old = acesso.make_session_value("segredo-antigo")
    assert _with_cookie(client, old).status_code == 401


def test_cookie_holding_the_raw_secret_is_rejected(client, gate_open):
    assert _with_cookie(client, SECRET).status_code == 401


@pytest.mark.parametrize("value", ["", "abc", "123", ".", "123.", "abc.def", "١٢٣.abc"])
def test_session_value_rejects_malformed(value):
    assert acesso.session_value_is_valid(value, SECRET) is False


def test_valid_cookie_value_accepted(client, gate_open):
    assert _with_cookie(client, acesso.make_session_value(SECRET)).status_code == 200


# ── R3: query string never carries the secret ───────────────────────────────


@pytest.mark.parametrize(
    "query",
    [
        f"token={SECRET}",
        f"segredo={SECRET}",
        f"PERSONALIZE_ACCESS_TOKEN={SECRET}",
        f"access_token={SECRET}",
        "pz_sessao={cookie}",
    ],
)
def test_query_string_secret_is_ignored(client, gate_open, no_openai, query):
    query = query.format(cookie=acesso.make_session_value(SECRET))
    assert client.get(f"/personalize?{query}").status_code == 401
    resp = client.post(
        f"/api/personalize/structure?{query}",
        data=json.dumps({"brief": "x"}),
        content_type="application/json",
    )
    assert resp.status_code == 401


def test_login_ignores_secret_in_query_string(client, gate_open):
    resp = client.post(f"/personalize/entrar?segredo={SECRET}", data={})
    assert resp.status_code == 401
    assert "Set-Cookie" not in resp.headers


# ── R5: login rate limit ────────────────────────────────────────────────────


def test_login_rate_limited_to_5_per_minute(client, gate_open, monkeypatch):
    import app as app_module

    limiter = app_module.limiter
    assert limiter.initialized
    monkeypatch.setattr(limiter, "enabled", True)
    limiter.reset()
    try:
        statuses = [
            client.post("/personalize/entrar", data={"segredo": "errado"}).status_code
            for _ in range(6)
        ]
        # Even the right secret is refused once the bucket is spent.
        late = client.post("/personalize/entrar", data={"segredo": SECRET})
    finally:
        limiter.reset()
    assert statuses == [401, 401, 401, 401, 401, 429]
    assert late.status_code == 429
    assert "Set-Cookie" not in late.headers


# ── R6: PERSONALIZE_MAX_USD ─────────────────────────────────────────────────


def test_max_usd_defaults_to_050(monkeypatch):
    monkeypatch.delenv("PERSONALIZE_MAX_USD", raising=False)
    assert run_max_usd_from_env() == 0.50


@pytest.mark.parametrize(("raw", "expected"), [("0.25", 0.25), ("2", 2.0), (" 0.1 ", 0.1)])
def test_max_usd_reads_valid_value(monkeypatch, raw, expected):
    monkeypatch.setenv("PERSONALIZE_MAX_USD", raw)
    assert run_max_usd_from_env() == expected


@pytest.mark.parametrize("raw", ["", "abc", "0", "-1", "nan", "inf", "1,5"])
def test_max_usd_invalid_falls_back_to_default(monkeypatch, raw):
    monkeypatch.setenv("PERSONALIZE_MAX_USD", raw)
    assert run_max_usd_from_env() == 0.50


@pytest.fixture
def captured_site(capture_root) -> str:
    site = capture_root / "site-A"
    site.mkdir()
    shutil.copy(FIXTURE_DIR / "sample_captured.html", site / "index.html")
    shutil.copy(FIXTURE_DIR / "sample_inventory.json", site / "_inventory.json")
    return "site-A"


@pytest.mark.parametrize(("raw", "expected"), [("0.25", 0.25), (None, 0.50), ("abc", 0.50)])
def test_run_route_builds_client_with_env_budget(
    client, gate_open, captured_site, monkeypatch, raw, expected
):
    if raw is None:
        monkeypatch.delenv("PERSONALIZE_MAX_USD", raising=False)
    else:
        monkeypatch.setenv("PERSONALIZE_MAX_USD", raw)
    with patch("personalize.pipeline.OpenAIBrandClient") as Mocked:
        instance = Mocked.return_value
        instance.personalize.return_value = {
            "palette": {
                "primary": "#3b82f6",
                "primary_hover": "#60a5fa",
                "primary_pressed": "#2563eb",
                "accent_evidence": "blue",
            },
            "patches": [{"slot_id": "hero.headline", "value": "Brand New"}],
            "images": [],
        }

        async def _no_images(*_a, **_kw):
            return {}

        instance.generate_images_parallel = _no_images
        instance.spent_usd = 0.0
        instance.remaining_usd = expected
        resp = _hit(
            client, "run", html_dir=captured_site, headers={"Authorization": f"Bearer {SECRET}"}
        )
    assert resp.status_code == 200
    Mocked.assert_called_once_with(max_budget_usd=expected)


def test_closed_routes_never_rate_limited(client, monkeypatch):
    """With the gate closed, repeated hits stay 404 (no 429 revealing the route)."""
    monkeypatch.delenv("PERSONALIZE_ACCESS_TOKEN", raising=False)
    codes = {
        client.post(
            "/api/personalize/structure",
            data=json.dumps({"brief": "x"}),
            content_type="application/json",
        ).status_code
        for _ in range(8)
    }
    assert codes == {404}
