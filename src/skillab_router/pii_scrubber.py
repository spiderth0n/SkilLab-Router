#!/usr/bin/env python3
"""PII Scrubber: replace personal data with placeholders before text reaches a log or an external provider.

It finds emails, phone numbers, payment cards (check digit), IBANs (check digits), US social security numbers, Indian
Aadhaar and PAN numbers, public IP addresses, street addresses, "my name is ..." and any names you list. It can't
recognise other names: no pattern can. Keys and passwords belong to the audit-log skill, so its redaction is called for
those instead of being copied here. The report names kinds and placeholders, never the values.
Standard library only, offline, deterministic.

    python pii_scrubber.py "Mail ana@example.com" --name "Ana Ruiz"
    python pii_scrubber.py --file transcript.txt --json          # or - for stdin
"""
from __future__ import annotations

import argparse
import importlib
import importlib.util
import ipaddress
import json
import re
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any

PLACEHOLDER = re.compile(r"\[(?:EMAIL|PHONE|CARD|IBAN|SSN|AADHAAR|PAN|IP|ADDRESS|NAME)_\d+\]")
LABEL = {"EMAIL": "email", "PHONE": "phone number", "CARD": "payment card", "IBAN": "bank account number", "SSN": "social security number",
         "AADHAAR": "Aadhaar number", "PAN": "PAN number", "IP": "IP address", "ADDRESS": "street address", "NAME": "name", "SECRET": "key or password"}
NEXT = ["Use the clean text", "Add names to scrub", "Scrub another text"]


def _luhn(s: str) -> bool:
    d = [int(c) for c in re.sub(r"\D", "", s)]
    return 13 <= len(d) <= 19 and len(set(d)) > 1 and sum(n if i % 2 == 0 else (n * 2 - 9 if n > 4 else n * 2) for i, n in enumerate(reversed(d))) % 10 == 0


def _iban(s: str) -> bool:
    s = s.replace(" ", "")
    return 15 <= len(s) <= 34 and int("".join(str(int(c, 36)) for c in s[4:] + s[:4])) % 97 == 1


def _public_ip(s: str) -> bool:
    try:
        return ipaddress.ip_address(s).is_global
    except ValueError:
        return False


def _phone(s: str) -> bool:
    n = len(re.sub(r"\D", "", s))
    if s[0] not in "+(0" and not re.search(r"[-.]", s) and not re.fullmatch(r"\d{3} \d{3} \d{4}|\d{5} \d{5}", s):
        return False                            # "1200 900 2400" is a list of numbers
    return 10 <= n <= 15 and not re.match(r"\(?\d{4}[-./ ]\d{1,2}[-./ ]\d{1,2}(?!\d)", s)      # a date with a time is not a phone number


# (kind, pattern, check). The order matters: a card number would also pass as a phone number.
RULES: list[tuple[str, re.Pattern[str], Callable[[str], bool]]] = [
    ("EMAIL", re.compile(r"(?<![\w.+-])[\w.+-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)+"), lambda s: True),
    ("IBAN", re.compile(r"\b[A-Z]{2}\d{2}(?: ?[A-Z0-9]{4}){2,7}(?: ?[A-Z0-9]{1,3})?\b"), _iban),
    ("CARD", re.compile(r"(?<![\w.])\d(?:[ -]?\d){12,18}(?![\w])"), _luhn),
    ("SSN", re.compile(r"(?<![\w-])(?!000|666|9)\d{3}-(?!00)\d{2}-(?!0000)\d{4}(?![\w-])"), lambda s: True),
    ("AADHAAR", re.compile(r"(?<![\w-])[2-9]\d{3}([ -])\d{4}\1\d{4}(?![\w-])"), lambda s: True),
    ("PAN", re.compile(r"\b[A-Z]{3}[ABCFGHLJPT][A-Z]\d{4}[A-Z]\b"), lambda s: True),
    ("IP", re.compile(r"(?<![\w.])\d{1,3}(?:\.\d{1,3}){3}(?![\w]|\.\d)"), _public_ip),
    ("PHONE", re.compile(r"(?<![\w.+-])(?:\+\d{1,3}[ .-]?)?(?:\(\d{2,5}\)[ .-]?)?\d{2,5}(?:[ .-]\d{2,5}){1,4}(?![\w-]|\.\d)|(?<![\w.+-])\+\d{10,15}(?!\w)"), _phone),
    ("PHONE", re.compile(r"(?i:(?<=call )|(?<=phone )|(?<=mobile )|(?<=whatsapp )|(?<=number is )|(?<=text )|(?<=ring )|(?<=phone: )|(?<=mobile: ))\d{10,12}(?!\w)"), lambda s: True),
    ("ADDRESS", re.compile(r"(?<!\w)\d{1,5}[A-Za-z]?,? (?:[A-Z][\w'.-]+ ){1,4}(?:Street|St|Road|Rd|Avenue|Ave|Lane|Ln|Drive|Boulevard|Blvd|Court|Square|Terrace|Nagar|Marg)\b"), lambda s: True),
    ("NAME", re.compile(r"(?i:(?<=my name is )|(?<=my full name is ))[A-Z][\w'-]+(?: [A-Z][\w'-]+){0,3}"), lambda s: True),
]


