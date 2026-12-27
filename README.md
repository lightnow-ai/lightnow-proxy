# LightNow Proxy

Connect your AI client to the tools and models you use at work. LightNow Proxy
runs on your computer. You manage both connections with one command, `lightnow`.

- **MCP Gateway** gives your client access to the tools in your LightNow
  Runtime profile. Change the profile to choose which servers and tools it can use.
- **AI Gateway** applies your organization's policies to model requests on
  configured connections. For example, a policy can replace email addresses
  before a prompt reaches the model.

You can use either gateway on its own. Connecting MCP tools leaves your model
connection unchanged.

<!-- mcp-name: io.github.lightnow-ai/lightnow-proxy -->

[![PyPI](https://img.shields.io/pypi/v/lightnow-proxy.svg)](https://pypi.org/project/lightnow-proxy/)
[![Official MCP Registry](https://img.shields.io/badge/dynamic/json?url=https%3A%2F%2Fregistry.modelcontextprotocol.io%2Fv0.1%2Fservers%2Fio.github.lightnow-ai%252Flightnow-proxy%2Fversions%2Flatest&query=%24.server.version&label=Official%20MCP%20Registry&logo=modelcontextprotocol)](https://registry.modelcontextprotocol.io/?q=io.github.lightnow-ai%2Flightnow-proxy)
[![Listed on LightNow](https://lightnow.ai/badge/io.github.lightnow-ai/lightnow-proxy?variant=listed)](https://lightnow.ai/servers/io.github.lightnow-ai/lightnow-proxy)

## Install LightNow

Install [uv](https://docs.astral.sh/uv/getting-started/installation/) and use
CPython 3.11 or later. This command installs the CLI, MCP Gateway, AI Gateway
connections and the native inspection engine together. uv selects the matching
wheel from [PyPI](https://pypi.org/project/lightnow-proxy/).

```sh
uv tool install lightnow-proxy==2.0.0
lightnow --version
lightnow login
lightnow context
```

| Platform | Required system |
| --- | --- |
| macOS | Apple silicon, macOS 14 or later |
| Linux | x86-64, glibc 2.34 or later |
| Windows | x64 |

For managed deployments, see [installation and verification](https://github.com/lightnow-ai/lightnow-proxy/blob/main/docs/release.md).
System-wide browser routing on macOS also requires the signed network helper.
You can use MCP Gateway without it.

Sign in with your [LightNow account](https://lightnow.ai/) in the browser.
Choose **Personal** for your own tools or your organization for team access.
If your shell cannot find `lightnow`, run `uv tool update-shell` and open a new terminal.

## Connect MCP tools to Codex

Add a server to your [Runtime profile](https://docs.lightnow.ai/getting-started/integrations-and-runtime-profiles/).
Local servers may also need Node.js, Python or Docker on your computer.

**Already using MCP servers in Codex?** [Import the connections you want to keep](https://docs.lightnow.ai/how-to/import-existing-mcp-config/)
before syncing. Sync replaces direct entries in your client configuration.
Review the changes before confirming and keep the backup file private.

```sh
lightnow sync --client codex --local-proxy
lightnow config-status --client codex
```

Start a new Codex session and enter `/mcp`. Look for `lightnow` and the tools
you selected. If you use a profile other than `default`, add `--profile NAME`
to the sync command.

For Claude Code, Claude Desktop, Cursor and other clients, follow the
[client setup guides](https://docs.lightnow.ai/getting-started/sync-mcp-clients/).

## Use AI Gateway

Choose your client in the [model connection guide](https://docs.lightnow.ai/getting-started/model-connections/).
Your sign-in method and setup steps depend on the client and the connections
your organization allows.

```sh
lightnow gateway profiles
lightnow gateway status
```

If no connection appears, finish setup for your client first. Once connected,
send a short prompt without sensitive data. If you have access to **Control
Plane → Explorer → AI Gateway**, open the request to see which policy applied
and whether LightNow forwarded it.

## Activity and privacy

LightNow can show client presence, connection health and MCP request activity in
the Control Plane. MCP runtime events include information such as the client,
profile, server, tool name, outcome and duration.

Optional activity capture and tool-argument capture have separate settings.
Argument capture is enabled by default. Credential-like fields are redacted.
Managed connection events omit argument values. Tool results, resource contents
and resolved credentials are excluded from runtime events.

Managed connections also record the execution metadata required for their audit
history, independently of optional activity capture. Optional activity reporting
is best effort, so a missing event does not establish whether a tool ran.

See [MCP activity](https://docs.lightnow.ai/how-to/inspect-runtime-events/)
and [AI Gateway decisions](https://docs.lightnow.ai/how-to/investigate-ai-gateway-requests/)
for details about each type of request.

## Troubleshooting

| Symptom | Next step |
| --- | --- |
| Codex shows no tools | Check the workspace and profile, then run `lightnow config-status --client codex` and restart Codex. |
| A local MCP server fails to start | Check that the server runtime is on your PATH and that the required credentials are available. |
| A model request fails | Check the connection with `lightnow gateway status`. Use the request reference, if available, to [investigate the decision](https://docs.lightnow.ai/how-to/investigate-ai-gateway-requests/). |

Run `lightnow --help` for all commands. See the [CLI guide](https://github.com/lightnow-ai/lightnow-proxy/blob/main/docs/CLI.md)
for profile and connection settings.

## Licenses

The open-source LightNow Proxy client uses the [Apache License 2.0](https://github.com/lightnow-ai/lightnow-proxy/blob/main/LICENSE).
The compiled inspection engine included in the platform wheels is covered by
the [ApiTree EULA](https://lightnow.ai/terms). Your organization may keep the
wheel in an internal package repository and deploy it to multiple devices
for authorized users. Each wheel includes the third-party license notices.

## Contributing

See [how the gateways work](https://github.com/lightnow-ai/lightnow-proxy/blob/main/docs/ARCHITECTURE.md) and [run the client tests](https://github.com/lightnow-ai/lightnow-proxy/blob/main/docs/release.md#source-checks).
Read the [contribution guidelines](https://github.com/lightnow-ai/.github/blob/main/CONTRIBUTING.md).
