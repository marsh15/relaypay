"""Outbound calls share one verifying TLS context and still behave like separate httpx calls."""

import ast
import ssl
import threading
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import httpx
import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID
from relaypay.event_delivery.delivery import HTTPWebhookTransport
from relaypay.outbound_tls import outbound_tls_context
from relaypay.provider_operations.service import HTTPProviderTransport

ROOT = Path(__file__).resolve().parents[2]
SENDERS = {"post", "get", "put", "patch", "delete", "request", "stream", "Client", "AsyncClient"}


class _Receiver(HTTPServer):
    def __init__(self) -> None:
        super().__init__(("127.0.0.1", 0), _Redirect)
        self.asked: list[str] = []


class _Redirect(BaseHTTPRequestHandler):
    server: _Receiver

    def do_GET(self) -> None:
        self.server.asked.append(self.path)
        self.rfile.read(int(self.headers.get("Content-Length", 0)))
        self.send_response(302)
        self.send_header("Location", "/elsewhere")
        self.send_header("Content-Length", "0")
        self.end_headers()

    do_POST = do_GET

    def log_message(self, format: str, *args: object) -> None:
        pass


@pytest.fixture
def receiver() -> Iterator[_Receiver]:
    server = _Receiver()
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield server
    finally:
        server.shutdown()
        thread.join()
        server.server_close()


@pytest.fixture
def contexts_built(monkeypatch: pytest.MonkeyPatch) -> Iterator[list[ssl.SSLContext]]:
    """Every default TLS context made during the test, starting without a cached one."""
    built: list[ssl.SSLContext] = []
    create = ssl.create_default_context

    def record(*, cafile: str | None = None, capath: str | None = None) -> ssl.SSLContext:
        built.append(create(cafile=cafile, capath=capath))
        return built[-1]

    monkeypatch.setattr(ssl, "create_default_context", record)
    outbound_tls_context.cache_clear()
    yield built
    outbound_tls_context.cache_clear()


def test_calls_share_one_verifying_context_and_do_not_follow_redirects(
    receiver: _Receiver, contexts_built: list[ssl.SSLContext]
) -> None:
    base_url = f"http://127.0.0.1:{receiver.server_port}"
    webhooks = HTTPWebhookTransport(allowed_url=f"{base_url}/webhook")
    provider = HTTPProviderTransport(base_url=base_url)

    assert webhooks.send(url=f"{base_url}/webhook", body=b"{}", headers={}).status_code == 302
    assert webhooks.send(url=f"{base_url}/webhook", body=b"{}", headers={}).status_code == 302
    assert provider.lookup(account_id="acct", stable_key="key").status_code == 302

    assert receiver.asked == ["/webhook", "/webhook", "/v1/effects/key?account_id=acct"]
    [context] = contexts_built
    assert context is outbound_tls_context()
    assert context.verify_mode is ssl.CERT_REQUIRED
    assert context.check_hostname
    assert context.cert_store_stats()["x509_ca"] > 0


def test_a_peer_with_an_untrusted_certificate_is_refused(
    receiver: _Receiver, tmp_path: Path
) -> None:
    certificate = _self_signed_certificate(tmp_path)
    server_context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    server_context.load_cert_chain(certificate)
    receiver.socket = server_context.wrap_socket(receiver.socket, server_side=True)
    base_url = f"https://localhost:{receiver.server_port}"

    with pytest.raises(httpx.ConnectError, match="CERTIFICATE_VERIFY_FAILED"):
        HTTPProviderTransport(base_url=base_url).mutate(b"{}")
    assert receiver.asked == []

    # The same peer answers a client that trusts its certificate, so only the check refused it.
    trusting = ssl.create_default_context(cafile=str(certificate))
    assert httpx.get(base_url, verify=trusting).status_code == 302


def test_every_runtime_call_passes_the_shared_context() -> None:
    checked = 0
    missing = []
    for folder in ("packages/relaypay", "apps"):
        for path in sorted((ROOT / folder).rglob("*.py")):
            for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
                if not (
                    isinstance(node, ast.Call)
                    and isinstance(node.func, ast.Attribute)
                    and isinstance(node.func.value, ast.Name)
                    and node.func.value.id == "httpx"
                    and node.func.attr in SENDERS
                ):
                    continue
                checked += 1
                verify = [ast.unparse(word.value) for word in node.keywords if word.arg == "verify"]
                if verify != ["outbound_tls_context()"]:
                    missing.append(f"{path.relative_to(ROOT)}:{node.lineno}")
    assert checked
    assert missing == []


def _self_signed_certificate(folder: Path) -> Path:
    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "localhost")])
    now = datetime.now(UTC)
    certificate = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(minutes=1))
        .not_valid_after(now + timedelta(hours=1))
        .add_extension(x509.SubjectAlternativeName([x509.DNSName("localhost")]), critical=False)
        .sign(key, hashes.SHA256())
    )
    path = folder / "peer.pem"
    path.write_bytes(
        key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
        + certificate.public_bytes(serialization.Encoding.PEM)
    )
    return path
