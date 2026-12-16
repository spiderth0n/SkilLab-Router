#!/usr/bin/env python3
"""Fail if anything that looks like a real credential is in the repository (or the given folder).

    python tools/secret_scan.py            # scan the files git tracks (or the working tree)
    python tools/secret_scan.py some/dir   # scan a folder

Placeholders such as "your-api-key-here" or "<OPENAI_API_KEY>" are fine. Findings print the file, line and rule, never
the matched value.
"""

from __future__ import annotations

import re
import subprocess
import sys
from pathlib import Path

RULES = [
    ("openai key", re.compile(r"\bsk-(?:proj-|live-)?[A-Za-z0-9_\-]{32,}")),
    ("anthropic key", re.compile(r"\bsk-ant-[A-Za-z0-9_\-]{24,}")),
    ("emergent key", re.compile(r"\bsk-emergent-[A-Za-z0-9_\-]{16,}")),
    ("xai key", re.compile(r"\bxai-[A-Za-z0-9]{32,}")),
    ("github token", re.compile(r"\b(?:ghp|gho|ghs|ghu|github_pat)_[A-Za-z0-9_]{30,}")),
    ("aws access key", re.compile(r"\bAKIA[0-9A-Z]{16}\b")),
    ("google api key", re.compile(r"\bAIza[0-9A-Za-z_\-]{35}\b")),
    ("slack token", re.compile(r"\bxox[abposr]-[A-Za-z0-9-]{10,}")),
    ("private key", re.compile(r"-----BEGIN (?:RSA |EC |OPENSSH )?PRIVATE KEY-----")),
    ("assigned secret", re.compile(r"(?i)\b(?:api_key|api_token|secret|password|token)\s*[=:]\s*[\"']([A-Za-z0-9_\-./+]{24,})[\"']")),
]
ALLOW = re.compile(r"(?i)(your|example|placeholder|changeme|dummy|test|fake|xxxx|<|\$\{|SECRET\b|redacted)")
SKIP_DIRS = {".git", ".venv", "venv", "node_modules", "__pycache__", ".pytest_cache", ".ruff_cache", "dist", "build"}
SKIP_SUFFIX = {".gz", ".png", ".jpg", ".ico", ".svg", ".woff", ".woff2", ".pdf"}


def files(root: Path, use_git: bool) -> list[Path]:
    if use_git:
        try:
            out = subprocess.check_output(["git", "ls-files", "-co", "--exclude-standard"], cwd=root, text=True, stderr=subprocess.DEVNULL)
            return [root / f for f in out.splitlines() if f]
        except Exception:  # noqa: BLE001 - not a git checkout
            pass
    return [p for p in root.rglob("*") if p.is_file() and not (set(p.relative_to(root).parts) & SKIP_DIRS)]


def scan(root: Path, use_git: bool = True) -> list[str]:
    findings = []
    for path in files(root, use_git):
        if path.suffix in SKIP_SUFFIX or not path.is_file():
            continue
        try:
            text = path.read_text(encoding="utf-8")
        except (UnicodeDecodeError, OSError):
            continue
        for n, line in enumerate(text.splitlines(), 1):
            for rule, rx in RULES:
                m = rx.search(line)
                if m and not ALLOW.search(m.group(0)):
                    findings.append(f"{path.relative_to(root)}:{n}: possible {rule}")
    return findings


def main() -> int:
    target = Path(sys.argv[1]).resolve() if len(sys.argv) > 1 else Path(__file__).resolve().parents[1]
    findings = scan(target, use_git=len(sys.argv) == 1)
    for f in findings:
        print(f)
    print(f"secret scan: {len(findings)} finding(s)")
    return 1 if findings else 0


if __name__ == "__main__":
    sys.exit(main())
