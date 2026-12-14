"""Attachments on the wire — every provider transport actually delivers an image block.

A chat message's content can be a block list
([{type: "text", text}, {type: "image", mediaType, data, name}]); these tests
capture what each transport actually SENDS and pin the image in that API's own
shape: an OpenAI-compatible content part ({type: image_url, image_url: {url}}),
an Anthropic source block ({type: image, source: {type: base64, ...}}), a Gemini
inline_data Part. Text-only messages must produce byte-identical requests to the
verbatim pass-through every transport used before — pinned here with identity
checks, not just equality. All network calls are faked; no key is real.
"""

from __future__ import annotations

import base64
import json

import pytest

from suijin.modules.providers import lib as providers


def _gemini_types():
    """The real google.genai.types where the SDK exists; a minimal faithful fake
    where it doesn't (the SDK is not in requirements — a clean checkout must run
    green-or-skipped, never failed — Leader note 2026-12-13). The Gemini wire
    conversion is worth coverage everywhere; where the SDK exists, the REAL one
    is what the tests exercise."""
    try:
        from google.genai import types as real_types

        return real_types
    except Exception:  # noqa: BLE001 — the fake below is only for SDK-less environments
        import types as _pytypes

        module = _pytypes.ModuleType("google.genai.types")

        class _Blob:
            def __init__(self, data=None, mime_type=None):
                self.data, self.mime_type = data, mime_type

        class _Part:
            def __init__(self, text=None, inline_data=None):
                self.text, self.inline_data = text, inline_data

            @classmethod
            def from_bytes(cls, data, mime_type):
                return cls(inline_data=_Blob(data=data, mime_type=mime_type))

        class _Content:
            def __init__(self, role=None, parts=None):
                self.role, self.parts = role, list(parts or [])

        class _GenerateContentConfig:
            def __init__(self, **kwargs):
                self.__dict__.update(kwargs)

        module.Blob, module.Part, module.Content = _Blob, _Part, _Content
        module.GenerateContentConfig = _GenerateContentConfig
        return module


@pytest.fixture(autouse=True)
def _offline(monkeypatch):
    """No catalog fetch, a clean usage tally: the pricing fallback table answers."""
    from suijin.modules.providers.lib import model_meta as mm

    monkeypatch.setattr(mm, "_catalog", lambda: None)
    providers.reset_usage()


#: A real PNG's leading bytes, base64 — decodable, honest, tiny.
_PNG_BYTES = b"\x89PNG\r\n\x1a\n" + bytes(range(16))
_B64 = base64.b64encode(_PNG_BYTES).decode()

#: A user message the way chat_operator builds it with an image attached.
IMG_MSG = {
    "role": "user",
    "content": [
        {"type": "text", "text": "read these"},
        {"type": "image", "mediaType": "image/png", "data": _B64, "name": "shot.png"},
    ],
}


def _capture_stream(monkeypatch, sink):
    """A fake _stream_chat that records the payload verbatim and answers 200."""

    def fake_stream(url, headers, payload, on_delta=None):
        sink.append(payload)
        return 200, "ok", "", {"prompt_tokens": 3, "completion_tokens": 2}, ""

    monkeypatch.setattr(providers, "_stream_chat", fake_stream)


def _assert_image_url_content(sent_messages):
    """The OpenAI-compatible wire shape: text part, then the data URL part."""
    assert sent_messages[0] == {"role": "system", "content": "SYS"}
    content = sent_messages[1]["content"]
    assert content[0] == {"type": "text", "text": "read these"}
    assert content[1] == {"type": "image_url", "image_url": {"url": f"data:image/png;base64,{_B64}"}}


# ── the OpenAI-compatible JSON branches ─────────────────────────────────────────────────────


class TestDeepSeekTransport:
    def test_an_image_block_rides_as_an_image_url_part(self, monkeypatch):
        sink: list = []
        _capture_stream(monkeypatch, sink)
        monkeypatch.setenv("DEEPSEEK_API_KEY", "k")
        providers.generate(
            [{"role": "system", "content": "SYS"}, IMG_MSG], {"provider": "deepseek"}, retries=1
        )
        _assert_image_url_content(sink[0]["messages"])

    def test_text_only_messages_are_passed_through_untouched(self, monkeypatch):
        sink: list = []
        _capture_stream(monkeypatch, sink)
        monkeypatch.setenv("DEEPSEEK_API_KEY", "k")
        messages = [{"role": "system", "content": "SYS"}, {"role": "user", "content": "hi"}]
        providers.generate(messages, {"provider": "deepseek"}, retries=1)
        # IDENTITY, not equality: the exact list object lands in the payload —
        # byte-identical bytes to the verbatim pass-through this branch always did.
        assert sink[0]["messages"] is messages
        assert json.dumps(sink[0], sort_keys=True) == json.dumps(
            {
                "model": "deepseek-v4-flash",
                "messages": messages,
                "max_tokens": 8000,
                "temperature": 0.4,
            },
            sort_keys=True,
        )


