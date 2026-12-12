"""Tests for personalize.openai_client — Steps 2/5/6 of the spec.

All tests use mocked OpenAI clients; no network calls. Live E2E lives at
``tests/integration/test_personalize_live.py`` and is gated by
``RUN_OPENAI_LIVE=1``.
"""

from __future__ import annotations

import base64
import inspect
import io
import json
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest
from openai.resources.images import AsyncImages
from PIL import Image

from personalize.openai_client import (
    COST_IMAGE_MEDIUM,
    BudgetExceededError,
    OpenAIBrandClient,
)


def _png_bytes() -> bytes:
    img = Image.new("RGB", (16, 16), "blue")
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


def _mk_response(payload: dict) -> SimpleNamespace:
    return SimpleNamespace(output_text=json.dumps(payload))


# --- structure_brief -------------------------------------------------------


class TestStructureBrief:
    def test_returns_dict(self):
        mock = MagicMock()
        mock.responses.create.return_value = _mk_response(
            {
                "company": "Acme",
                "tagline": "Move fast",
                "audience": "indie devs",
                "category": "developer tools",
                "tone": ["friendly", "direct"],
            }
        )
        client = OpenAIBrandClient(openai_client=mock)
        out = client.structure_brief("We make tools for indie devs.")
        assert out["company"] == "Acme"
        assert out["tone"] == ["friendly", "direct"]

    def test_input_is_sanitized(self):
        mock = MagicMock()
        mock.responses.create.return_value = _mk_response(
            {
                "company": "x",
                "tagline": "y",
                "audience": "z",
                "category": "w",
                "tone": ["a", "b"],
            }
        )
        client = OpenAIBrandClient(openai_client=mock)
        client.structure_brief("hello\x00\x07world")
        kwargs = mock.responses.create.call_args.kwargs
        # The sanitized brief must appear inside the input string somewhere,
        # but null bytes / control chars must NOT.
        flat = json.dumps(kwargs["input"])
        assert "\\u0000" not in flat
        assert "\\u0007" not in flat
        assert "helloworld" in flat

    def test_uses_strict_json_schema(self):
        mock = MagicMock()
        mock.responses.create.return_value = _mk_response(
            {
                "company": "x",
                "tagline": "y",
                "audience": "z",
                "category": "w",
                "tone": ["a", "b"],
            }
        )
        client = OpenAIBrandClient(openai_client=mock)
        client.structure_brief("brief")
        kwargs = mock.responses.create.call_args.kwargs
        text = kwargs["text"]
        assert text["format"]["type"] == "json_schema"
        assert text["format"]["strict"] is True
        assert text["format"]["name"] == "brand_brief"

    def test_budget_guard_blocks_when_exhausted(self):
        mock = MagicMock()
        client = OpenAIBrandClient(openai_client=mock, max_budget_usd=0.001)
        with pytest.raises(BudgetExceededError):
            client.structure_brief("brief")
        mock.responses.create.assert_not_called()

    def test_spent_is_tracked(self):
        mock = MagicMock()
        mock.responses.create.return_value = _mk_response(
            {
                "company": "x",
                "tagline": "y",
                "audience": "z",
                "category": "w",
                "tone": ["a", "b"],
            }
        )
        client = OpenAIBrandClient(openai_client=mock)
        before = client.spent_usd
        client.structure_brief("brief")
        assert client.spent_usd > before


# --- personalize -----------------------------------------------------------


_BASIC_SLOTS = [
    {"id": "hero.headline", "selector": "h1", "type": "text", "max_chars": 60},
    {
        "id": "image.hero",
        "selector": "img",
        "type": "image",
        "width": 1280,
        "height": 800,
    },
]


