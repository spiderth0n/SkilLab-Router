import os
import subprocess
import sys

import pytest
from typer.testing import CliRunner

from skillab_router import cli
from skillab_router.providers import CredentialStore, config_path, get_provider_class, make_provider, mask, redact
from skillab_router.providers.credentials import read_dotenv

KEY = "sk-ant-local-9876543210zyxwvuSECRET"


def test_mask_and_redact():
    assert mask(KEY) == "sk-…CRET" and mask("") == "(not set)" and mask("abc") == "***"
    assert KEY not in redact(f"bad key {KEY} here", [KEY])


def test_config_path_is_per_os(monkeypatch, tmp_path):
    monkeypatch.setenv("SKILLAB_ROUTER_CONFIG", str(tmp_path / "c.toml"))
    assert config_path() == tmp_path / "c.toml"
    monkeypatch.delenv("SKILLAB_ROUTER_CONFIG")
    p = config_path()
    assert p.name == "config.toml" and p.parent.name == "skillab-router"


def test_lookup_order_env_dotenv_file(tmp_path):
    cls = get_provider_class("anthropic")
    dot = tmp_path / ".env"
    dot.write_text('# comment\nexport ANTHROPIC_API_KEY="from-dotenv-123456"\n', encoding="utf-8")
    store = CredentialStore(path=tmp_path / "c.toml", env={}, dotenv=dot, use_keyring=False)
    store.set("anthropic", "api_key", "from-file-123456", secret=True, persist=True)
    assert store.lookup("anthropic", cls.settings[0]) == ("from-dotenv-123456", ".env:ANTHROPIC_API_KEY")
    store.env["ANTHROPIC_API_KEY"] = "from-env-123456"
    assert store.lookup("anthropic", cls.settings[0])[1] == "env:ANTHROPIC_API_KEY"
    only_file = CredentialStore(path=tmp_path / "c.toml", env={}, dotenv=tmp_path / "none", use_keyring=False)
    assert only_file.lookup("anthropic", cls.settings[0])[0] == "from-file-123456"
    assert make_provider("anthropic", store=only_file).config["api_key"] == "from-file-123456"


def test_config_file_round_trip_and_permissions(tmp_path):
    store = CredentialStore(path=tmp_path / "sub" / "c.toml", env={}, use_keyring=False)
    store.set("cloudflare", "account_id", "acc", secret=False, persist=True)
    store.set("cloudflare", "api_token", 'tok"en\\x-123456', secret=True, persist=True)
    store.set_default("cloudflare:@cf/meta/llama-3.1-8b-instruct", persist=True)
    data = store.load_file()
    assert data["providers"]["cloudflare"]["api_token"] == 'tok"en\\x-123456'
    assert store.default_provider() == "cloudflare:@cf/meta/llama-3.1-8b-instruct"
    if os.name != "nt":
        assert oct(store.path.stat().st_mode & 0o777) == "0o600"
    rows = store.describe(get_provider_class("cloudflare"))
    assert all("123456" not in r["value"] for r in rows if r["secret"])
    assert store.remove("cloudflare", "api_token") == ["config:api_token"]
    assert store.remove("cloudflare") == ["config:account_id"] and "cloudflare" not in store.load_file().get("providers", {})


def test_keyring_backend(tmp_path):
    class FakeKeyring:
        def __init__(self):
            self.d = {}

        def set_password(self, s, k, v):
            self.d[(s, k)] = v

        def get_password(self, s, k):
            return self.d.get((s, k))

        def delete_password(self, s, k):
            if (s, k) not in self.d:
                raise KeyError(k)
            del self.d[(s, k)]

    store = CredentialStore(path=tmp_path / "c.toml", env={}, use_keyring=False)
    store.keyring = FakeKeyring()
    assert store.set("openai", "api_key", KEY, secret=True, prefer_keyring=True) == "keyring"
    assert not (tmp_path / "c.toml").exists()
    assert store.lookup("openai", get_provider_class("openai").settings[0]) == (KEY, "keyring")
    assert "keyring:api_key" in store.remove("openai")
    no = CredentialStore(path=tmp_path / "c.toml", env={}, use_keyring=False)
    with pytest.raises(RuntimeError):
        no.set("openai", "api_key", KEY, secret=True, prefer_keyring=True)


def test_read_dotenv_missing(tmp_path):
    assert read_dotenv(tmp_path / "missing") == {}


def test_cli_set_list_show_test_remove():
    runner = CliRunner()
    cli._router.clear()
    res = runner.invoke(cli.app, ["providers", "set", "anthropic", "api_key", "--value", KEY])
    assert res.exit_code == 0 and KEY not in res.output and "sk-…CRET" in res.output
    listing = runner.invoke(cli.app, ["providers", "list"])
    assert listing.exit_code == 0 and KEY not in listing.output and "anthropic" in listing.output
    assert KEY not in runner.invoke(cli.app, ["providers", "list", "--json"]).output
    assert KEY not in runner.invoke(cli.app, ["providers", "show", "anthropic"]).output
    ok = runner.invoke(cli.app, ["providers", "test", "fake"])
    assert ok.exit_code == 0 and ok.output.startswith("OK fake")
    assert runner.invoke(cli.app, ["providers", "test", "fake", "--stream"]).exit_code == 0
    bad = runner.invoke(cli.app, ["providers", "test", "anthropic"], env={"ANTHROPIC_BASE_URL": "http://127.0.0.1:9"})
    assert bad.exit_code == 1 and KEY not in bad.output and "FAIL" in bad.output
    assert "session:api_key" in runner.invoke(cli.app, ["providers", "remove", "anthropic"]).output
    # Explicit --persist writes to config file on disk
    persisted = runner.invoke(cli.app, ["providers", "set", "anthropic", "api_key", "--value", KEY, "--persist"])
    assert persisted.exit_code == 0 and "Saved anthropic.api_key" in persisted.output and KEY not in persisted.output
    assert "config:api_key" in runner.invoke(cli.app, ["providers", "remove", "anthropic"]).output
    assert runner.invoke(cli.app, ["providers", "set", "anthropic", "nope", "--value", "x"]).exit_code != 0


def test_secret_scan_passes_on_repo():
    from pathlib import Path

    root = Path(__file__).resolve().parents[1]
    p = subprocess.run([sys.executable, str(root / "tools" / "secret_scan.py")], cwd=root, capture_output=True, text=True)
    assert p.returncode == 0, p.stdout + p.stderr


def test_secret_scan_catches_a_key(tmp_path):
    from pathlib import Path

    root = Path(__file__).resolve().parents[1]
    bad = tmp_path / "leak.py"
    bad.write_text('OPENAI_API_KEY = "sk-' + "a1B2" * 10 + '"\n', encoding="utf-8")
    p = subprocess.run([sys.executable, str(root / "tools" / "secret_scan.py"), str(tmp_path)], capture_output=True, text=True)
    assert p.returncode == 1 and "leak.py" in p.stdout and "a1B2a1B2a1B2" not in p.stdout


def test_session_only_default_does_not_write_disk(tmp_path):
    cfg = tmp_path / "c.toml"
    store = CredentialStore(path=cfg, env={}, use_keyring=False)
    where = store.set("openai", "api_key", KEY, secret=True)
    assert where == "session" and not cfg.exists()
    assert store.lookup("openai", get_provider_class("openai").settings[0]) == (KEY, "session")
    assert store.remove("openai") == ["session:api_key"]
