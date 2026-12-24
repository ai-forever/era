"""HTTPS client and single-owner mTLS server. Run with python -m era.hosts.network."""

import argparse
from concurrent.futures import Future
import hashlib
import http.client
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import ssl
import sys
import threading
from urllib.parse import urlsplit
from collections.abc import Sequence
from typing import TypeAlias

from ..models.model_registry import provider_context
from .network_owner import NetworkOwner, RequestError, authorize
from socket import socket


_PATH = "/v1/memory"
_MAX_BYTES = 1 << 20
_MAX_CONNECTIONS = 16
_HANDSHAKE_TIMEOUT_S = 10
_OWNER_WAIT_S = 5
LocalPath: TypeAlias = str | Path
_Request: TypeAlias = socket | tuple[bytes, socket]
_ReadKey: TypeAlias = tuple[str, tuple[str, ...], bytes]


def _encoded(value: object) -> bytes:
    return json.dumps(value, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode("utf-8")


def _parsed(data: bytes) -> object:
    def unique(pairs: list[tuple[str, object]]) -> dict[str, object]:
        obj = {}
        for key, value in pairs:
            if key in obj:
                raise ValueError("duplicate_field")
            obj[key] = value
        return obj

    return json.loads(data.decode("utf-8"), object_pairs_hook=unique)


def _tls(ca: LocalPath, cert: LocalPath, key: LocalPath, *, server: bool) -> ssl.SSLContext:
    if server:
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.verify_mode = ssl.CERT_REQUIRED
    else:
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    context.load_verify_locations(cafile=ca)
    context.load_cert_chain(certfile=cert, keyfile=key)
    return context


class _Handler(BaseHTTPRequestHandler):
    server_version = "Era"
    sys_version = ""
    server: "_Server"

    def log_message(self, fmt: str, *args: object) -> None:
        pass  # The owner retains native operation receipts. Never log client payloads.

    def do_POST(self) -> None:
        try:
            if self.path != _PATH:
                raise RequestError(404, "unknown_endpoint")
            if self.headers.get_content_type() != "application/json":
                raise RequestError(415, "application_json_required")
            sizes = self.headers.get_all("Content-Length", [])
            if self.headers.get("Transfer-Encoding") or len(sizes) != 1 or not sizes[0].isascii() or not sizes[0].isdigit():
                raise RequestError(400, "invalid_body_length")
            size = int(sizes[0])
            if not 0 < size <= _MAX_BYTES:
                raise RequestError(413, "body_size_out_of_range")
            raw = self.rfile.read(size)
            if len(raw) != size:
                raise RequestError(400, "incomplete_body")
            request = _parsed(raw)
            if not isinstance(request, dict):
                raise ValueError("request_must_be_object")
            fingerprint = hashlib.sha256(self.connection.getpeercert(binary_form=True)).hexdigest()
            result = self.server.dispatch(fingerprint, request)
            body = _encoded(result)
            if len(body) > _MAX_BYTES:
                raise RequestError(413, "response_too_large")
            status = 200
        except RequestError as exc:
            status, body = exc.status, _encoded({"error": str(exc)})
        except ValueError as exc:
            if str(exc) == "population_capacity_retire_or_revoke_agent":
                status, body = 409, _encoded({"error": str(exc)})
            elif str(exc) in {"standalone_task_identity_or_deadline_changed", "borrow_no_longer_valid"}:
                status, body = 409, _encoded({"error": str(exc)})
            else:
                status, body = 400, b'{"error":"invalid_request_or_task_state"}'
        except (KeyError, TypeError, RecursionError):
            status, body = 400, b'{"error":"invalid_request_or_task_state"}'
        except PermissionError:
            status, body = 403, b'{"error":"access_denied"}'
        except RuntimeError as exc:
            if str(exc) == "standalone_task_cancelled_or_expired":
                status, body = 410, b'{"error":"task_cancelled_or_expired"}'
            elif str(exc) == "standalone_new_task_requires_resolved_operations":
                status, body = 409, b'{"error":"owner_reconciliation_required"}'
            else:
                status, body = 503, b'{"error":"owner_operation_unavailable"}'
        except Exception as exc:
            # Log only the category: messages may contain client data or operator paths.
            print(f"era_network_operation_failed {type(exc).__name__}", file=sys.stderr, flush=True)
            status, body = 503, b'{"error":"owner_operation_unavailable"}'
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("Connection", "close")
        self.end_headers()
        self.wfile.write(body)


class _Server(ThreadingHTTPServer):
    """Handshakes run in bounded worker threads, so a silent client cannot block accept()."""

    # CPython 3.12 defaults to five pending TCP connections. A burst within
    # our existing worker limit must also fit while the listener catches up.
    request_queue_size = _MAX_CONNECTIONS
    daemon_threads = True
    context: ssl.SSLContext
    memory: NetworkOwner

    def __init__(self, address: tuple[str, int], handler: type[BaseHTTPRequestHandler]) -> None:
        super().__init__(address, handler)
        self._providers = provider_context()
        self.dispatch_lock = threading.Lock()
        self.slots = threading.BoundedSemaphore(_MAX_CONNECTIONS)
        self._queue_lock = threading.Lock()
        self._queued: dict[_ReadKey, Future[dict]] = {}

    def dispatch(self, fingerprint: str, request: dict) -> dict:
        """Serialize owner work, grouping identical queries only while queued for the lock."""
        receipt = self.memory.cached_receipt(fingerprint, request)
        if receipt is not None:
            return receipt
        if request.get("action") != "query" or request.get("namespace") != self.memory.namespace:
            if not self.dispatch_lock.acquire(timeout=_OWNER_WAIT_S):
                raise RequestError(503, "owner_busy")
            try:
                return self.memory.dispatch(fingerprint, request)
            finally:
                self.dispatch_lock.release()

        permission = "guidance" if request.get("guidance") is True else "read"
        principal = tuple(authorize(self.memory.grants_path, fingerprint, self.memory.namespace, permission))
        key = (fingerprint, principal, _encoded(request))
        with self._queue_lock:
            pending = self._queued.get(key)
            if pending is None:
                self._queued[key] = pending = Future()
                leader = True
            else:
                leader = False
        if leader:
            try:
                pending.set_result(self._read(key, request))
            except BaseException as exc:
                pending.set_exception(exc)
                raise
        # All participants share one bounded lock wait and one owner operation.
        # No worker waits for the owner while holding a connection or the queue lock.
        result = pending.result()
        if tuple(authorize(self.memory.grants_path, fingerprint, self.memory.namespace, permission)) != principal:
            raise RequestError(403, "access_denied")
        return result

    def _read(self, key: _ReadKey, request: dict) -> dict:
        try:
            acquired = self.dispatch_lock.acquire(timeout=_OWNER_WAIT_S)
        finally:
            # Seal before task, lease, fact and revocation checks. Even a
            # byte-identical later arrival must undergo its own checks.
            with self._queue_lock:
                del self._queued[key]
        if not acquired:
            raise RequestError(503, "owner_busy")
        try:
            return self.memory.dispatch(key[0], request, expected_reader=key[1])
        finally:
            self.dispatch_lock.release()

    def process_request(self, request: _Request, client_address: object) -> None:
        if not self.slots.acquire(blocking=False):
            self.shutdown_request(request)
            return
        try:
            super().process_request(request, client_address)
        except BaseException:
            self.slots.release()
            raise

    def process_request_thread(self, request: _Request, client_address: object) -> None:
        try:
            self._providers.copy().run(super().process_request_thread, request, client_address)
        finally:
            try:
                from ..storage import database as db

                db.close()
            finally:
                self.slots.release()

    def finish_request(self, request: _Request, client_address: object) -> None:
        if not isinstance(request, socket):  # A TCP server only receives stream sockets.
            raise TypeError("stream_socket_required")
        request.settimeout(_HANDSHAKE_TIMEOUT_S)
        with self.context.wrap_socket(request, server_side=True) as connection:
            _Handler(connection, client_address, self)

    def handle_error(self, request: socket | tuple[bytes, socket], client_address: object) -> None:
        # A dropped client must never turn a completed operation into a retry.
        error = sys.exc_info()[0]
        print(f"era_network_client_disconnected {error.__name__ if error else ''}".rstrip(), file=sys.stderr, flush=True)


def serve(config: LocalPath, grants: LocalPath, ca: LocalPath, cert: LocalPath, key: LocalPath, host: str = "127.0.0.1", port: int = 8443) -> None:
    """Run one authenticated memory owner until shutdown and dispose its session on exit."""
    from .standalone_session import StandaloneSession

    ctx = _tls(ca, cert, key, server=True)
    with _Server((host, port), _Handler) as server:
        server.context = ctx
        owner = StandaloneSession(config)
        try:
            server.memory = NetworkOwner(owner, grants)
            print(json.dumps({"state": "listening", "port": server.server_port}), flush=True)
            server.serve_forever()
        finally:
            owner.dispose()


def request(endpoint: str, ca: LocalPath, cert: LocalPath, key: LocalPath, payload: dict[str, object], timeout: float = 600) -> dict[str, object]:
    """Send one mTLS request. For an interrupted mutation, inspect the original operation receipt."""
    url = urlsplit(endpoint)
    if (
        url.scheme != "https"
        or not url.hostname
        or url.username is not None
        or url.password is not None
        or url.path not in ("", "/")
        or url.query
        or url.fragment
    ):
        raise ValueError("https_origin_required")
    data = _encoded(payload)
    if not 0 < len(data) <= _MAX_BYTES:
        raise ValueError("request_too_large")
    conn = http.client.HTTPSConnection(url.hostname, url.port or 443, context=_tls(ca, cert, key, server=False), timeout=timeout)
    try:
        conn.request("POST", _PATH, data, {"Content-Type": "application/json"})
        response = conn.getresponse()
        raw = response.read(_MAX_BYTES + 1)
        if len(raw) > _MAX_BYTES:
            raise ValueError("response_too_large")
        result = _parsed(raw)
        if not isinstance(result, dict):
            raise ValueError("invalid_network_response")
        if response.status != 200:
            raise RequestError(response.status, result.get("error", "request_failed"))
        return result
    finally:
        conn.close()


class NetworkClient:
    """A portable client profile. Relative TLS file paths belong to the profile directory."""

    def __init__(self, path: LocalPath) -> None:
        path = Path(path).expanduser().resolve(strict=True)
        profile = _parsed(path.read_bytes())
        fields = {"endpoint", "namespace", "ca", "cert", "key"}
        if not isinstance(profile, dict) or set(profile) != fields or any(not isinstance(profile[k], str) or not profile[k].strip() for k in fields):
            raise ValueError("invalid_network_client_profile")
        self.options = {k: str((path.parent / profile[k]).resolve(strict=True)) for k in ("ca", "cert", "key")}
        self.options["endpoint"] = profile["endpoint"]
        self.namespace = profile["namespace"]

    def request(self, payload: dict[str, object]) -> dict[str, object]:
        """Send an operation bound to the client's configured namespace."""
        if not isinstance(payload, dict) or payload.get("namespace", self.namespace) != self.namespace:
            raise ValueError("network_profile_namespace_mismatch")
        return request(
            endpoint=self.options["endpoint"],
            ca=self.options["ca"],
            cert=self.options["cert"],
            key=self.options["key"],
            payload={**payload, "namespace": self.namespace},
        )


def main(argv: Sequence[str] | None = None) -> int:
    """Run the network owner or client command selected on the command line."""
    parser = argparse.ArgumentParser(description=__doc__)
    cmds = parser.add_subparsers(dest="command", required=True)
    server = cmds.add_parser("serve")
    server.add_argument("--config", required=True)
    server.add_argument("--grants", required=True)
    server.add_argument("--host", default="127.0.0.1")
    server.add_argument("--port", type=int, default=8443)
    client = cmds.add_parser("request", help="Read one JSON request from UTF-8 stdin")
    client.add_argument("--endpoint")
    client.add_argument("--profile", help="Client JSON containing endpoint, namespace, ca, cert, key")
    client.add_argument("--request-file", help="Read request from a UTF-8 JSON file instead of stdin")
    for sub in (server, client):
        for field in ("ca", "cert", "key"):
            sub.add_argument("--" + field, required=sub is server)
    args = vars(parser.parse_args(argv))
    command = args.pop("command")
    try:
        if command == "serve":
            serve(**args)
        else:
            path = args.pop("request_file")
            profile = args.pop("profile")
            if bool(profile) and any(args.values()) or not profile and not all(args.values()):
                parser.error("use --profile or supply --endpoint, --ca, --cert and --key together")
            if path:
                with open(path, "rb") as stream:
                    raw = stream.read(_MAX_BYTES + 1)
            else:
                raw = sys.stdin.buffer.read(_MAX_BYTES + 1)
            if len(raw) > _MAX_BYTES:
                raise ValueError("request_too_large")
            payload = _parsed(raw)
            if not isinstance(payload, dict):
                raise ValueError("invalid_network_request")
            result = NetworkClient(profile).request(payload) if profile else request(payload=payload, **args)
            print(json.dumps(result, ensure_ascii=True))
    except KeyboardInterrupt:
        return 0
    except (RequestError, ValueError, OSError, RuntimeError) as exc:
        # Native exception messages may contain operator paths or model metadata.
        print(json.dumps({"error": str(exc) if isinstance(exc, RequestError) else type(exc).__name__}), file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
