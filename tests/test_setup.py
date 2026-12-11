"""Installer provider-login helpers persist through Tau's own settings."""

from __future__ import annotations

import tomllib

import gaia.agent as agent
import gaia.config as config
import gaia.setup as setup
import pytest
from tau_coding.credentials import FileCredentialStore, credentials_path
from tau_coding.provider_catalog import builtin_provider_entry
from tau_coding.provider_config import ProviderConfigError, load_provider_settings


def test_save_api_key_and_default_model(tmp_path) -> None:
    previous = config.STATE_DIR
    config.with_state_dir(tmp_path)
    try:
        paths = setup.tau_paths()
        entry = builtin_provider_entry("greenpt")
        assert entry is not None and entry.credential_name == "greenpt"

        setup.save_api_key("greenpt", "  test-key  ", paths=paths)

        store = FileCredentialStore(credentials_path(paths))
        assert store.get("greenpt") == "test-key"
        settings = load_provider_settings(paths)
        assert "greenpt" in {provider.name for provider in settings.providers}
        assert "greenpt" in setup.saved_provider_names(paths)

        model = entry.default_model
        setup.save_default_model("greenpt", model, paths=paths)

        raw = tomllib.loads((tmp_path / "config.toml").read_text(encoding="utf-8"))
        assert raw["model"] == {"provider": "greenpt", "id": model}
        reloaded = load_provider_settings(paths)
        assert reloaded.default_provider == "greenpt"
        assert reloaded.get_provider("greenpt").default_model == model
        assert setup.current_default_model() == ("greenpt", model)
    finally:
        config.with_state_dir(previous)


def test_save_api_key_rejects_non_api_key_provider(tmp_path) -> None:
    previous = config.STATE_DIR
    config.with_state_dir(tmp_path)
    try:
        with pytest.raises(ValueError, match="does not support an API-key login"):
            setup.save_api_key("openai-codex", "token", paths=setup.tau_paths())
    finally:
        config.with_state_dir(previous)


def test_save_default_model_rejects_unknown_provider(tmp_path) -> None:
    previous = config.STATE_DIR
    config.with_state_dir(tmp_path)
    try:
        setup.save_api_key("greenpt", "test-key", paths=setup.tau_paths())
        with pytest.raises(ProviderConfigError):
            setup.save_default_model("greenpt", "not-a-real-model", paths=setup.tau_paths())
    finally:
        config.with_state_dir(previous)
def test_custom_openai_and_local_model(tmp_path) -> None:
    previous = config.STATE_DIR
    config.with_state_dir(tmp_path)
    try:
        paths = setup.tau_paths()
        provider = setup.save_custom_openai(
            "http://127.0.0.1:8000", "my-model", api_key="custom-key", paths=paths
        )
        assert provider.base_url == "http://127.0.0.1:8000/v1"
        assert provider.require_api_key
        assert FileCredentialStore(credentials_path(paths)).get("custom") == "custom-key"

        reloaded = load_provider_settings(paths).get_provider("custom")
        assert reloaded.models == ("my-model",)
        assert reloaded.default_model == "my-model"
        assert "custom" in agent._all_provider_names(config.Config(), load_provider_settings(paths), paths)

        setup.save_custom_openai("http://127.0.0.1:8000", "my-model", paths=paths)
        provider = load_provider_settings(paths).get_provider("custom")
        assert not provider.require_api_key
        assert not FileCredentialStore(credentials_path(paths)).get("custom")

        setup.save_local_model("local.gguf")
        assert setup.current_default_model() == ("llama.cpp", "local.gguf")
    finally:
        config.with_state_dir(previous)


def test_provider_choices_are_featured_or_local_or_custom(monkeypatch) -> None:
    providers = setup._ordered_providers()
    assert providers
    assert all(provider.featured for provider in providers)
    assert "openai" not in {provider.name for provider in providers}

    monkeypatch.setattr(setup, "_ask", lambda _prompt: "l")
    assert setup._select_provider(providers, set()) == "local"
    monkeypatch.setattr(setup, "_ask", lambda _prompt: "c")
    assert setup._select_provider(providers, set()) == "custom"