class TestPersonalize:
    def test_returns_plan(self):
        mock = MagicMock()
        mock.responses.create.return_value = _mk_response(
            {
                "palette": {
                    "primary": "#3b82f6",
                    "primary_hover": "#60a5fa",
                    "primary_pressed": "#2563eb",
                    "accent_evidence": "blue dominant",
                },
                "patches": [{"slot_id": "hero.headline", "value": "New headline"}],
                "images": [{"slot_id": "image.hero", "prompt": "abstract"}],
            }
        )
        client = OpenAIBrandClient(openai_client=mock)
        out = client.personalize(
            {
                "company": "Acme",
                "tagline": "x",
                "audience": "y",
                "category": "z",
                "tone": ["a"],
            },
            _png_bytes(),
            _BASIC_SLOTS,
        )
        assert out["palette"]["primary"] == "#3b82f6"
        assert out["patches"][0]["slot_id"] == "hero.headline"

    def test_schema_uses_closed_enum_of_slot_ids(self):
        mock = MagicMock()
        mock.responses.create.return_value = _mk_response(
            {
                "palette": {
                    "primary": "#000000",
                    "primary_hover": "#111111",
                    "primary_pressed": "#222222",
                    "accent_evidence": "x",
                },
                "patches": [],
                "images": [],
            }
        )
        client = OpenAIBrandClient(openai_client=mock)
        client.personalize(
            {
                "company": "Acme",
                "tagline": "x",
                "audience": "y",
                "category": "z",
                "tone": ["a"],
            },
            _png_bytes(),
            _BASIC_SLOTS,
        )
        kwargs = mock.responses.create.call_args.kwargs
        schema = kwargs["text"]["format"]["schema"]
        text_enum = schema["properties"]["patches"]["items"]["properties"]["slot_id"]["enum"]
        image_enum = schema["properties"]["images"]["items"]["properties"]["slot_id"]["enum"]
        assert text_enum == ["hero.headline"]
        assert image_enum == ["image.hero"]

    def test_logo_must_be_png_or_jpeg(self):
        client = OpenAIBrandClient(openai_client=MagicMock())
        with pytest.raises(ValueError):
            client.personalize(
                {
                    "company": "Acme",
                    "tagline": "x",
                    "audience": "y",
                    "category": "z",
                    "tone": ["a"],
                },
                b"<svg/>",
                _BASIC_SLOTS,
            )

    def test_budget_guard_blocks_when_exhausted(self):
        mock = MagicMock()
        client = OpenAIBrandClient(openai_client=mock, max_budget_usd=0.001)
        with pytest.raises(BudgetExceededError):
            client.personalize(
                {
                    "company": "x",
                    "tagline": "x",
                    "audience": "x",
                    "category": "x",
                    "tone": ["a"],
                },
                _png_bytes(),
                _BASIC_SLOTS,
            )
        mock.responses.create.assert_not_called()


# --- generate_images_parallel ---------------------------------------------

_B64_FALSO = "iVBORw0KGgo="


def _fiel_ao_sdk(metodo: Any) -> AsyncMock:
    """AsyncMock que confere cada chamada contra a assinatura REAL do SDK instalado.

    Um ``MagicMock`` solto aceita qualquer argumento nomeado; foi assim que
    ``images.generate(input_images=...)`` passou verde no CI sem existir no SDK.
    Aqui ``inspect.signature(...).bind`` levanta ``TypeError`` para qualquer
    argumento que o método real não aceite, como aconteceria em produção.
    """
    assinatura = inspect.signature(metodo)
    resposta = SimpleNamespace(data=[SimpleNamespace(b64_json=_B64_FALSO)])

    async def _chamar(*args: Any, **kwargs: Any) -> SimpleNamespace:
        assinatura.bind(None, *args, **kwargs)  # None ocupa o lugar de ``self``
        return resposta

    return AsyncMock(side_effect=_chamar)


def _async_client_fiel() -> SimpleNamespace:
    """Cliente assíncrono falso com ``images.generate`` e ``images.edit`` do SDK real."""
    return SimpleNamespace(
        images=SimpleNamespace(
            generate=_fiel_ao_sdk(AsyncImages.generate),
            edit=_fiel_ao_sdk(AsyncImages.edit),
        )
    )


def _plano(*imagens: tuple[str, str]) -> dict:
    return {
        "palette": {
            "primary": "#000000",
            "primary_hover": "#000000",
            "primary_pressed": "#000000",
            "accent_evidence": "x",
        },
        "patches": [],
        "images": [{"slot_id": sid, "prompt": p} for sid, p in imagens],
    }


