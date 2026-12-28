"""Load the one authenticated browser policy approved for this client build."""

import json
import re
from pathlib import Path
from typing import Any

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

from .browser_kernel import BROWSER_KERNEL_DIGESTS, BROWSER_KERNEL_VERSION
from .transport_contract import BROWSER_HOST, CLAUDE_WEB_HOST

_BUNDLE = Path(__file__).with_name("browser_routes.json")
_LIMIT = 256 * 1024
# The approved route bundle cannot select its own verification key or signature.
_VERIFY_KEY = bytes.fromhex(
    "ace80468056565d57690712603884f7b48285f6a6257cc286f15612adbbdea25"
)
_SIGNATURE = bytes.fromhex(
    "fbc4ce18f69f3868737ff234d3371bfd7656bfd9f1cfd2b3856135e6d9df79a6"
    "66af3ac27e0c6589b41718c21d4003f066b68ddb3a4af21cb6c5a3008c9f1d08"
)


def _verified_bytes() -> bytes:
    try:
        if _BUNDLE.is_symlink() or not _BUNDLE.is_file():
            raise ValueError("Missing browser routes")
        with _BUNDLE.open("rb") as stream:
            data = stream.read(_LIMIT + 1)
        if len(data) > _LIMIT:
            raise ValueError("Oversized browser routes")
        Ed25519PublicKey.from_public_bytes(_VERIFY_KEY).verify(_SIGNATURE, data)
        return data
    except (OSError, InvalidSignature):
        raise ValueError("Cannot verify browser routes") from None


AttachmentBinding = tuple[int, int | None, str]


def browser_routes(
    browser_host: str, gateway_host: str, credential: str, attachment: AttachmentBinding | None = None,
    *, restore_text: bool = False, device_scope: bool = False,
) -> list[dict[str, Any]]:
    """Bind the validated listener inputs to typed slots in a fresh route set."""
    data = _verified_bytes()
    bindings = {
        "hostname": gateway_host,
        "authority": f"{gateway_host}:443",
        "authorization": f"Bearer {credential}",
        "authorization_expression": json.dumps(f"Bearer {credential}"),
    }

    chatgpt_processor = browser_host == BROWSER_HOST and attachment is not None
    claude_text = browser_host == CLAUDE_WEB_HOST and device_scope and restore_text and attachment is not None
    if restore_text and not (chatgpt_processor or claude_text):
        raise ValueError("Missing browser text processor")
    if chatgpt_processor or claude_text:
        processor, listener, nonce = attachment
        if (listener is not None or type(processor) is not int or not 1024 <= processor <= 65535
                or not isinstance(nonce, str) or not re.fullmatch("[0-9a-f]{64}", nonce)):
            raise ValueError("Invalid browser attachment listener")
        bindings.update(upload_processor=f"127.0.0.1:{processor}", listener_proof=json.dumps(nonce))
    if browser_host == CLAUDE_WEB_HOST and not claude_text:
        if attachment is None:
            raise ValueError("Missing browser attachment listener")
        processor, listener, nonce = attachment
        if (processor == listener or not all(type(port) is int and 1024 <= port <= 65535 for port in (processor, listener))
                or not re.fullmatch("[0-9a-f]{64}", nonce)):
            raise ValueError("Invalid browser attachment listener")
        bindings.update(upload_processor=f"127.0.0.1:{processor}", action_listener=f"127.0.0.1:{listener}",
                        listener_proof=json.dumps(nonce))

    def bind(item: dict[str, Any]) -> dict[str, Any] | str:
        if "$bind" not in item:
            return item
        name = item["$bind"]
        if len(item) != 1 or not isinstance(name, str) or name not in bindings:
            raise ValueError("Invalid browser route binding")
        return bindings[name]

    bundle = json.loads(data)
    if (
        not isinstance(bundle, dict)
        or bundle.keys() != {"schema", "kernel", "routes", "chatgpt_device", "chatgpt_text", "claude_text"}
        or bundle["schema"] != "lightnow.browser-routes.v3"
        or bundle["kernel"]
        != {"version": BROWSER_KERNEL_VERSION, "sha256": BROWSER_KERNEL_DIGESTS}
        or not isinstance(bundle["routes"], dict)
        or bundle["routes"].keys() != {BROWSER_HOST, CLAUDE_WEB_HOST}
        or browser_host not in bundle["routes"]
    ):
        raise ValueError("Incompatible browser routes")
    # A profile can have a text processor without being a device listener.
    # Only device listeners keep the upload and browser detection routes.
    device = chatgpt_processor and (device_scope or not restore_text)
    selected = bundle["chatgpt_device"] if device else bundle["routes"][browser_host]
    if restore_text:
        expected = "extProc" if device else "extAuthz"
        replacements = {r["name"]: r for r in bundle["claude_text" if claude_text else "chatgpt_text"]}
        if len(replacements) != 2:
            raise ValueError("Missing signed text routes")
        for i, current in enumerate(selected):
            if current["name"] in replacements:
                route = replacements.pop(current["name"])
                if route["matches"] != current["matches"] or expected not in current["policies"]:
                    raise ValueError("Invalid signed text route")
                selected[i] = route
        if replacements:
            raise ValueError("Unbound signed text route")
    routes = json.loads(json.dumps(selected), object_hook=bind)
    if (
        not isinstance(routes, list)
        or len(routes) < 2
        or any(
            not isinstance(route, dict) or route.get("gateways") != "browser"
            for route in routes
        )
        or routes[-1].keys() != {"name", "gateways", "policies"}
        or routes[-1]["policies"]
        != {
            "directResponse": {
                "status": 403,
                "body": "Unsupported LightNow browser request",
            }
        }
    ):
        raise ValueError("Missing terminal browser denial")
    return routes
