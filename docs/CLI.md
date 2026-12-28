# Use the LightNow CLI

Install [LightNow Proxy](../README.md#install-lightnow) and run `lightnow login`.
Use `lightnow context` to choose your personal workspace or an organization.

Run `lightnow --help` for commands grouped by task. Every command has its own
`--help`, and the CLI supports shell completion through `--install-completion`.

| Task | Command |
| --- | --- |
| Start the local MCP proxy | `lightnow proxy run --config <path> --transport stdio` |
| Sign in | `lightnow login` |
| Choose an organization | `lightnow context` |
| Check the signed-in account | `lightnow status` or `lightnow whoami` |
| Connect MCP tools to Codex | `lightnow sync --client codex --local-proxy` |
| Inspect that MCP configuration | `lightnow config-status --client codex` |
| Find an MCP server | `lightnow search --help` |
| Validate or publish a server | `lightnow validate --help` or `lightnow publish --help` |
| Manage AI Gateway connections | `lightnow gateway --help` |
| Check for package updates | `lightnow update --check` |

## Use profiles and organization connections

Choose which servers a client can use through its Runtime profile in LightNow.
The available tools come from those servers. The proxy includes no built-in
business tools. It supports local stdio servers and remote Streamable HTTP
servers, as well as resources exposed by those servers.

Choose your organization with `lightnow context`. Replace `engineering` with
the name of your Runtime profile.

```sh
lightnow sync --client codex --local-proxy \
  --connection lightnow-team --profile engineering
```

Sign in with the intended account before syncing. Give each connection a distinct
`lightnow-…` alias when connecting several accounts or organizations to the same
client. Existing connections stay bound to the account used to create them.

See [Runtime profiles](https://docs.lightnow.ai/getting-started/integrations-and-runtime-profiles)
for server selection, credentials and organization access.

## Manage a saved browser connection

```sh
lightnow gateway profiles
lightnow gateway status
lightnow gateway start
lightnow gateway stop
```

Compare `lightnow status` (current CLI account and workspace) with
`lightnow gateway status` (saved proxy login items on macOS). Signing in with
`lightnow login` changes the CLI account. Use `lightnow login --session-only`
to save another session while keeping your current CLI selection. Both commands
leave existing browser connections bound to their original accounts.

`lightnow gateway profiles` lists all saved browser connections. It shows the
email when available and the workspace alias from the saved session when it
matches a single organization. An unknown workspace in `--details` appears as `Unavailable`
(`null` in `--json`). Use `--details` to see destinations and connection types.
Listing profiles works offline. LightNow checks access when you connect.

With multiple matches, select a distinct row in the interactive prompt.
Scripts can use `--client` if it identifies one connection. If two rows look
identical, you can still select any other distinct row.

To switch accounts on a CLI-managed macOS proxy, stop the old connection
and select the intended account when starting the enrolled replacement.
Check the network routing with `lightnow gateway helper status`.

```sh
lightnow gateway stop --client macos-proxy
lightnow gateway start --client macos-proxy --network-service Wi-Fi
lightnow gateway helper status
```

For a dedicated Chrome connection or a Claude-only macOS proxy, use the
corresponding command below.

```sh
lightnow gateway open --client chrome --expires-at "$LIGHTNOW_BROWSER_EXPIRY"
lightnow gateway start --client macos-proxy --network-service Wi-Fi --claude-web --no-chatgpt-web
```

Set `LIGHTNOW_BROWSER_EXPIRY` to a future ISO 8601 timestamp with its time zone
before opening Chrome or Firefox. `open` runs in the foreground.
`start` registers a macOS login item for an enrolled Firefox proxy or the
shared macOS proxy. The macOS proxy renews automatically and rejects an expiry.
Without `--network-service`, `start` only manages the login item and leaves
OS/browser settings unchanged. With that option, the CLI requires the approved
native macOS helper, waits for the selected proxy's exact PAC, and activates the
named network service. The helper captures its previous PAC state before the
change. A registered login item
alone does not establish listener health or hosted inspection; verify a
permitted request and a policy block in the selected browser.
The Claude-only example requires its separately prepared certificate and keeps
ChatGPT outside that proxy's selected destinations.

If the helper already owns active network routing, stop it before reloading or
changing the shared proxy listener. Start refuses that change before touching
the login item, so an existing route cannot be left pointing at a replaced port.

For CLI-managed routing, `stop` first asks the helper to restore the saved PAC
state, then removes the login item. Changes outside the CLI cause a conflict;
the CLI preserves those changes and keeps the listener running. Missing or
unapproved helpers never trigger repeated administrator prompts or a direct
Authorization Services fallback.

For legacy routing activated manually without a helper snapshot, restore the network service's previous Automatic Proxy
Configuration in System Settings → Network → service → Details → Proxies.
For Firefox, restore the selected browser profile's previous proxy setting.
The macOS command checks every network service and refuses to stop a listener
while a service still points to a LightNow PAC. Previous settings were not
captured by the earlier enrollment flow, so the CLI cannot safely reconstruct
them. Removal keeps browser data and certificates; trust removal uses the
approved platform workflow.

### Install the macOS helper

The CLI only installs helpers signed with ApiTree's Developer ID Application
certificate and notarized by Apple. Run `approve` if macOS asks you to allow
the background service.

```sh
lightnow gateway helper install --app '/path/to/LightNow Gateway Helper.app'
lightnow gateway helper approve
lightnow gateway helper status
```

LightNow checks notarization during installation. When you start or stop the
proxy, it verifies the installed code locally.
The helper changes PAC settings only; certificate trust remains the separately
reviewed browser/OS enrollment step. `helper remove` refuses active routing and
retains the app after unregistering the service.

`gateway configure` and `gateway revoke` also select existing browser
connections without retyping the original enrollment identifiers:

```sh
lightnow gateway configure --client macos-proxy --prepare-claude-web
lightnow gateway revoke --client chrome
```

Stop a proxy login item and restore routing before detaching its profile.
Configuration reuses the saved exact account, Registry, organization and
Gateway binding, and validates the named session. It never substitutes the
currently active CLI account. Mixing a legacy saved-profile selector with
enrollment overrides is an error.

### Run the Firefox proxy separately

To save the login for that Firefox identity, use
`lightnow login --target <reviewed-target.json> --session-only`. The command
prints the named session ID while keeping the current CLI selection.

To enroll an existing Firefox profile, use `lightnow gateway configure` with
`--client firefox --prepare-firefox-existing-profile` and the reviewed named
session and workspace arguments. The command prompts for a private import
password and prints the server CA and encrypted client bundle paths without
creating browser preferences or a second Firefox profile. In the intended
Firefox profile, import the server CA under **Authorities** and the client
bundle under **Your Certificates**. Trust the CA for website identification
after checking the displayed SHA-256 fingerprint. The import password protects
the client bundle and is distinct from your LightNow or provider password.

Start the proxy without opening a browser:

```sh
lightnow ai-gateway-browser --profile "$LIGHTNOW_FIREFOX_PROFILE" \
  --listen-port 9155 --expires-at "$LIGHTNOW_BROWSER_EXPIRY"
```

Set the profile variable to the existing LightNow profile ID and the expiry to
a future UTC timestamp. The command prints a PAC URL after establishing the
local listener. The selected Firefox profile must already trust the provisioned
server CA, present the enrolled client certificate and disable direct fallback
for the managed route. Use that PAC in the selected profile only. The command
does not write Firefox preferences or enroll an existing profile. Stop it with
SIGTERM to close the listener and revoke its LightNow credential. Expiry has the
same effect. A busy port stops startup instead of selecting another port.

After verifying that the foreground proxy works for the selected Firefox
profile, configure the macOS login item with the same port and expiry:

```sh
lightnow ai-gateway-browser-agent --profile "$LIGHTNOW_FIREFOX_PROFILE" \
  --listen-port 9155 --expires-at "$LIGHTNOW_BROWSER_EXPIRY"
```

This registers a user LaunchAgent and requests its initial start. It uses the
named LightNow session to issue the browser credential. It stops at the
configured expiry and does not restart itself after exit. Check the browser
route with a synthetic request before relying on it. To remove the login item,
restore the prior Firefox proxy setting and run:

```sh
lightnow ai-gateway-browser-agent --profile "$LIGHTNOW_FIREFOX_PROFILE" --remove
```

Removing the item keeps Firefox data and certificates in place. To change the
port or extend the expiry, remove the existing item and register the new
settings explicitly.

## Output conventions

- The normal view presents clients and accounts in short columns. Internal
  identifiers remain implementation details, including in `--details` and JSON.
- Suggested commands have their own lines and appear in bold cyan on a capable
  terminal. Descriptions remain ordinary text, so commands are easy to find and
  copy. Help examples follow the same convention.
- Rich detects terminal capabilities. Redirected output contains no ANSI
  styling; `NO_COLOR` suppresses color while retaining supported emphasis.
- Connection data goes to stdout. Suggested actions and selection prompts go to
  stderr. `--json` produces JSON only, without action hints or terminal styling.
- `--details` adds destination and connection-mode information for diagnosis,
  without turning the normal view into a technical inventory.

## Initial enrollment and native AI clients

Use the account and organization settings your administrator provides.
Run `lightnow gateway configure --help` for the required options. See
[model connections](https://docs.lightnow.ai/getting-started/model-connections/)
for client-specific instructions.

Use `lightnow gateway codex --help`, `lightnow gateway claude --help` or
`lightnow gateway claude-desktop --help` for the available launch options.
For system-wide browser routing, see [macOS setup](release.md#macos-network-helper).
