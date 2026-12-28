# Installation and verification

## Install the client

Follow the [installation instructions](../README.md#install-lightnow) for
the supported platforms. The PyPI project is `lightnow-proxy`. Use `lightnow` for
interactive commands. MCP clients using `uvx` can invoke the same CLI by its
package name, `lightnow-proxy`. The wheel includes the native inspection engine.
The hosted AI Gateway runs at LightNow.

## Managed deployments

Get the wheel for each operating system and processor from
[GitHub Releases](https://github.com/lightnow-ai/lightnow-proxy/releases).
Keep its matching `.whl.sig` file next to it. Verify the signed checksums
with a release key obtained independently from the downloads. Your
organization may mirror the wheels internally for authorized devices.
Mirror all required Python dependencies as well for an offline installation.

For example, on a machine that has access to a complete local wheel directory,
run the following commands from its parent directory.

```sh
uv tool install --no-index --find-links ./wheels lightnow-proxy
lightnow --version
lightnow proxy run --help
```

For a signed update, run `lightnow update --help` and provide both the wheel
and your trusted public key. Ordinary installation from PyPI does not perform
the separate LightNow signature check.

## macOS network helper

System-wide routing for supported browser domains requires a one-time macOS
setup. Obtain the signed, notarized **LightNow Gateway Helper.app** from
your administrator or the corresponding release. Extract the application
before installing it. For example, from the directory containing the app,
run the following commands as your normal macOS user.

```sh
lightnow gateway helper install --app "./LightNow Gateway Helper.app"
lightnow gateway helper status
```

If approval is required, run `lightnow gateway helper approve` and allow
the helper in System Settings. Follow the [browser setup instructions](https://docs.lightnow.ai/getting-started/model-connections/)
to configure routing and certificate trust. Installing the client alone
leaves browser traffic unchanged.

## Source checks

Use a source checkout for development. It contains the client and the
native interface. The compiled inspection engine and the browser route
bundle are supplied with the platform wheels. Managed connections require
the platform package.

```sh
uv sync --locked --extra dev
uv run --locked --extra dev ruff check src tests examples
uv run --locked --extra dev python -m pytest -q
```

The transport unit tests supply the interface handshake when running
from source. Installed-wheel tests use the native implementation.
[Release verification](../ci/RISK_AND_RELEASE.md) covers the platform files,
source checks, signatures and publication order.
