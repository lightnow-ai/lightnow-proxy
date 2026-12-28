"""Saved browser profiles keep their own identity across CLI sign-ins."""

import json
from pathlib import Path
from unittest.mock import AsyncMock
from uuid import uuid4

import jwt
import pytest
from typer.testing import CliRunner

from lightnow_cli.commands import auth, gateway
from lightnow_cli.config import ConfigManager, DEFAULT_ISSUER
from lightnow_cli.main import app


@pytest.fixture
def accounts(tmp_path, monkeypatch):
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    manager = ConfigManager()
    monkeypatch.setattr(auth, "config_manager", manager)
    monkeypatch.setattr(gateway, "config_manager", manager)
    monkeypatch.setattr(gateway, "browser_agent_status", lambda _: "registered")
    return manager


def sign_in(monkeypatch, subject, email, organization, *options, name="Alex"):
    claims = {
        "iss": DEFAULT_ISSUER,
        "sub": subject,
        "email": email,
        "name": name,
        "organization": organization,
    }
    token = jwt.encode(claims, key="", algorithm="none")
    monkeypatch.setattr(
        auth, "device_code_flow", AsyncMock(return_value={"access_token": token})
    )
    monkeypatch.setattr(auth, "fetch_user_info", AsyncMock(return_value=claims))
    result = CliRunner().invoke(app, ["login", *options])
    assert result.exit_code == 0, result.exception


def save_profile(manager, subject, tenant, session):
    binding = {
        "client": "macos-proxy",
        "session_id": session,
        "issuer": DEFAULT_ISSUER,
        "subject": subject,
        "tenant_identifier": tenant,
        "gateway_origin": "https://gateway.example.org",
    }
    path = (
        manager.config_dir
        / "browser-profiles"
        / f"macos-proxy-{uuid4().hex}"
        / "lightnow-ai.json"
    )
    manager._atomic_write_json(path, {"binding": binding})
    path.parent.parent.chmod(0o700)


def test_same_name_in_one_workspace_across_cli_logins(accounts, monkeypatch):
    tenant, first, second = (str(uuid4()) for _ in range(3))
    orgs = {"other": {"id": str(uuid4())}, "acme": {"id": tenant}}
    sign_in(monkeypatch, first, "first@example.org", orgs)
    saved = accounts.load_config().active_session_id
    save_profile(accounts, first, tenant, saved)
    sign_in(monkeypatch, second, "second@example.org", orgs, "--session-only")
    assert accounts.load_config().active_session_id == saved
    sign_in(monkeypatch, second, "second@example.org", orgs)
    active = accounts.load_config().active_session_id
    assert active != saved
    for args in (
        ["status"],
        ["profiles"],
        ["profiles", "--details"],
        ["profiles", "--json"],
    ):
        result = CliRunner().invoke(app, ["gateway", *args], env={"COLUMNS": "110"})
        assert result.exit_code == 0, result.exception
        if args == ["status"]:
            assert "lightnow status" in result.stderr
        assert "first@example.org" in result.stdout and "acme" in result.stdout
        assert all(
            value not in result.output
            for value in (tenant, saved, first, "other", "second@example.org")
        )
    save_profile(accounts, second, tenant, active)
    result = CliRunner().invoke(app, ["gateway", "profiles", "--json"])
    assert sorted(row["account"] for row in json.loads(result.stdout)) == [
        "first@example.org",
        "second@example.org",
    ]
    assert accounts.load_config().active_session_id == active


def test_do_not_guess_workspace_or_display_foreign_session(accounts, monkeypatch):
    subject, tenant = str(uuid4()), str(uuid4())
    sign_in(
        monkeypatch, subject, "alex@example.org", {"elsewhere": {"id": str(uuid4())}}
    )
    session = accounts.load_config().active_session_id
    save_profile(accounts, subject, tenant, session)
    save_profile(accounts, str(uuid4()), tenant, session)
    result = CliRunner().invoke(app, ["gateway", "profiles", "--json"])
    assert result.exit_code == 0
    assert "elsewhere" not in result.stdout
    assert result.stdout.count("alex@example.org") == 1
    assert "account binding mismatch" in result.stdout


def test_unrelated_duplicate_profiles_do_not_block_a_distinct_account(monkeypatch):
    proxy = gateway.SetupClient.MACOS_PROXY
    old = gateway.ProfileSummary(
        proxy, "saved account", "gateway.example.org", "System proxy"
    )
    current = gateway.ProfileSummary(
        proxy, "alex@example.org", "gateway.example.org", "System proxy", "acme"
    )
    monkeypatch.setattr(
        gateway, "local_profiles", lambda **_: {"a": old, "b": old, "c": current}
    )
    monkeypatch.setattr(gateway.sys.stdin, "isatty", lambda: True)

    def choose(*args, choices, **kwargs):
        assert choices == ["3"]
        return 3

    monkeypatch.setattr(gateway.IntPrompt, "ask", choose)
    assert gateway.select_profile(None) == "c"


def test_generated_labels_and_mismatched_claims_are_not_shown(accounts, monkeypatch):
    subject, tenant = str(uuid4()), str(uuid4())
    sign_in(
        monkeypatch,
        subject,
        "alex@example.org",
        {f"org-{tenant}-example": {"id": tenant}},
        name=f"scim-{subject}",
    )
    session = accounts.load_config().active_session_id
    save_profile(accounts, subject, tenant, session)
    claims = {
        "iss": DEFAULT_ISSUER,
        "sub": subject,
        "preferred_username": f"scim-{subject}",
        "organization": {f"org-{tenant}-example": {"id": tenant}},
    }
    monkeypatch.setattr(gateway.CliSession, "token_claims", lambda self: claims)
    row = next(iter(gateway.local_profiles().values()))
    assert row.account == "saved account"
    assert row.workspace is None
    claims.update(sub=str(uuid4()), email="unrelated@example.org")
    row = next(iter(gateway.local_profiles().values()))
    assert row.account == "account binding mismatch"
    assert row.workspace is None
