"""Masking and redaction, so keys never reach logs, errors or CLI output."""

from __future__ import annotations


def mask(value: str | None) -> str:
    if not value:
        return "(not set)"
    v = str(value)
    if len(v) <= 8:
        return "*" * len(v)
    return f"{v[:3]}…{v[-4:]}"


def redact(text: str, secrets: list[str]) -> str:
    for s in sorted({s for s in secrets if s and len(s) >= 4}, key=len, reverse=True):
        text = text.replace(s, mask(s))
    return text