def _secret_redaction() -> Callable[[str], str] | None:
    """The audit log's redact_text: from SkilLab-Router when it is installed, else from the audit-log skill next to this one."""
    try:
        return importlib.import_module("skillab_router.auditlog").redact_text
    except ImportError:
        pass
    script = Path(__file__).resolve().parents[2] / "audit-log" / "scripts" / "audit_log.py"
    if not script.is_file():
        return None
    if "skillab_audit_log_script" not in sys.modules:
        spec = importlib.util.spec_from_file_location("skillab_audit_log_script", script)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        sys.modules["skillab_audit_log_script"] = mod
    return sys.modules["skillab_audit_log_script"].redact_text


class Scrubber:
    """Scrubs several texts with one set of placeholders, so the same email is [EMAIL_1] in all of them.

    restore() puts the values back. Only the object holds them, in memory: they are never in the report.
    """

    def __init__(self, names: list[str] | None = None, secrets: bool = True):
        self.names = sorted({n.strip() for n in names or [] if isinstance(n, str) and n.strip()}, key=len, reverse=True)
        self.values: dict[str, str] = {}        # placeholder -> value
        self.count: dict[str, int] = {}
        self.redact = _secret_redaction() if secrets else None
        self.secrets_checked = self.redact is not None

    def _swap(self, kind: str, value: str) -> str:
        self.count[kind] = self.count.get(kind, 0) + 1
        for ph, v in self.values.items():
            if v == value and ph.startswith(f"[{kind}_"):
                return ph
        ph = f"[{kind}_{1 + sum(p.startswith(f'[{kind}_') for p in self.values)}]"
        self.values[ph] = value
        return ph

    def text(self, text: str) -> str:
        if self.redact:
            out = self.redact(text)
            if out != text:
                self.count["SECRET"] = self.count.get("SECRET", 0) + max(1, out.count("[REDACTED]") - text.count("[REDACTED]"))
            text = out
        for kind, pat, ok in RULES:
            text = pat.sub(lambda m, k=kind, ok=ok: self._swap(k, m.group()) if ok(m.group()) else m.group(), text)
        for n in self.names:
            text = re.sub(rf"(?<!\w){re.escape(n)}(?!\w)", lambda m: self._swap("NAME", m.group()), text, flags=re.I)
        return text

    def value(self, v: Any) -> Any:
        """The same for every string inside a dict or a list. Keys stay as they are."""
        if isinstance(v, str):
            return self.text(v)
        if isinstance(v, dict):
            return {k: self.value(x) for k, x in v.items()}
        if isinstance(v, (list, tuple)):
            return [self.value(x) for x in v]
        return v

    def restore(self, text: str) -> str:
        return PLACEHOLDER.sub(lambda m: self.values.get(m.group(), m.group()), text)

    def report(self) -> dict[str, Any]:
        found = [{"kind": LABEL[k], "times": n, "placeholders": [p for p in self.values if p.startswith(f"[{k}_")] or ["[REDACTED]"]}
                 for k, n in self.count.items()]
        what = ", ".join(f"{f['times']} {f['kind']}{'s' if f['times'] > 1 and f['kind'][-1] != 's' else 'es' if f['times'] > 1 else ''}" for f in found)
        summary = f"Replaced {what}." if found else "No personal data found by the patterns."
        if not self.secrets_checked:
            summary += " Keys and passwords were not checked: the audit-log redaction is not installed."
        return {"verdict": "scrubbed" if found else "clean", "summary": summary, "replaced": found,
                "secrets_checked": self.secrets_checked, "next_options": NEXT}


def scrub(text: str, names: list[str] | None = None) -> dict[str, Any]:
    s = Scrubber(names)
    clean = s.text(text)
    return {"clean_text": clean, **s.report()}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("text", nargs="?")
    ap.add_argument("--file", help="text file, or - for stdin")
    ap.add_argument("--name", action="append", default=[], help="a name to replace (repeatable)")
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args(argv)
    if (a.text is None) == (a.file is None):
        ap.error("give a text or --file")
    try:
        text = a.text if a.file is None else sys.stdin.read() if a.file == "-" else Path(a.file).read_text(encoding="utf-8")
    except OSError as exc:
        ap.error(str(exc))
    rep = scrub(text, a.name)
    if a.json:
        print(json.dumps(rep, indent=2, ensure_ascii=False))
    else:
        print(f"Summary: {rep['summary']}\nClean text: {rep['clean_text']}\nVerdict: {rep['verdict'].upper()}\nNext options:")
        print("\n".join(f"{i}. {o}" for i, o in enumerate(NEXT, 1)))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
