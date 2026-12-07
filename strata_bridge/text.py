# Strata Bridge, by Hex (github.com/hexsai), for Strata.
# Apache License 2.0: keep LICENSE and NOTICE with any copy that uses this code. See LEGAL.md.
"""Turning an AI's long answer into Discord messages that read well."""
from __future__ import annotations

import re

LIMIT = 2000


def _cut(text: str, size: int) -> int:
    """Where to end the first piece: a paragraph, then a line, then a space, then anywhere."""
    if len(text) <= size:
        return len(text)
    window = text[:size]
    for sep in ("\n\n", "\n", ". ", " "):
        at = window.rfind(sep)
        if at >= size // 3:
            return at + len(sep)
    return size


def split_message(text: str, limit: int = LIMIT, footer: str = "") -> list[str]:
    """Split into pieces Discord accepts. Code blocks cut in half are closed and reopened,
    so the formatting survives. The footer goes on the last piece."""
    text = (text or "").strip()
    if not text:
        return []
    room = limit - 8                       # space to close and reopen a code block
    pieces: list[str] = []
    fence = ""                             # the ``` line of a code block still open, if any
    while text:
        body = (fence + "\n" if fence else "") + text
        n = _cut(body, room)
        piece, rest = body[:n].rstrip(), body[n:].lstrip("\n")
        if not rest.strip():
            pieces.append(piece)
            break
        opened = None
        for line in piece.splitlines():
            if line.lstrip().startswith("```"):
                opened = None if opened else line.strip()
        if opened:
            piece += "\n```"
        pieces.append(piece)
        fence = opened or ""
        text = rest
    if footer:
        if len(pieces[-1]) + len(footer) + 1 <= limit:
            pieces[-1] += "\n" + footer
        else:
            pieces.append(footer)
    return pieces


MENTION = re.compile(r"<@!?(\d+)>")


def readable(content: str, names: dict[str, str]) -> str:
    """<@123> → @Name, so an AI reading chat sees who was mentioned."""
    return MENTION.sub(lambda m: "@" + names.get(m.group(1), m.group(1)), content)
