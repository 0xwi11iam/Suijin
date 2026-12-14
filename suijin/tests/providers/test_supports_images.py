"""The vision lookup: does this provider/model read pictures?

models.dev's input_modalities is the model's word; the config's ``vision``
override is the operator's. An unknown model is given the attempt — the
endpoint says so itself when it can't.
"""

from __future__ import annotations

import pytest


@pytest.fixture()
def catalog(monkeypatch):
    """A fake models.dev catalog the lookup reads."""
    from suijin.modules.providers.lib import model_meta as mm

    fake = {
        "providers": {
            "zai": {
                "models": {
                    "glm-5.3": {"input_modalities": ["text", "image"]},
                    "glm-4.5-air": {"input_modalities": ["text"]},
                }
            },
            "deepseek": {"models": {"deepseek-v4-flash": {"input_modalities": ["text"]}}},
        }
    }
    monkeypatch.setattr(mm, "_catalog", lambda: fake)
    return fake


def test_a_text_only_model_is_reported_no(catalog):
    from suijin.modules.providers.lib.model_meta import supports_images

    assert supports_images("zai", "glm-4.5-air") is False
    assert supports_images("deepseek", "deepseek-v4-flash") is False


def test_an_image_model_is_reported_yes(catalog):
    from suijin.modules.providers.lib.model_meta import supports_images

    assert supports_images("zai", "glm-5.3") is True


def test_an_unknown_model_defaults_to_yes(catalog):
    from suijin.modules.providers.lib.model_meta import supports_images

    assert supports_images("zai", "brand-new-model") is True
    assert supports_images("anything", "") is True


def test_the_config_vision_override_wins_over_the_catalog(catalog):
    from suijin.modules.providers.lib.model_meta import supports_images

    assert supports_images("zai", "glm-5.3", {"vision": False}) is False
    assert supports_images("deepseek", "deepseek-v4-flash", {"vision": True}) is True


def test_never_raises_on_a_broken_catalog(monkeypatch):
    from suijin.modules.providers.lib import model_meta as mm
    from suijin.modules.providers.lib.model_meta import supports_images

    monkeypatch.setattr(mm, "_catalog", lambda: {"providers": None})
    assert supports_images("x", "y") is True
