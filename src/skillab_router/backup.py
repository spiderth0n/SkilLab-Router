"""Encrypted backup and restore of the audit logs and the style-twin state (~/.skillab/styletwin).

    skillab-router backup create  [--out DIR]
    skillab-router backup restore ARCHIVE [--overwrite]
    skillab-router backup list    [--out DIR]
    skillab-router backup delete  [--out DIR] --all | ARCHIVE...

The passphrase is the user's: SKILLAB_BACKUP_PASSPHRASE, or a file named by SKILLAB_BACKUP_PASSPHRASE_FILE.
Nothing here generates or stores it. Each archive is a tar.gz sealed with AES-256-GCM under a key derived
from the passphrase with scrypt (random salt per archive). Layout:
    b"SKILLAB-BACKUP-1\n" | salt (16) | nonce (12) | AES-GCM ciphertext
Needs the optional 'cryptography' package (pip install "skillab-router[backup]").

Revoke-consent still deletes the local style-twin copies, but it cannot reach archives already written, so an
archive made before a revoke still holds the old copies until you delete it (backup delete --all).
"""

from __future__ import annotations

import hashlib
import io
import os
import tarfile
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

MAGIC = b"SKILLAB-BACKUP-1\n"
SUFFIX = ".skb"
SCRYPT = {"n": 2**15, "r": 8, "p": 1}


class BackupError(Exception):
    pass


def backup_dir() -> Path:
    env = os.environ.get("SKILLAB_BACKUP_DIR")
    return Path(env).expanduser() if env else Path.home() / ".skillab" / "backups"


def styletwin_home() -> Path:
    env = os.environ.get("SKILLAB_STYLETWIN_HOME")
    return Path(env).expanduser() if env else Path.home() / ".skillab" / "styletwin"


def read_passphrase() -> bytes:
    f = os.environ.get("SKILLAB_BACKUP_PASSPHRASE_FILE")
    if f:
        try:
            v = Path(f).expanduser().read_text(encoding="utf-8").rstrip("\r\n")
        except OSError as exc:
            raise BackupError(f"cannot read SKILLAB_BACKUP_PASSPHRASE_FILE: {exc}") from exc
    else:
        v = os.environ.get("SKILLAB_BACKUP_PASSPHRASE", "")
    if not v:
        raise BackupError("no passphrase: set SKILLAB_BACKUP_PASSPHRASE or SKILLAB_BACKUP_PASSPHRASE_FILE "
                          "(you choose it; SkilLab never generates or stores it)")
    return v.encode("utf-8")


def _aesgcm(passphrase: bytes, salt: bytes):
    try:
        from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    except ImportError as exc:  # pragma: no cover - depends on the install
        raise BackupError("encrypted backup needs the 'cryptography' package: pip install 'skillab-router[backup]'") from exc
    key = hashlib.scrypt(passphrase, salt=salt, dklen=32, maxmem=128 * 2**15 * 8 * 2, **SCRYPT)
    return AESGCM(key)


def _sources() -> list[tuple[str, Path]]:
    from .auditlog import log_dir

    return [("audit", log_dir()), ("styletwin", styletwin_home())]


def _pack() -> tuple[bytes, dict[str, int]]:
    buf = io.BytesIO()
    counts: dict[str, int] = {}
    with tarfile.open(fileobj=buf, mode="w:gz") as tar:
        for name, root in _sources():
            counts[name] = 0
            if not root.is_dir():
                continue
            for f in sorted(root.rglob("*")):
                if f.is_file() and not f.is_symlink():
                    tar.add(f, arcname=f"{name}/{f.relative_to(root).as_posix()}", recursive=False)
                    counts[name] += 1
    return buf.getvalue(), counts


def create(out_dir: str | Path | None = None) -> dict[str, Any]:
    pw = read_passphrase()
    d = Path(out_dir).expanduser() if out_dir else backup_dir()
    d.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(d, 0o700)
    except OSError:
        pass
    data, counts = _pack()
    salt, nonce = os.urandom(16), os.urandom(12)
    blob = MAGIC + salt + nonce + _aesgcm(pw, salt).encrypt(nonce, data, MAGIC)
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    path = d / f"skillab-backup-{stamp}{SUFFIX}"
    n = 1
    while path.exists():
        path = d / f"skillab-backup-{stamp}-{n}{SUFFIX}"
        n += 1
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "wb") as fh:
        fh.write(blob)
    return {"archive": str(path), "files": counts, "bytes": len(blob)}


def _unpack(archive: Path, pw: bytes) -> bytes:
    from cryptography.exceptions import InvalidTag

    blob = archive.read_bytes()
    head = len(MAGIC)
    if not blob.startswith(MAGIC) or len(blob) < head + 28 + 16:
        raise BackupError(f"not a SkilLab backup archive: {archive}")
    salt, nonce, ct = blob[head:head + 16], blob[head + 16:head + 28], blob[head + 28:]
    try:
        return _aesgcm(pw, salt).decrypt(nonce, ct, MAGIC)
    except InvalidTag:
        raise BackupError("wrong passphrase, or the archive was changed or damaged") from None


def restore(archive: str | Path, overwrite: bool = False) -> dict[str, Any]:
    pw = read_passphrase()
    data = _unpack(Path(archive).expanduser(), pw)
    roots = dict(_sources())
    plan: list[tuple[tarfile.TarInfo, Path]] = []
    with tarfile.open(fileobj=io.BytesIO(data), mode="r:gz") as tar:
        for m in tar.getmembers():
            parts = Path(m.name).parts
            if not m.isfile() or len(parts) < 2 or parts[0] not in roots or ".." in parts or Path(m.name).is_absolute():
                raise BackupError(f"unexpected entry in archive: {m.name}")
            plan.append((m, roots[parts[0]].joinpath(*parts[1:])))
        clashes = [str(t) for _, t in plan if t.exists()]
        if clashes and not overwrite:
            raise BackupError(f"{len(clashes)} file(s) already exist (first: {clashes[0]}); pass --overwrite to replace them")
        restored: dict[str, int] = {k: 0 for k in roots}
        for m, target in plan:
            target.parent.mkdir(parents=True, exist_ok=True)
            src = tar.extractfile(m)
            target.write_bytes(src.read() if src else b"")
            restored[Path(m.name).parts[0]] += 1
    return {"archive": str(archive), "restored": restored}


def list_archives(out_dir: str | Path | None = None) -> list[dict[str, Any]]:
    d = Path(out_dir).expanduser() if out_dir else backup_dir()
    if not d.is_dir():
        return []
    return [{"archive": str(p), "bytes": p.stat().st_size} for p in sorted(d.glob(f"*{SUFFIX}"))]


def delete(archives: list[str] | None = None, out_dir: str | Path | None = None, everything: bool = False) -> dict[str, Any]:
    targets = [Path(a["archive"]) for a in list_archives(out_dir)] if everything else [Path(a).expanduser() for a in archives or []]
    removed = []
    for t in targets:
        if t.is_file():
            t.unlink()
            removed.append(str(t))
    return {"deleted": removed}
