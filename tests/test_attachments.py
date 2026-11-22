"""Ported from the original TypeScript self-check."""

from __future__ import annotations

import gaia.attachments as attachments
import pytest
from gaia.attachments import attachment_tool, save_attachment
from gaia.platform import ChatAttachment, ChatRef


class _StubPlatform:
    supports_attachments = True

    async def get_attachment(self, att: ChatAttachment) -> bytes:
        if att.id == "cfg":
            return b"greeting=hello\nmode=enabled\n"
        return b"a%PDF-1.4 fake binary \x00\x01\x02"


@pytest.fixture(autouse=True)
def _isolate(tmp_path, monkeypatch):
    monkeypatch.setattr(attachments, "state_dir", tmp_path)


async def test_attachment_round_trip_and_traversal() -> None:
    ref = ChatRef(platform="telegram", chatId="123")
    platform = _StubPlatform()

    path, _, _ = await save_attachment(ref, ChatAttachment(id="cfg", name="service.conf", mime="text/plain"), platform)
    assert path.exists()

    tainted = {"v": False}
    tool = attachment_tool(ref, lambda: tainted.__setitem__("v", True))

    opened = await tool.execute("t", {"name": "service.conf"})
    assert "greeting=hello" in opened.content[0].text
    assert "mode=enabled" in opened.content[0].text
    assert tainted["v"]

    listed = await tool.execute("t", {"name": "list"})
    assert "service.conf" in listed.content[0].text

    pdf_path, _, _ = await save_attachment(
        ref, ChatAttachment(id="pdf", name="report.pdf", mime="application/pdf"), platform
    )
    assert pdf_path.exists()
    pdf_read = await tool.execute("t", {"name": "report.pdf"})
    assert "binary attachment" in pdf_read.content[0].text

    escape = await tool.execute("t", {"name": "../../../../../../../../etc/passwd"})
    assert "Refusing" in escape.content[0].text or "No such attachment" in escape.content[0].text
    assert "root:" not in escape.content[0].text

    missing = await tool.execute("t", {"name": "nope.txt"})
    assert "No such attachment" in missing.content[0].text
