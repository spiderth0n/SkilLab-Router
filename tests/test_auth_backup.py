"""Shared-key auth for the HTTP API and /mcp, and encrypted backup/restore."""

import json
import logging

import pytest
from fastapi.testclient import TestClient

from skillab_router import auth, backup
from skillab_router.api import create_app

pytest.importorskip("cryptography")


@pytest.fixture(autouse=True)
def clean_env(monkeypatch, tmp_path):
    for v in ("SKILLAB_ROUTER_KEY", "SKILLAB_ROUTER_TOKEN", "SKILLAB_BACKUP_PASSPHRASE", "SKILLAB_BACKUP_PASSPHRASE_FILE"):
        monkeypatch.delenv(v, raising=False)
    monkeypatch.setenv("SKILLAB_ROUTER_CONFIG", str(tmp_path / "config.toml"))
    monkeypatch.setenv("SKILLAB_AUDIT_LOG_DIR", str(tmp_path / "audit"))
    monkeypatch.setenv("SKILLAB_STYLETWIN_HOME", str(tmp_path / "styletwin"))
    monkeypatch.setenv("SKILLAB_BACKUP_DIR", str(tmp_path / "backups"))
    return tmp_path


def test_key_lookup_order(clean_env, monkeypatch):
    assert auth.resolve_key() == (None, "none")
    (clean_env / "config.toml").write_text('[server]\nkey = "from-config"\n')
    assert auth.resolve_key() == ("from-config", "config")
    monkeypatch.setenv("SKILLAB_ROUTER_TOKEN", "old-name")
    assert auth.resolve_key() == ("old-name", "env:SKILLAB_ROUTER_TOKEN")
    monkeypatch.setenv("SKILLAB_ROUTER_KEY", "new-name")
    assert auth.resolve_key() == ("new-name", "env:SKILLAB_ROUTER_KEY")


def test_key_from_config_file_guards_http_and_mcp(clean_env, router):
    (clean_env / "config.toml").write_text('[server]\nkey = "cfg-key"\n')
    c = TestClient(create_app(router))
    assert c.get("/v1/info").status_code == 401
    assert c.post("/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "ping"}).status_code == 401
    ok = {"Authorization": "Bearer cfg-key"}
    assert c.get("/v1/info", headers=ok).status_code == 200
    assert c.post("/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "ping"}, headers=ok).status_code == 200


def test_env_key_and_constant_time_compare(router, monkeypatch):
    monkeypatch.setenv("SKILLAB_ROUTER_KEY", "k-123")
    c = TestClient(create_app(router))
    assert c.get("/v1/info", headers={"Authorization": "Bearer k-123"}).status_code == 200
    for bad in ("Bearer k-12", "Bearer k-1234", "Bearer K-123", "k-123", ""):
        assert c.get("/v1/info", headers={"Authorization": bad}).status_code == 401
    assert c.get("/healthz").status_code == 200  # health stays open
    seen = []
    real = auth.hmac.compare_digest
    monkeypatch.setattr(auth.hmac, "compare_digest", lambda a, b: seen.append((a, b)) or real(a, b))
    assert auth.check_bearer("Bearer k-123", "k-123") and seen


def test_no_key_means_open_with_warning(router, caplog):
    with caplog.at_level(logging.WARNING, logger="skillab_router.auth"):
        c = TestClient(create_app(router))
    assert c.get("/v1/info").status_code == 200
    assert any("auth is OFF" in r.getMessage() for r in caplog.records)


def test_nothing_generates_or_stores_a_key(clean_env):
    TestClient(create_app()).get("/healthz")
    assert not (clean_env / "config.toml").exists()


def _seed(tmp):
    (tmp / "audit").mkdir()
    (tmp / "audit" / "audit-2026-12.jsonl").write_text('{"event": "routing_decision"}\n')
    (tmp / "styletwin").mkdir()
    (tmp / "styletwin" / "review.json").write_text('{"style": "mine"}')
    (tmp / "styletwin" / "signals").mkdir()
    (tmp / "styletwin" / "signals" / "c1.json").write_text("[1, 2]")


def test_backup_restore_round_trip(clean_env, monkeypatch):
    import shutil

    _seed(clean_env)
    monkeypatch.setenv("SKILLAB_BACKUP_PASSPHRASE", "correct horse")
    res = backup.create()
    arc = res["archive"]
    assert res["files"] == {"audit": 1, "styletwin": 2}
    blob = open(arc, "rb").read()
    assert blob.startswith(backup.MAGIC) and b"routing_decision" not in blob and b"mine" not in blob
    shutil.rmtree(clean_env / "audit")
    shutil.rmtree(clean_env / "styletwin")
    out = backup.restore(arc)
    assert out["restored"] == {"audit": 1, "styletwin": 2}
    assert (clean_env / "audit" / "audit-2026-12.jsonl").read_text() == '{"event": "routing_decision"}\n'
    assert json.loads((clean_env / "styletwin" / "review.json").read_text()) == {"style": "mine"}
    assert (clean_env / "styletwin" / "signals" / "c1.json").read_text() == "[1, 2]"
    with pytest.raises(backup.BackupError, match="already exist"):
        backup.restore(arc)
    backup.restore(arc, overwrite=True)


def test_wrong_passphrase_and_tampering_fail(clean_env, monkeypatch, tmp_path):
    _seed(clean_env)
    pf = tmp_path / "pw.txt"
    pf.write_text("right\n")
    monkeypatch.setenv("SKILLAB_BACKUP_PASSPHRASE_FILE", str(pf))
    arc = backup.create()["archive"]
    monkeypatch.delenv("SKILLAB_BACKUP_PASSPHRASE_FILE")
    monkeypatch.setenv("SKILLAB_BACKUP_PASSPHRASE", "wrong")
    with pytest.raises(backup.BackupError, match="wrong passphrase"):
        backup.restore(arc, overwrite=True)
    monkeypatch.setenv("SKILLAB_BACKUP_PASSPHRASE", "right")
    data = bytearray(open(arc, "rb").read())
    data[-1] ^= 1
    bad = tmp_path / "bad.skb"
    bad.write_bytes(bytes(data))
    with pytest.raises(backup.BackupError, match="wrong passphrase"):
        backup.restore(bad, overwrite=True)
    monkeypatch.delenv("SKILLAB_BACKUP_PASSPHRASE")
    with pytest.raises(backup.BackupError, match="no passphrase"):
        backup.create()


def test_revoke_deletes_local_copies_but_archive_survives_until_deleted(clean_env, monkeypatch):
    import sys
    from pathlib import Path

    root = Path(__file__).resolve().parents[2] / "SkilLab"
    if not (root / "styletwin").is_dir():
        pytest.skip("root SkilLab checkout not beside the Router")
    sys.path.insert(0, str(root))
    from styletwin.capture.consent import ConsentStore

    _seed(clean_env)
    store = ConsentStore(clean_env / "styletwin")
    rec = store.grant("local-notes", ["style"])
    cid = rec.consent_id
    (clean_env / "styletwin" / "signals" / f"{cid}.json").write_text("[]")
    monkeypatch.setenv("SKILLAB_BACKUP_PASSPHRASE", "pw")
    arc = backup.create()["archive"]
    store.revoke("local-notes")
    assert not (clean_env / "styletwin" / "signals" / f"{cid}.json").exists()
    assert Path(arc).exists()  # the encrypted archive is not touched by revoke
    assert backup.delete(everything=True)["deleted"] == [arc]
    assert backup.list_archives() == []