_SLOTS_DUAS_IMAGENS = _BASIC_SLOTS + [
    {
        "id": "image.feature.1",
        "selector": "img.f1",
        "type": "image",
        "width": 800,
        "height": 500,
    }
]


class TestGenerateImages:
    @pytest.mark.asyncio
    async def test_returns_bytes_per_slot(self):
        async_client = _async_client_fiel()
        client = OpenAIBrandClient(openai_client=MagicMock(), async_openai_client=async_client)
        out = await client.generate_images_parallel(
            _plano(("image.hero", "abstract")), _BASIC_SLOTS
        )
        assert "image.hero" in out
        assert isinstance(out["image.hero"], bytes)
        async_client.images.edit.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_first_image_generate_rest_edit_with_reference(self):
        async_client = _async_client_fiel()
        client = OpenAIBrandClient(openai_client=MagicMock(), async_openai_client=async_client)
        await client.generate_images_parallel(
            _plano(("image.hero", "first"), ("image.feature.1", "second")),
            _SLOTS_DUAS_IMAGENS,
        )

        # 1ª imagem: geração pura, sem imagem de entrada.
        gerar = async_client.images.generate.await_args_list
        assert len(gerar) == 1
        assert "image" not in gerar[0].kwargs

        # 2ª imagem em diante: rota de edição, com a 1ª imagem como referência.
        editar = async_client.images.edit.await_args_list
        assert len(editar) == 1
        referencias = editar[0].kwargs["image"]
        assert isinstance(referencias, list) and len(referencias) == 1
        nome, conteudo, mime = referencias[0]
        assert nome.endswith(".png")
        assert mime == "image/png"
        assert conteudo == base64.b64decode(_B64_FALSO)
        assert editar[0].kwargs["prompt"].startswith("second.")
        assert "style reference" in editar[0].kwargs["prompt"]
        assert editar[0].kwargs["size"] == "800x500"

    @pytest.mark.asyncio
    async def test_spend_counts_every_image_including_edits(self):
        async_client = _async_client_fiel()
        client = OpenAIBrandClient(openai_client=MagicMock(), async_openai_client=async_client)
        await client.generate_images_parallel(
            _plano(("image.hero", "first"), ("image.feature.1", "second")),
            _SLOTS_DUAS_IMAGENS,
        )
        assert client.spent_usd == pytest.approx(2 * COST_IMAGE_MEDIUM)

    @pytest.mark.asyncio
    async def test_fake_rejects_kwargs_the_real_sdk_rejects(self):
        """Regressão: o falso tem de recusar o argumento inexistente que quebrou a 2ª imagem."""
        async_client = _async_client_fiel()
        with pytest.raises(TypeError, match="input_images"):
            await async_client.images.generate(
                prompt="x",
                model="gpt-image-1",
                input_images=[{"image": f"data:image/png;base64,{_B64_FALSO}"}],
            )

    @pytest.mark.asyncio
    async def test_budget_guard_stops_before_overspend(self):
        async_client = _async_client_fiel()
        client = OpenAIBrandClient(
            openai_client=MagicMock(),
            async_openai_client=async_client,
            max_budget_usd=0.05,
        )
        with pytest.raises(BudgetExceededError):
            await client.generate_images_parallel(_plano(("image.hero", "x")), _BASIC_SLOTS)
        async_client.images.generate.assert_not_called()
        async_client.images.edit.assert_not_called()

    @pytest.mark.asyncio
    async def test_budget_guard_blocks_second_image_before_any_call(self):
        async_client = _async_client_fiel()
        client = OpenAIBrandClient(
            openai_client=MagicMock(),
            async_openai_client=async_client,
            max_budget_usd=COST_IMAGE_MEDIUM * 1.5,
        )
        with pytest.raises(BudgetExceededError):
            await client.generate_images_parallel(
                _plano(("image.hero", "first"), ("image.feature.1", "second")),
                _SLOTS_DUAS_IMAGENS,
            )
        async_client.images.generate.assert_not_called()
        async_client.images.edit.assert_not_called()
