"""The TLS settings that every outbound HTTP call shares."""

import ssl
from functools import cache

import httpx


@cache
def outbound_tls_context() -> ssl.SSLContext:
    """httpx's default context, certificate checks included, built once per process.

    Without it, each ``httpx.post`` or ``httpx.get`` parses the whole CA bundle again, even for a
    plain http URL, and that costs more than the request. Only these settings are shared: every call
    still opens its own connection, so nothing is sent on a stale one. It is built on first use, so
    ``SSL_CERT_FILE`` and ``SSL_CERT_DIR`` count, but a CA bundle replaced later needs a restart.
    """
    return httpx.create_ssl_context()
