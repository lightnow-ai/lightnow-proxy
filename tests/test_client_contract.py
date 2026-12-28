"""Client boundaries that can be verified without a provider account."""

from pathlib import Path
import tomllib

import pytest
from typer.testing import CliRunner

from lightnow_cli.commands.integrations import discover_local_lightnow_ca_file
from lightnow_cli.main import app
from lightnow_cli.target import parse_target
from lightnow_gateway import inspection_engine
from lightnow_gateway.text_restoration import Restorer
from lightnow_proxy import __version__, mcp_content


def test_package_name_alias_runs_the_same_cli():
    project = tomllib.loads((Path(__file__).parents[1] / "pyproject.toml").read_text())["project"]
    assert project["version"] == __version__
    assert project["scripts"] == {
        "lightnow": "lightnow_cli.main:cli",
        "lightnow-proxy": "lightnow_cli.main:cli",
    }


@pytest.mark.parametrize("command", ["login", "gateway configure", "gateway helper install", "proxy run", "update"])
def test_command_help(command, tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    result = CliRunner().invoke(app, [*command.split(), "--help"])
    assert result.exit_code == 0
    assert "--artifact-manifest" not in result.stdout
    if command == "login":
        assert "--issuer" not in result.stdout
        assert "--local" not in result.stdout


def test_trust_requires_explicit_configuration(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    for name in ("LIGHTNOW_REGISTRY_CA_FILE", "NODE_EXTRA_CA_CERTS"):
        monkeypatch.delenv(name, raising=False)
    cert = tmp_path / ".local-runtime/certs/lightnow-local-ca.crt"
    cert.parent.mkdir(parents=True)
    cert.touch()
    url = "https://registry.lightnow.local"
    assert discover_local_lightnow_ca_file(url) is None
    monkeypatch.setenv("LIGHTNOW_REGISTRY_CA_FILE", str(cert))
    assert discover_local_lightnow_ca_file(url) == cert
    assert discover_local_lightnow_ca_file("https://registry.example.org") is None


def test_login_target_rejects_mixed_authority():
    target = dict(schemaVersion=1, issuer="https://login.example.org", clientId="example",
                  registryApiUrl="https://registry.example.org", adminApiUrl="https://admin.example.org")
    assert parse_target(target).client_id == "example"
    with pytest.raises(ValueError):
        parse_target({**target, "issuer": "http://login.example.org"})
    with pytest.raises(ValueError):
        parse_target({**target, "extra": "unexpected"})


def test_missing_engine_cannot_advertise_inspection(monkeypatch):
    mcp_content.initialize_inspection.cache_clear()
    monkeypatch.setattr(inspection_engine, "find_spec", lambda _: None)
    with pytest.raises(mcp_content.McpInspectionUnavailable):
        mcp_content.initialize_inspection()
    assert mcp_content.initialize_inspection.cache_info().currsize == 0


def test_restore_across_response_chunks():
    marker = "[P2_" + "a" * 32 + "]"
    restore = Restorer({marker: "mia@example.org"}, 512)
    assert restore("Hello " + marker[:9]) == "Hello "
    assert restore(marker[9:], final=True) == "mia@example.org"
    with pytest.raises(ValueError, match="Unknown placeholder"):
        Restorer({}, 512)(marker, final=True)
