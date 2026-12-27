"""Shared client transport syntax. No authorization, inspection or provider account logic."""

import re

MAX_BODY_BYTES = 32 * 1024 * 1024

LIGHTNOW_AI_CREDENTIAL = re.compile(r"ln_ai_[a-f0-9]{32}_[A-Za-z0-9_-]{42}[AEIMQUYcgkosw048]", re.ASCII)

DEVICE_HEADER = "x-lightnow-device-installation-id"

CLIENT_BINDING_HEADER = "x-lightnow-ai-client-binding"

LOCAL_TOKEN_HEADER = "x-lightnow-local-client"


def client_binding(value: object) -> str | None:
    """Pass an opaque, bounded HTTP field value to Registry for verification."""
    if (
        isinstance(value, str)
        and 0 < len(value) <= 2048
        and all(33 <= ord(char) <= 126 and char != "," for char in value)
    ):
        return value
    return None


TARGET_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,79}", re.ASCII)

BROWSER_HOST = "chatgpt.com"

CLAUDE_WEB_HOST = "claude.ai"

# These internal actions must fail closed on adapters predating file-use checks.
CHATGPT_FILE_START = "lightnow.check-filename"
CHATGPT_FILE_SEND = "lightnow.check-file-message"

PRIVATE_HEADERS = [
    "proxy-authorization", "x-tenant", "x-lightnow-gateway-token", DEVICE_HEADER,
    CLIENT_BINDING_HEADER, LOCAL_TOKEN_HEADER, "x-lightnow-decision", "x-lightnow-request-id",
    "x-envoy-auth-partial-body", "x-api-key",
]
MANAGED_HEADER = "x-lightnow-authorization"


def endpoint_origin(value):
    # Mirror Registry's reviewed descriptor: DNS HTTPS origin, no port/path,
    # credentials, alternate casing, selector or URL normalization fallback.
    if not isinstance(value, str) or len(value) > 255 or not value.startswith("https://"):
        return False
    host = value[8:]
    return (
        "." in host
        and len(host) <= 253
        and all(re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", label, re.ASCII) for label in host.split("."))
    )
