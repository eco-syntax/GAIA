"""Provider login and default-model setup used by ``install.sh``.

GAIA delegates provider credentials and model preferences to Tau, always using
GAIA's own state under ``~/.gaia/agent``. ``install.sh`` owns this setup flow;
standalone Tau writes to its separate ``~/.tau`` state instead.
"""

from __future__ import annotations

import getpass
import sys
import tomllib
from typing import Literal
from urllib.parse import urlsplit

from tau_coding.credentials import FileCredentialStore, credentials_path
from tau_coding.paths import TauPaths
from tau_coding.provider_catalog import (
    BUILTIN_PROVIDER_CATALOG,
    ProviderCatalogEntry,
    builtin_provider_entry,
    featured_provider_entries,
)
from tau_coding.provider_config import (
    OpenAICompatibleProviderConfig,
    ProviderConfig,
    ProviderSettings,
    load_provider_settings,
    provider_config_from_catalog_entry,
    save_default_provider_model,
    upsert_saved_provider,
    validate_provider_model,
)

from . import config as gaia_config


def tau_paths() -> TauPaths:
    """Return the Tau user-data paths GAIA owns under ``~/.gaia/agent``."""
    home = gaia_config.STATE_DIR / "agent"
    return TauPaths(home=home, agents_home=home / "agents")


def api_key_providers() -> tuple[ProviderCatalogEntry, ...]:
    """Return built-in providers that support a saved API-key login."""
    return tuple(
        entry
        for entry in BUILTIN_PROVIDER_CATALOG
        if entry.credential_name is not None and "api_key" in entry.auth_methods
    )


def provider_entry(name: str) -> ProviderCatalogEntry:
    """Return the catalog entry for an API-key provider."""
    entry = builtin_provider_entry(name)
    if entry is None:
        raise ValueError(f"Unknown provider: {name}")
    if entry.credential_name is None or "api_key" not in entry.auth_methods:
        raise ValueError(f"{entry.display_name} does not support an API-key login")
    return entry


def saved_provider_names(paths: TauPaths | None = None) -> set[str]:
    """Return the names of providers with a saved API key."""
    resolved = paths or tau_paths()
    store = FileCredentialStore(credentials_path(resolved))
    return {
        entry.name
        for entry in api_key_providers()
        if entry.credential_name is not None and store.get(entry.credential_name)
    }


def save_api_key(provider_name: str, api_key: str, *, paths: TauPaths | None = None) -> ProviderConfig:
    """Store one provider API key and make its provider available to Tau."""
    entry = provider_entry(provider_name)
    key = api_key.strip()
    if not key:
        raise ValueError("API key must not be empty")
    assert entry.credential_name is not None
    resolved = paths or tau_paths()
    FileCredentialStore(credentials_path(resolved)).set(entry.credential_name, key)
    provider = provider_config_from_catalog_entry(entry.name)
    upsert_saved_provider(provider, set_default=False, paths=resolved)
    return provider


CUSTOM_PROVIDER = "custom"
LOCAL_SETUP_EXIT = 10


def save_custom_openai(
    base_url: str,
    model: str,
    *,
    api_key: str | None = None,
    paths: TauPaths | None = None,
) -> ProviderConfig:
    """Persist one custom OpenAI-compatible server and its optional API key."""
    url = base_url.strip().rstrip("/")
    parts = urlsplit(url)
    if parts.scheme not in {"http", "https"} or not parts.netloc:
        raise ValueError("Enter an http:// or https:// base URL.")
    if not url.endswith("/v1"):
        url += "/v1"
    model = model.strip()
    if not model:
        raise ValueError("A model id is required.")
    key = (api_key or "").strip()
    provider = OpenAICompatibleProviderConfig(
        name=CUSTOM_PROVIDER,
        base_url=url,
        api_key_env="CUSTOM_OPENAI_API_KEY",
        credential_name=CUSTOM_PROVIDER,
        models=(model,),
        default_model=model,
        model_discovery=True,
        require_api_key=bool(key),
    )
    resolved = paths or tau_paths()
    store = FileCredentialStore(credentials_path(resolved))
    if key:
        store.set(CUSTOM_PROVIDER, key)
    else:
        store.delete(CUSTOM_PROVIDER)
    upsert_saved_provider(provider, set_default=False, paths=resolved)
    return provider


