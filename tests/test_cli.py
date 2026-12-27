from __future__ import annotations

import subprocess
import sys

import pytest

from lightnow_proxy import __version__
from lightnow_proxy import main as proxy_main


def test_version_flag_prints_package_version() -> None:
    result = subprocess.run(
        [sys.executable, "-m", "lightnow_cli.main", "--version"],
        check=True,
        capture_output=True,
        text=True,
    )

    assert result.stdout.strip() == f"LightNow CLI {__version__}"


def test_health_flag_prints_json_and_uses_degraded_exit_code_for_empty_profile(tmp_path) -> None:
    config_path = tmp_path / "proxy.yaml"
    config_path.write_text(
        """
auth:
  enabled: false
  issuer: https://auth.example.test/realms/example
local_proxy:
  enabled: true
  profile: default
profiles:
  default: {}
upstreams: {}
""".strip(),
        encoding="utf-8",
    )

    result = subprocess.run(
        [
            sys.executable,
            "-m",
            "lightnow_cli.main", "proxy", "run",
            "--config",
            str(config_path),
            "--health",
            "--json",
        ],
        capture_output=True,
        text=True,
    )

    assert result.returncode == 2
    assert '"status": "degraded"' in result.stdout
    assert '"warning": "profile has no upstream MCP servers"' in result.stdout


def test_health_reports_non_secret_connection_binding(tmp_path) -> None:
    config_path = tmp_path / "proxy.yaml"
    config_path.write_text(
        """
auth:
  enabled: false
  issuer: https://auth.example.test/realms/example
local_proxy:
  enabled: true
  connection_id: 10d45f35-3143-482b-bda2-7f3931667049
  connection_alias: lightnow-acme
  account_label: Developer
  scope_type: tenant
  scope_id: tenant-1
  profile: engineering
registry_api:
  enabled: false
  base_url: https://registry.example.test
  cli_session_path: /tmp/session.json
  expected_issuer: https://auth.example.test/realms/example
  expected_subject: user-1
profiles:
  engineering: {}
upstreams: {}
""".strip(),
        encoding="utf-8",
    )

    result = subprocess.run(
        [
            sys.executable,
            "-m",
            "lightnow_cli.main", "proxy", "run",
            "--config",
            str(config_path),
            "--health",
            "--json",
        ],
        capture_output=True,
        text=True,
    )

    assert result.returncode == 2
    assert '"connection_alias": "lightnow-acme"' in result.stdout
    assert '"account_label": "Developer"' in result.stdout
    assert '"scope_type": "tenant"' in result.stdout
    assert '"expected_subject": "user-1"' in result.stdout
    assert "session.json" not in result.stdout


def test_health_flag_uses_default_user_config_path(tmp_path, monkeypatch, capsys) -> None:
    config_path = tmp_path / "lightnow-proxy" / "default.yaml"
    config_path.parent.mkdir(parents=True)
    config_path.write_text(
        """
auth:
  enabled: false
  issuer: https://auth.example.test/realms/example
local_proxy:
  enabled: true
  profile: default
profiles:
  default: {}
upstreams: {}
""".strip(),
        encoding="utf-8",
    )

    # Exercise the actual parser default with an explicit fixture path. Keep
    # HOME/CODEX_HOME unchanged and retain the parent Python file guards.
    monkeypatch.setattr(proxy_main, "DEFAULT_CONFIG_PATH", config_path)
    monkeypatch.delenv("LIGHTNOW_PROXY_CONFIG", raising=False)
    monkeypatch.setattr(sys, "argv", ["lightnow", "proxy", "run", "--health", "--json"])
    with pytest.raises(SystemExit) as result:
        from lightnow_cli.main import cli
        cli()
    output = capsys.readouterr()
    assert result.value.code == 2
    assert '"status": "degraded"' in output.out
    assert str(config_path) not in output.err


def test_missing_config_file_prints_error_instead_of_traceback(tmp_path) -> None:
    result = subprocess.run(
        [
            sys.executable,
            "-m",
            "lightnow_cli.main", "proxy", "run",
            "--config",
            str(tmp_path / "does-not-exist.yaml"),
            "--health",
        ],
        capture_output=True,
        text=True,
    )

    assert result.returncode == 2
    assert "config file not found" in result.stderr
    assert "Traceback" not in result.stderr
