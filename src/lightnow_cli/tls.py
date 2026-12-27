"""TLS trust configuration."""

import ssl

import truststore

# The CLI injects system trust after importing its command modules.
_NATIVE_SSL_CONTEXT = ssl.SSLContext


def configure_tls_trust_store() -> None:
    """Use the operating system certificate store for HTTPS verification."""
    truststore.inject_into_ssl()


def browser_profile_tls_context(*, server: bool) -> ssl.SSLContext:
    """Keep local TLS on the native implementation and use only explicit roots."""
    protocol = ssl.PROTOCOL_TLS_SERVER if server else ssl.PROTOCOL_TLS_CLIENT
    context = _NATIVE_SSL_CONTEXT(protocol)
    if context.minimum_version < ssl.TLSVersion.TLSv1_2:
        raise ValueError("Unsupported TLS configuration for the local browser profile")
    return context