def save_local_model(model: str) -> None:
    """Use a checkpoint downloaded by install.sh's bundled llama.cpp router."""
    model = model.strip()
    if not model:
        raise ValueError("A local model id is required.")
    gaia_config.update_config_file(lambda raw: raw.__setitem__("model", {"provider": "llama.cpp", "id": model}))


def save_default_model(
    provider_name: str,
    model: str,
    *,
    paths: TauPaths | None = None,
    write_gaia_config: bool = True,
) -> ProviderSettings:
    """Persist a provider/model as both Tau's and GAIA's durable default."""
    resolved = paths or tau_paths()
    settings = load_provider_settings(resolved)
    provider = settings.get_provider(provider_name)
    validate_provider_model(provider, model)
    updated = save_default_provider_model(provider_name=provider_name, model=model, paths=resolved)
    if write_gaia_config:
        gaia_config.update_config_file(lambda raw: raw.__setitem__("model", {"provider": provider_name, "id": model}))
    return updated


def current_default_model() -> tuple[str, str] | None:
    """Read GAIA's configured default model without validating the whole config."""
    path = gaia_config.STATE_DIR / "config.toml"
    try:
        raw = tomllib.loads(path.read_text(encoding="utf-8"))
    except (FileNotFoundError, OSError, tomllib.TOMLDecodeError):
        return None
    model = raw.get("model")
    if not isinstance(model, dict):
        return None
    provider = model.get("provider")
    model_id = model.get("id")
    if isinstance(provider, str) and provider and isinstance(model_id, str) and model_id:
        return provider, model_id
    return None


def _ordered_providers() -> tuple[ProviderCatalogEntry, ...]:
    """Return only cloud providers marked featured in Tau's catalog."""
    return featured_provider_entries(api_key_providers())


def _ask(prompt: str) -> str | None:
    try:
        return input(prompt)
    except EOFError:
        return None


def _ask_secret(prompt: str) -> str | None:
    try:
        return getpass.getpass(prompt)
    except (EOFError, KeyboardInterrupt):
        return None


def _yes_no(prompt: str, *, default: bool) -> bool:
    answer = _ask(f"{prompt} [{'Y/n' if default else 'y/N'}] ")
    if answer is None or not answer.strip():
        return default
    return answer.strip().casefold() in {"y", "yes"}


def _select_provider(
    providers: tuple[ProviderCatalogEntry, ...],
    saved: set[str],
) -> ProviderCatalogEntry | Literal["custom", "local"] | None:
    print("\nProviders (API keys are stored in ~/.gaia/agent/credentials.json):")
    for index, provider_entry in enumerate(providers, start=1):
        marker = " (saved)" if provider_entry.name in saved else ""
        print(f"  {index:2}. {provider_entry.display_name} [{provider_entry.name}]{marker}")
    print("   c. Custom OpenAI-compatible server")
    print("   l. Download a local model with bundled llama.cpp")
    print("   0. Finish provider setup")

    by_number = {str(index): provider_entry for index, provider_entry in enumerate(providers, start=1)}
    by_name = {provider_entry.name.casefold(): provider_entry for provider_entry in providers}
    while True:
        answer = _ask("\nProvider number or id (blank to finish): ")
        if answer is None:
            return None
        value = answer.strip()
        if not value or value == "0":
            return None
        choice = value.casefold()
        if choice in {"c", "custom"}:
            return "custom"
        if choice in {"l", "local", "llama.cpp"}:
            return "local"
        selected = by_number.get(value) or by_name.get(choice)
        if selected is not None:
            return selected
        print(f'No provider matches "{value}".')


