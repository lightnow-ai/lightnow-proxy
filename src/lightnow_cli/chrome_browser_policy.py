"""Chrome Enterprise settings for an enrolled LightNow browser profile."""

import base64
import json

from lightnow_gateway.browser_transport import BROWSER_HOST, browser_pac_data_url


def chrome_browser_policy(
    *,
    proxy_port: int,
    server_ca_der: bytes,
    client_issuer: str,
    client_subject: str,
) -> dict[str, object]:
    """Render mandatory cloud-profile policies for an already provisioned identity.

    The caller supplies the approved LightNow server CA and the enrolled Chrome
    identity. Export these settings to the existing managed profile channel.
    """
    if not isinstance(server_ca_der, bytes) or not 1 <= len(server_ca_der) <= 16384:
        raise ValueError("Invalid browser server certificate")
    if any(
        not isinstance(name, str)
        or not 1 <= len(name) <= 256
        or name != name.strip()
        or not name.isprintable()
        for name in (client_issuer, client_subject)
    ):
        raise ValueError("Invalid managed Chrome client identity")
    certificate = base64.b64encode(server_ca_der).decode("ascii")
    selection = {
        "pattern": f"https://{BROWSER_HOST}",
        "filter": {"ISSUER": {"CN": client_issuer}, "SUBJECT": {"CN": client_subject}},
    }
    return {
        "ProxySettings": {
            "ProxyMode": "pac_script",
            "ProxyPacUrl": browser_pac_data_url(proxy_port),
            "ProxyPacMandatory": True,
        },
        "CACertificatesWithConstraints": [
            {
                "certificate": certificate,
                "constraints": {"permitted_dns_names": [BROWSER_HOST]},
            }
        ],
        "AutoSelectCertificateForUrls": [json.dumps(selection, separators=(",", ":"))],
    }