class TestZaiTransport:
    def test_an_image_block_rides_as_an_image_url_part(self, monkeypatch):
        sink: list = []
        _capture_stream(monkeypatch, sink)
        monkeypatch.setenv("ZAI_API_KEY", "k")
        providers.generate(
            [{"role": "system", "content": "SYS"}, IMG_MSG],
            {"provider": "zai", "zai_model": "glm-5.3"},
            retries=1,
        )
        _assert_image_url_content(sink[0]["messages"])

    def test_text_only_messages_are_passed_through_untouched(self, monkeypatch):
        sink: list = []
        _capture_stream(monkeypatch, sink)
        monkeypatch.setenv("ZAI_API_KEY", "k")
        messages = [{"role": "user", "content": "hi"}]
        providers.generate(messages, {"provider": "zai", "zai_model": "glm-5.3"}, retries=1)
        assert sink[0]["messages"] is messages


class TestAmdTransport:
    def test_an_image_block_rides_as_an_image_url_part(self, monkeypatch):
        sink: list = []

        class _Resp:
            status_code = 200
            text = "{}"

            def json(self):
                return {
                    "choices": [{"message": {"content": "ok"}}],
                    "usage": {"prompt_tokens": 3, "completion_tokens": 2},
                }

        def fake_post(url, **kwargs):
            sink.append(kwargs["json"])
            return _Resp()

        monkeypatch.setenv("AMD_API_KEY", "k")
        monkeypatch.setattr(providers._HTTP, "post", fake_post)
        providers.generate(
            [{"role": "system", "content": "SYS"}, IMG_MSG], {"provider": "amd"}, retries=1
        )
        _assert_image_url_content(sink[0]["messages"])

    def test_text_only_messages_are_passed_through_untouched(self, monkeypatch):
        sink: list = []

        class _Resp:
            status_code = 200
            text = "{}"

            def json(self):
                return {
                    "choices": [{"message": {"content": "ok"}}],
                    "usage": {"prompt_tokens": 3, "completion_tokens": 2},
                }

        def fake_post(url, **kwargs):
            sink.append(kwargs["json"])
            return _Resp()

        monkeypatch.setenv("AMD_API_KEY", "k")
        monkeypatch.setattr(providers._HTTP, "post", fake_post)
        messages = [{"role": "user", "content": "hi"}]
        providers.generate(messages, {"provider": "amd"}, retries=1)
        assert sink[0]["messages"] is messages


class TestRegistryTransport:
    """The generic OpenAI-compatible engine (a keyless local spec stands in)."""

    def test_an_image_block_rides_as_an_image_url_part(self, monkeypatch):
        sink: list = []
        _capture_stream(monkeypatch, sink)
        providers.generate(
            [{"role": "system", "content": "SYS"}, IMG_MSG],
            {"provider": "ollama", "ollama_model": "llava"},
            retries=1,
        )
        _assert_image_url_content(sink[0]["messages"])

    def test_text_only_messages_are_passed_through_untouched(self, monkeypatch):
        sink: list = []
        _capture_stream(monkeypatch, sink)
        messages = [{"role": "user", "content": "hi"}]
        providers.generate(messages, {"provider": "ollama", "ollama_model": "qwen2.5"}, retries=1)
        assert sink[0]["messages"] is messages


# ── the Anthropic branch ────────────────────────────────────────────────────────────────────


class _FakeAnthropicMessages:
    def __init__(self, sink):
        self._sink = sink

    def create(self, **kwargs):
        self._sink.append(kwargs)
        return type(
            "R",
            (),
            {
                "content": [type("B", (), {"type": "text", "text": "ok"})()],
                "usage": type("U", (), {"input_tokens": 3, "output_tokens": 2, "cache_creation_input_tokens": 0, "cache_read_input_tokens": 0})(),
            },
        )()