def _select_model(entry: ProviderCatalogEntry, provider: ProviderConfig) -> str | None:
    default = provider.default_model or (provider.models[0] if provider.models else "")
    while True:
        answer = _ask(f"Model for {entry.display_name} [{default}]: ")
        if answer is None:
            return None
        model = answer.strip() or default
        if not model:
            print("A model id is required.")
            continue
        if model in provider.models:
            return model
        print(f"{model!r} is not in Tau's catalog for {entry.name}.")
        shown = ", ".join(provider.models[:12])
        more = f", … ({len(provider.models)} total)" if len(provider.models) > 12 else ""
        print(f"Available models: {shown}{more}")


def _configure_custom(paths: TauPaths) -> tuple[str, str] | None:
    """Ask for and save a custom server, returning its provider/model choice."""
    base_url = _ask("OpenAI-compatible base URL (for example http://127.0.0.1:8000/v1): ")
    if base_url is None:
        return None
    model = _ask("Default model id: ")
    if model is None:
        return None
    key = _ask_secret("API key (blank for a keyless server): ")
    if key is None:
        return None
    try:
        provider = save_custom_openai(base_url, model, api_key=key or None, paths=paths)
    except ValueError as exc:
        print(f"Could not save the custom server: {exc}")
        return None
    print(f"Saved custom OpenAI-compatible server as {CUSTOM_PROVIDER}/{provider.default_model}.")
    return CUSTOM_PROVIDER, provider.default_model


def run(*, paths: TauPaths | None = None) -> int:
    """Run the interactive provider login flow."""
    if not sys.stdin.isatty():
        print("No interactive terminal — skipping provider login.")
        return 0

    resolved = paths or tau_paths()
    providers = _ordered_providers()
    saved = saved_provider_names(resolved)
    current = current_default_model()

    print("\nProvider login (optional)")
    if saved:
        print("Saved providers: " + ", ".join(sorted(saved)))
    if current is not None:
        print(f"GAIA default model: {current[0]}/{current[1]}")
    else:
        print("GAIA default model: not set")

    print("Use this installer for provider setup; standalone Tau /login writes to a separate ~/.tau state.")
    if not _yes_no("Set up a provider or model now?", default=not saved):
        return 0

    while True:
        choice = _select_provider(providers, saved)
        if choice is None:
            break
        if choice == "local":
            return LOCAL_SETUP_EXIT
        if choice == "custom":
            selected = _configure_custom(resolved)
            if selected is None:
                continue
            entry_name, model = selected
        else:
            entry = choice
            assert entry.credential_name is not None
            existing = entry.name in saved
            prompt = f"API key for {entry.display_name}"
            prompt += " (blank keeps the saved key): " if existing else ": "
            key = _ask_secret(prompt)
            if key is None:
                break
            if key.strip():
                try:
                    save_api_key(entry.name, key, paths=resolved)
                except Exception as exc:  # noqa: BLE001 - report and keep installing
                    print(f"Could not save {entry.display_name}: {exc}")
                    continue
                saved.add(entry.name)
                print(f"Saved credentials for {entry.display_name}.")
            elif not existing:
                print("No key entered — skipping this provider.")
                continue

            try:
                provider = load_provider_settings(resolved).get_provider(entry.name)
            except Exception as exc:  # noqa: BLE001 - credentials may be incomplete
                print(f"Could not load {entry.display_name}: {exc}")
                continue
            cloud_model = _select_model(entry, provider)
            if cloud_model is None:
                break
            entry_name, model = entry.name, cloud_model

        if _yes_no(f"Use {entry_name}/{model} as GAIA's default model?", default=current is None):
            try:
                save_default_model(entry_name, model, paths=resolved)
            except Exception as exc:  # noqa: BLE001 - report and keep installing
                print(f"Could not save the default model: {exc}")
            else:
                current = (entry_name, model)
                print(f"GAIA default model: {entry_name}/{model}")

        if not _yes_no("Log in to another provider?", default=False):
            break

    return 0


def main() -> int:
    """Console entry point for ``python -m gaia.setup``."""
    try:
        return run()
    except KeyboardInterrupt:
        print("\nProvider setup cancelled.")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
