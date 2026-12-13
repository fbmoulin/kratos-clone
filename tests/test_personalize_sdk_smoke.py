"""SPEC-KC-001 R1 — the real openai SDK against a fake local HTTP server.

Every other personalize test replaces the SDK with MagicMock/AsyncMock or a
signature-checked fake. None of them sends a real request, so a change in how
the installed SDK builds the request (path, body shape, multipart for edits)
stays invisible. This file keeps the SDK exactly as installed and only swaps
the network: a ThreadingHTTPServer on 127.0.0.1, an ephemeral port, a dummy
key. Nothing leaves the machine and no real OPENAI_API_KEY is read.

R1.1 structure_brief, personalize and generate_images_parallel (2 slots) run
     through the SDK; R1.2 a parameter the SDK rejects fails here with the SDK's
     own error; R1.3 local only; R1.4 the JSON/multipart bodies are asserted;
     R1.5 POST /api/personalize/structure answers 200 with the 5 keys while
     the route builds OpenAI() from the environment.
"""

from __future__ import annotations

import asyncio
import base64
import io
import json
import threading
from collections.abc import Iterator
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

import pytest
from openai import AsyncOpenAI, OpenAI
from PIL import Image

from personalize.openai_client import OpenAIBrandClient

BRIEF = {
    "company": "Acme",
    "tagline": "Move fast",
    "audience": "indie devs",
    "category": "developer tools",
    "tone": ["friendly", "direct"],
}

PLAN = {
    "palette": {
        "primary": "#1a73e8",
        "primary_hover": "#4a8ff0",
        "primary_pressed": "#155cba",
        "accent_evidence": "blue logo mark",
    },
    "patches": [{"slot_id": "hero_title", "value": "Ship faster"}],
    "images": [
        {"slot_id": "hero_img", "prompt": "a rocket over a laptop"},
        {"slot_id": "feature_img", "prompt": "a calm desk with a plant"},
    ],
}

SLOTS = [
    {"id": "hero_title", "type": "text", "max_chars": 40},
    {"id": "hero_img", "type": "image", "width": 1024, "height": 1024},
    {"id": "feature_img", "type": "image", "width": 1536, "height": 1024},
]


def _png(color: str = "blue", size: int = 16) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (size, size), color).save(buf, format="PNG")
    return buf.getvalue()


PNG_B64 = base64.b64encode(_png("red", 1)).decode("ascii")


@dataclass
class Recorded:
    path: str
    content_type: str
    body: bytes

    def json(self) -> Any:
        return json.loads(self.body)


@dataclass
class FakeOpenAI:
    """State shared between the test and the request handler."""

    base_url: str = ""
    requests: list[Recorded] = field(default_factory=list)
    output_texts: list[str] = field(default_factory=list)
    lock: threading.Lock = field(default_factory=threading.Lock)

    def by_path(self, suffix: str) -> list[Recorded]:
        return [r for r in self.requests if r.path.endswith(suffix)]


def _response_body(output_text: str) -> dict[str, Any]:
    # Minimal Responses API object: the SDK's `output_text` property concatenates
    # every output[].content[] item whose type is "output_text".
    return {
        "id": "resp_fake",
        "object": "response",
        "created_at": 0,
        "model": "gpt-5-mini",
        "status": "completed",
        "output": [
            {
                "id": "msg_fake",
                "type": "message",
                "role": "assistant",
                "status": "completed",
                "content": [{"type": "output_text", "text": output_text, "annotations": []}],
            }
        ],
        "parallel_tool_calls": False,
        "tool_choice": "auto",
        "tools": [],
    }


def _make_handler(state: FakeOpenAI) -> type[BaseHTTPRequestHandler]:
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args: Any) -> None:  # keep pytest output clean
            pass

        def do_POST(self) -> None:  # noqa: N802 — stdlib naming
            length = int(self.headers.get("Content-Length") or 0)
            body = self.rfile.read(length)
            rec = Recorded(self.path, self.headers.get("Content-Type", ""), body)
            with state.lock:
                state.requests.append(rec)
                if self.path == "/v1/responses":
                    payload = _response_body(state.output_texts.pop(0))
                elif self.path in ("/v1/images/generations", "/v1/images/edits"):
                    payload = {"created": 0, "data": [{"b64_json": PNG_B64}]}
                else:
                    self.send_error(404, f"fake server: unknown path {self.path}")
                    return
            raw = json.dumps(payload).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

    return Handler


