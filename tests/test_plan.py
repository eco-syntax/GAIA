"""Ported from the original TypeScript self-check: write_plan filename sanitization."""

from __future__ import annotations

import pytest
from gaia.plan import write_plan_tool


@pytest.mark.parametrize(
    ("input_name", "expected"),
    [
        ("add-login.md", "add-login.md"),
        ("no-extension", "no-extension.md"),
        ("../escape.md", "escape.md"),
        ("sub/dir/nested.md", "nested.md"),
        ("UPPER.MD", "UPPER.md"),
    ],
)
async def test_write_plan_sanitizes_filename(tmp_path, monkeypatch, input_name, expected) -> None:
    monkeypatch.setenv("GAIA_STATE", str(tmp_path))
    tool = write_plan_tool()
    content = f"# plan: {input_name}"
    result = await tool.execute("id", {"filename": input_name, "content": content})
    assert expected in result.content[0].text
    assert (tmp_path / "plans" / expected).read_text("utf-8") == content
