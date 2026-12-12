"""Chat and Mac handoff for assignment-facing files.

Word the student submits is always reachable in chat. Large research zips
stay path-only unless the product already attaches them elsewhere.
"""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path
from typing import Any


def chat_word_file(path: Path) -> dict[str, object]:
    from essay_writer.word.essay_draft import chat_docx

    return chat_docx(path)


def chat_word_metadata(chat: Mapping[str, Any]) -> dict[str, Any]:
    """Lightweight Word delivery metadata without repeating docx_base64."""
    return {name: value for name, value in chat.items() if name != "docx_base64"}


def attach_word_chat(
    body: dict[str, object], path: Path, *, key: str = "word"
) -> dict[str, object]:
    """Record a student Word file for chat delivery on this tool result.

    The base64 payload lives once on ``body["delivery"][key]`` while
    ``body["chat_docx"]`` retains lightweight metadata so one tool reply
    never serializes identical .docx bytes twice.
    """
    chat = chat_word_file(path)
    body["chat_docx"] = chat_word_metadata(chat)
    delivery = body.get("delivery")
    if not isinstance(delivery, dict):
        delivery = {}
    delivery[key] = chat
    body["delivery"] = delivery
    return chat


def papers_zip_pointer(
    name: str, path: str, *, entries: list[str] | None = None
) -> dict[str, object]:
    """Path-only handoff for papers.zip. No zip_base64 in chat."""
    row: dict[str, object] = {
        "name": name,
        "path": path,
        "deliver": "path",
    }
    if entries is not None:
        row["entries"] = entries
    return row