@pytest.fixture
def fake_openai(monkeypatch: pytest.MonkeyPatch) -> Iterator[FakeOpenAI]:
    # The sandbox/CI may route HTTP through a proxy; loopback must bypass it.
    for var in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "http_proxy", "https_proxy"):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setenv("NO_PROXY", "127.0.0.1,localhost")
    monkeypatch.setenv("no_proxy", "127.0.0.1,localhost")

    state = FakeOpenAI()
    server = ThreadingHTTPServer(("127.0.0.1", 0), _make_handler(state))
    state.base_url = f"http://127.0.0.1:{server.server_address[1]}/v1"
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield state
    finally:
        server.shutdown()
        server.server_close()


def _brand_client(fake: FakeOpenAI) -> OpenAIBrandClient:
    return OpenAIBrandClient(
        openai_client=OpenAI(api_key="test", base_url=fake.base_url, max_retries=0),
        async_openai_client=AsyncOpenAI(api_key="test", base_url=fake.base_url, max_retries=0),
        max_budget_usd=1.0,
    )


def test_structure_brief_real_sdk(fake_openai: FakeOpenAI) -> None:
    fake_openai.output_texts.append(json.dumps(BRIEF))

    out = _brand_client(fake_openai).structure_brief("We make tools for indie devs.")

    assert out == BRIEF
    (req,) = fake_openai.by_path("/responses")
    body = req.json()
    assert body["model"] == "gpt-5-mini"
    fmt = body["text"]["format"]
    assert fmt["type"] == "json_schema"
    assert fmt["name"] == "brand_brief"
    assert fmt["strict"] is True
    assert [m["role"] for m in body["input"]] == ["system", "user"]


def test_personalize_real_sdk_sends_input_image(fake_openai: FakeOpenAI) -> None:
    fake_openai.output_texts.append(json.dumps(PLAN))

    plan = _brand_client(fake_openai).personalize(BRIEF, _png(), SLOTS)

    assert plan == PLAN
    (req,) = fake_openai.by_path("/responses")
    body = req.json()
    fmt = body["text"]["format"]
    assert fmt["type"] == "json_schema"
    assert fmt["strict"] is True
    user_content = body["input"][1]["content"]
    kinds = [part["type"] for part in user_content]
    assert kinds == ["input_text", "input_image"]
    assert user_content[1]["image_url"].startswith("data:image/png;base64,")


def test_generate_two_images_real_sdk(fake_openai: FakeOpenAI) -> None:
    client = _brand_client(fake_openai)

    images = asyncio.run(client.generate_images_parallel(PLAN, SLOTS))

    assert set(images) == {"hero_img", "feature_img"}
    assert all(img.startswith(b"\x89PNG") for img in images.values())
    # 1st image: JSON body on /images/generations, no reference image field.
    (gen,) = fake_openai.by_path("/images/generations")
    gen_body = gen.json()
    assert gen_body["model"] == "gpt-image-1"
    assert gen_body["size"] == "1024x1024"
    assert gen_body["quality"] == "medium"
    assert "input_images" not in gen_body
    # 2nd image: multipart on /images/edits carrying the 1st image as reference.
    (edit,) = fake_openai.by_path("/images/edits")
    assert edit.content_type.startswith("multipart/form-data")
    assert b'name="image' in edit.body
    assert b"referencia-estilo.png" in edit.body
    assert b"1536x1024" in edit.body
    assert b"medium" in edit.body
    assert client.spent_usd == pytest.approx(0.14)


def test_structure_route_200_with_fake_server(
    fake_openai: FakeOpenAI, client: Any, personalize_auth: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    # `personalize_auth` opens the access gate and sets the Bearer header on `client`.
    # The route builds OpenAIBrandClient() -> OpenAI() with no arguments, so this
    # also proves the 3.x SDK still reads the key and base URL from the environment.
    monkeypatch.setenv("OPENAI_API_KEY", "test")
    monkeypatch.setenv("OPENAI_BASE_URL", fake_openai.base_url)
    fake_openai.output_texts.append(json.dumps(BRIEF))

    resp = client.post(
        "/api/personalize/structure",
        data=json.dumps({"brief": "We make tools for indie devs."}),
        content_type="application/json",
    )

    assert resp.status_code == 200, resp.get_data(as_text=True)
    assert set(resp.get_json()) == {"company", "tagline", "audience", "category", "tone"}
    assert len(fake_openai.by_path("/responses")) == 1
