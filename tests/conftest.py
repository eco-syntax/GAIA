"""Shared test setup: isolate GAIA state before any project module is imported."""

from __future__ import annotations

import os
import tempfile
from pathlib import Path

_STATE = Path(tempfile.mkdtemp(prefix="gaia-tests-"))
os.environ["GAIA_STATE"] = str(_STATE)
# A fake credential present before security.py is imported, so redactSecrets
# captures it (env values matching TOKEN/KEY/SECRET/PASSWORD, length >= 12).
os.environ["GAIA_TEST_BOT_TOKEN"] = "123456:AAHk_super_secret_bot_token_9876"

import pytest  # noqa: E402


@pytest.fixture()
def state_dir() -> Path:
    return _STATE