class TestAnthropicTransport:
    def test_an_image_block_rides_as_a_base64_source_block(self, monkeypatch):
        sink: list = []
        monkeypatch.setenv("ANTHROPIC_API_KEY", "k")
        monkeypatch.setattr(providers, "_init_anthropic", lambda config: type("C", (), {"messages": _FakeAnthropicMessages(sink)})())
        providers.generate(
            [{"role": "system", "content": "SYS"}, IMG_MSG], {"provider": "anthropic"}, retries=1
        )
        sent = sink[0]["messages"]
        assert sent[0]["role"] == "user"  # the system prompt rides the system param, not the list
        content = sent[0]["content"]
        assert content[0] == {"type": "text", "text": "read these"}
        assert content[1] == {
            "type": "image",
            "source": {"type": "base64", "media_type": "image/png", "data": _B64},
        }
        # the system prompt still merges into its own cached string param
        assert sink[0]["system"] == [{"type": "text", "text": "SYS", "cache_control": {"type": "ephemeral"}}]

    def test_text_only_messages_are_passed_through_untouched(self, monkeypatch):
        sink: list = []
        monkeypatch.setenv("ANTHROPIC_API_KEY", "k")
        monkeypatch.setattr(providers, "_init_anthropic", lambda config: type("C", (), {"messages": _FakeAnthropicMessages(sink)})())
        messages = [
            {"role": "system", "content": "SYS"},
            {"role": "user", "content": "hi"},
            {"role": "assistant", "content": "hello"},
        ]
        providers.generate(messages, {"provider": "anthropic"}, retries=1)
        sent = sink[0]["messages"]
        assert sent[0] == {"role": "user", "content": "hi"}
        assert sent[1] == {"role": "assistant", "content": "hello"}
        assert sink[0]["system"][0]["text"] == "SYS"


# ── the Gemini branch ───────────────────────────────────────────────────────────────────────


class TestGeminiTransport:
    @pytest.fixture()
    def gemini_types(self, monkeypatch):
        """The branch builds its Parts through providers.types — real SDK where it
        exists, the faithful fake where it doesn't (clean checkouts run green)."""
        types = _gemini_types()
        monkeypatch.setattr(providers, "types", types)
        return types

    def _generate(self, monkeypatch, sink, messages, config=None):
        class _Models:
            def generate_content(self, *, model, contents, config):
                sink.append({"model": model, "contents": contents, "config": config})
                return type(
                    "R",
                    (),
                    {
                        "text": "ok",
                        "usage_metadata": type("U", (), {"prompt_token_count": 10, "candidates_token_count": 5})(),
                    },
                )()

        monkeypatch.setenv("GEMINI_API_KEY", "k")
        monkeypatch.setattr(
            providers, "_init_gemini", lambda config: type("C", (), {"models": _Models()})()
        )
        providers.generate(messages, config or {"provider": "gemini"}, retries=1)

    def test_an_image_block_rides_as_an_inline_data_part(self, monkeypatch, gemini_types):
        sink: list = []
        self._generate(monkeypatch, sink, [{"role": "system", "content": "SYS"}, IMG_MSG])
        contents = sink[0]["contents"]
        assert contents[0].role == "user"
        parts = contents[0].parts
        # the system prefix still merges into the message's own text
        assert parts[0].text == "[System]\nSYS\n\nread these"
        # the picture rides as inline_data, decoded bytes with its media type
        assert parts[1].inline_data.mime_type == "image/png"
        assert parts[1].inline_data.data == base64.b64decode(_B64)
        assert parts[1].text is None

    def test_text_only_messages_produce_the_same_single_text_part(self, monkeypatch, gemini_types):
        sink: list = []
        self._generate(
            monkeypatch,
            sink,
            [{"role": "system", "content": "SYS"}, {"role": "user", "content": "hi"}],
        )
        contents = sink[0]["contents"]
        assert len(contents) == 1
        assert contents[0].role == "user"
        assert len(contents[0].parts) == 1
        assert contents[0].parts[0].text == "[System]\nSYS\n\nhi"

    def test_a_system_message_after_the_user_keeps_the_image_parts(self, monkeypatch, gemini_types):
        """The trailing system merge used to rebuild the last turn from parts[0].text
        alone — with block content that would silently DROP the picture."""
        sink: list = []
        self._generate(monkeypatch, sink, [IMG_MSG, {"role": "system", "content": "LATE SYS"}])
        parts = sink[0]["contents"][-1].parts
        texts = [p.text for p in parts if p.text is not None]
        assert "[System]\nLATE SYS\n\nread these" in texts
        assert any(p.inline_data is not None and p.inline_data.data == base64.b64decode(_B64) for p in parts)
