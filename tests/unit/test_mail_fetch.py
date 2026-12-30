"""The first read of an IMAP mailbox is limited to recent mail; later reads continue from the last message."""

from __future__ import annotations

import re

import pytest
from cp_connectors import mail


@pytest.mark.evidence("mock")
def test_a_new_imap_connection_never_reads_the_whole_history(monkeypatch):
    asked: list[str] = []

    class Box:
        def __init__(self, *a, **kw): ...
        def login(self, *a): ...
        def logout(self): ...
        def select(self, *a, **kw):
            return "OK", [b"2"]
        def response(self, _):
            return "UIDVALIDITY", [b"7"]
        def uid(self, cmd, *args):
            if cmd == "SEARCH":
                asked.append(args[1])
                return "OK", [b"41 42"]
            return "OK", [(b"", b"From: a@example.com\r\nSubject: Hello\r\n\r\nText\r\n")]

    monkeypatch.setattr(mail, "_PinnedImap", Box)

    async def secret() -> str:
        return "synthetic"

    p = mail.SmtpImapProvider(mail.SmtpImapConfig(smtp_host="smtp.example.com", imap_host="imap.example.com", username="a"), secret)
    items, cursor = p._fetch_sync("synthetic", {})
    assert len(items) == 2 and cursor == {"uid": 42, "uidvalidity": "7"}
    assert p._fetch_sync("synthetic", cursor)[0] == []
    assert re.fullmatch(r"SINCE \d{1,2}-[A-Z][a-z]{2}-\d{4}", asked[0]) and asked[1] == "UID 43:*"
