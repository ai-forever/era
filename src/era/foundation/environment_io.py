"""Pinned public HTTP reads and handle-relative atomic output publication.

No proxy environment is used. Output roots are directory capabilities, not
resolve/check/open pathname sequences. Unsupported platforms fail closed.
"""

from __future__ import annotations
from collections.abc import Buffer, Callable
from types import ModuleType
import ctypes

from contextlib import ExitStack
import http.client
import io
import ipaddress
import os
import sys
from pathlib import Path
import queue
import re
import socket
import ssl
import stat
import threading
import time
from urllib.parse import quote, urljoin, urlsplit
import uuid


def _remaining(deadline: float) -> float:
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise TimeoutError("environment_http_deadline")
    return remaining


def _public_ip(value: str) -> ipaddress.IPv4Address | ipaddress.IPv6Address:
    address = ipaddress.ip_address(value)
    if (
        not address.is_global
        or address.is_multicast
        or getattr(address, "ipv4_mapped", None)
        or getattr(address, "sixtofour", None)
        or getattr(address, "teredo", None)
    ):
        raise PermissionError("environment_nonpublic_address")
    return address


def _resolve(host: str, port: int, deadline: float) -> list[tuple[int, str]]:
    # libc's resolver has no per-call deadline. An abandoned daemon only resolves
    # names: it cannot open a connection or publish a delayed response.
    result: queue.Queue[list | Exception] = queue.Queue(maxsize=1)

    def resolve() -> None:
        try:
            result.put(socket.getaddrinfo(host, port, type=socket.SOCK_STREAM))
        except Exception as exc:
            result.put(exc)

    threading.Thread(target=resolve, daemon=True, name="era-http-resolve").start()
    try:
        value = result.get(timeout=_remaining(deadline))
    except queue.Empty:
        raise TimeoutError("environment_dns_deadline") from None
    _remaining(deadline)
    if isinstance(value, Exception):
        raise PermissionError("environment_dns_failed") from None
    addresses = []
    for family, kind, protocol, _, endpoint in value:
        if family not in (socket.AF_INET, socket.AF_INET6) or kind != socket.SOCK_STREAM:
            raise PermissionError("environment_address_family")
        address = _public_ip(endpoint[0])
        item = (family, str(address))
        if item not in addresses:
            addresses.append(item)
    if not addresses:
        raise PermissionError("environment_empty_dns")
    return addresses


def _url(value: str) -> tuple[str, str, int, str, str]:
    if not isinstance(value, str) or any(ord(c) < 33 or ord(c) == 127 for c in value) or "\\" in value:
        raise ValueError("environment_invalid_url")
    parsed = urlsplit(value)
    if parsed.scheme not in ("http", "https") or not parsed.hostname or parsed.username is not None or parsed.password is not None:
        raise ValueError("environment_http_url_required")
    host = parsed.hostname.encode("idna").decode("ascii")
    if "%" in host:
        raise ValueError("environment_scoped_address_forbidden")
    port = parsed.port or (443 if parsed.scheme == "https" else 80)
    if not 1 <= port <= 65535:
        raise ValueError("environment_invalid_port")
    target = quote(parsed.path or "/", safe="/%:@!$&'()*+,;=-._~")
    if parsed.query:
        target += "?" + quote(parsed.query, safe="/%?:@!$&'()*+,;=-._~")
    authority = "[" + host + "]" if ":" in host else host
    if port != (443 if parsed.scheme == "https" else 80):
        authority += ":" + str(port)
    return parsed.scheme, host, port, target, authority


class _DeadlineReader(io.RawIOBase):
    def __init__(self, connection: _DeadlineSocket) -> None:
        self.connection = connection

    def readable(self) -> bool:
        return True

    def readinto(self, buffer: Buffer) -> int:
        self.connection.sock.settimeout(_remaining(self.connection.deadline))
        size = self.connection.sock.recv_into(buffer)
        _remaining(self.connection.deadline)
        return size

    def close(self) -> None:
        if not self.closed:
            super().close()
            self.connection._readers -= 1
            if self.connection._closing and not self.connection._readers:
                self.connection.sock.close()


class _DeadlineSocket:
    def __init__(self, sock: socket.socket, deadline: float) -> None:
        self.sock, self.deadline = sock, deadline
        self._readers, self._closing = 0, False

    def sendall(self, data: bytes | bytearray | memoryview) -> None:
        self.sock.settimeout(_remaining(self.deadline))
        self.sock.sendall(data)
        _remaining(self.deadline)

    def makefile(self, mode: str, buffering: int | None = None) -> io.BufferedReader:
        if mode != "rb":
            raise ValueError("environment_read_only_http")
        self._readers += 1
        return io.BufferedReader(_DeadlineReader(self))

    def close(self) -> None:
        self._closing = True
        if not self._readers:
            self.sock.close()


def _connect(host: str, port: int, addresses: list[tuple[int, str]], tls: bool, deadline: float) -> _DeadlineSocket:
    # Connect exactly once to a validated numeric address. HTTP/TLS never resolve
    # the hostname again; SNI and certificate verification retain the hostname.
    family, address = addresses[0]
    raw = socket.socket(family, socket.SOCK_STREAM)
    try:
        raw.settimeout(_remaining(deadline))
        endpoint = (address, port) if family == socket.AF_INET else (address, port, 0, 0)
        raw.connect(endpoint)
        if ipaddress.ip_address(raw.getpeername()[0]) != ipaddress.ip_address(address):
            raise PermissionError("environment_peer_mismatch")
        if tls:
            context = ssl.create_default_context()
            raw.settimeout(_remaining(deadline))
            raw = context.wrap_socket(raw, server_hostname=host)
        _remaining(deadline)
        return _DeadlineSocket(raw, deadline)
    except BaseException:
        raw.close()
        raise


def fetch_public(
    url: str, *, timeout: float = 45.0, max_bytes: int = 2_000_000, include_media_type: bool = False
) -> tuple[bytes, str] | tuple[bytes, str, str]:
    """Return (bounded body, charset). One overall deadline across all redirects."""
    if not 0 < timeout <= 45 or type(max_bytes) is not int or max_bytes < 1:
        raise ValueError("environment_invalid_fetch_limits")
    deadline = time.monotonic() + timeout
    for _ in range(6):
        scheme, host, port, target, authority = _url(url)
        addresses = _resolve(host, port, deadline)
        connection = http.client.HTTPConnection(host, port)
        try:
            connection.sock = _connect(host, port, addresses, scheme == "https", deadline)
            connection.request("GET", target, headers={"Host": authority, "User-Agent": "EraMVP/1.0", "Accept-Encoding": "identity", "Connection": "close"})
            response = connection.getresponse()
            with response:
                _remaining(deadline)
                if response.status in (301, 302, 303, 307, 308):
                    location = response.getheader("Location")
                    if not location:
                        raise ValueError("environment_empty_redirect")
                    url = urljoin(url, location)
                    continue  # next target is validated before ANY next socket
                if not 200 <= response.status < 300:
                    raise ValueError("environment_http_status_" + str(response.status))
                if response.getheader("Content-Encoding", "identity").lower() != "identity":
                    raise ValueError("environment_encoded_response_not_supported")
                body = bytearray()
                while len(body) < max_bytes:
                    _remaining(deadline)
                    chunk = response.read1(min(65536, max_bytes - len(body)))
                    if not chunk:
                        break
                    body.extend(chunk)
                _remaining(deadline)
                result = (bytes(body), response.headers.get_content_charset() or "utf-8")
                return (*result, response.headers.get_content_type()) if include_media_type else result
        finally:
            connection.close()
    raise ValueError("environment_redirect_limit")


def _component_name(name: str, *, allow_hidden: bool = False) -> str:
    if (
        not isinstance(name, str)
        or not name
        or (name.startswith(".") and not allow_hidden)
        or name[-1] in ". "
        or any(ord(c) < 32 or c in '/\\:<>"|?*' for c in name)
        or re.fullmatch(r"(?i)(con|prn|aux|nul|com[0-9¹²³]|lpt[0-9¹²³])(?:\..*)?", name)
    ):
        raise ValueError("invalid_output_filename")
    return name


def output_name(name: str) -> str:
    """Portable single filename: no traversal, Windows devices, ADS or aliases."""
    return _component_name(name)


def _root_parts(root: str | Path) -> Path:
    root = Path(root)
    if not root.is_absolute() or ".." in root.parts:
        raise ValueError("output_root_must_be_absolute")
    if os.name == "nt" and not re.fullmatch(r"[A-Za-z]:\\", root.anchor):
        raise PermissionError("output_root_requires_local_drive")
    for part in root.parts[1:]:
        _component_name(part, allow_hidden=True)
    return root


def _posix_root(stack: ExitStack, root: Path, subdirectory: str | None, *, create: bool = True) -> int:
    if sys.platform == "win32":
        raise NotImplementedError("POSIX output requires a POSIX host")
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC
    directory = os.open(root.anchor, flags)
    stack.callback(os.close, directory)
    for part in (*root.parts[1:], *((subdirectory,) if subdirectory else ())):
        try:
            child = os.open(part, flags, dir_fd=directory)
        except FileNotFoundError:
            if not create:
                raise
            try:
                os.mkdir(part, 0o700, dir_fd=directory)
            except FileExistsError:
                pass
            child = os.open(part, flags, dir_fd=directory)
        stack.callback(os.close, child)
        directory = child
    return directory


def _posix_same_root(root: Path, subdirectory: str | None, expected: int) -> None:
    try:
        with ExitStack() as stack:
            current = _posix_root(stack, root, subdirectory, create=False)
            a, b = os.fstat(current), os.fstat(expected)
            if (a.st_dev, a.st_ino) != (b.st_dev, b.st_ino):
                raise PermissionError("output_root_identity_changed")
    except OSError:
        raise PermissionError("output_root_identity_changed") from None


def _posix_publish(directory: int, temporary: str, name: str) -> None:
    os.replace(temporary, name, src_dir_fd=directory, dst_dir_fd=directory)
    os.fsync(directory)


def _posix_write(root: Path, name: str, body: bytes, subdirectory: str | None) -> None:
    if sys.platform == "win32":
        raise NotImplementedError("POSIX output requires a POSIX host")
    with ExitStack() as stack:
        directory = _posix_root(stack, root, subdirectory)
        try:
            existing = os.stat(name, dir_fd=directory, follow_symlinks=False)
        except FileNotFoundError:
            existing = None
        if existing and (not stat.S_ISREG(existing.st_mode) or existing.st_nlink != 1):
            raise PermissionError("output_target_must_be_unlinked_regular_file")
        temporary = ".era-output-" + uuid.uuid4().hex
        fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600, dir_fd=directory)
        try:
            with os.fdopen(fd, "wb") as stream:
                stream.write(body)
                stream.flush()
                os.fsync(stream.fileno())
            _posix_same_root(root, subdirectory, directory)
            _posix_publish(directory, temporary, name)
            # Retain bytes in the selected directory if it was renamed, but do
            # not return a stale textual path as a successfully published output.
            _posix_same_root(root, subdirectory, directory)
        finally:
            try:
                os.unlink(temporary, dir_fd=directory)
            except FileNotFoundError:
                pass


_WindowsAPI = tuple[
    ModuleType,
    ModuleType,
    ctypes.CDLL,
    ctypes.CDLL,
    type[ctypes.Structure],
    type[ctypes.Structure],
    Callable[[int], None],
    Callable[..., ctypes.c_void_p],
]


def _windows_api() -> _WindowsAPI:
    if sys.platform != "win32":
        raise NotImplementedError("Windows output requires Windows")

    import ctypes as c
    from ctypes import wintypes as w

    class Unicode(c.Structure):
        _fields_ = [("length", w.USHORT), ("maximum", w.USHORT), ("buffer", w.LPWSTR)]

    class Attributes(c.Structure):
        _fields_ = [
            ("length", w.ULONG),
            ("root", w.HANDLE),
            ("name", c.POINTER(Unicode)),
            ("attributes", w.ULONG),
            ("security", c.c_void_p),
            ("quality", c.c_void_p),
        ]

    class Status(c.Structure):
        _fields_ = [("status", c.c_void_p), ("information", c.c_size_t)]

    class Tag(c.Structure):
        _fields_ = [("attributes", w.DWORD), ("tag", w.DWORD)]

    class Rename(c.Structure):
        _fields_ = [("replace", w.BOOLEAN), ("root", w.HANDLE), ("length", w.ULONG), ("name", w.WCHAR * 1)]

    n = c.WinDLL("ntdll", use_last_error=True)
    k = c.WinDLL("kernel32", use_last_error=True)
    n.NtCreateFile.argtypes = [
        c.POINTER(w.HANDLE),
        w.ULONG,
        c.POINTER(Attributes),
        c.POINTER(Status),
        c.c_void_p,
        w.ULONG,
        w.ULONG,
        w.ULONG,
        w.ULONG,
        c.c_void_p,
        w.ULONG,
    ]
    n.NtCreateFile.restype = c.c_long
    n.NtSetInformationFile.argtypes = [w.HANDLE, c.POINTER(Status), c.c_void_p, w.ULONG, w.ULONG]
    n.NtSetInformationFile.restype = c.c_long
    n.RtlNtStatusToDosError.argtypes = [c.c_long]
    n.RtlNtStatusToDosError.restype = w.ULONG
    k.CloseHandle.argtypes = [w.HANDLE]
    k.GetFileInformationByHandleEx.argtypes = [w.HANDLE, c.c_int, c.c_void_p, w.DWORD]
    k.WriteFile.argtypes = [w.HANDLE, c.c_void_p, w.DWORD, c.POINTER(w.DWORD), c.c_void_p]
    k.FlushFileBuffers.argtypes = [w.HANDLE]

    def check(status: int) -> None:
        if status < 0:
            raise c.WinError(n.RtlNtStatusToDosError(status))

    def opened(parent: ctypes.c_void_p | None, name: str, directory: bool = False, create: bool = False, writable: bool = False) -> ctypes.c_void_p:
        text = c.create_unicode_buffer(name)
        raw_len = len(name.encode("utf-16-le"))
        unicode = Unicode(raw_len, raw_len + 2, c.cast(text, w.LPWSTR))
        # OBJ_DONT_REPARSE + FILE_OPEN_REPARSE_POINT: do not follow junctions,
        # symbolic links or any other reparse tags during relative opens.
        attributes = Attributes(
            c.sizeof(Attributes), parent.value if parent is not None else None, c.pointer(unicode), 0x1040 if parent is not None else 0x40, None, None
        )
        handle, status = w.HANDLE(), Status()
        access = 0x100080 | (0x21 if directory else 0) | (0x10002 if writable else 0)
        disposition = (3 if directory else 2) if create else 1  # OPEN_IF / CREATE / OPEN
        check(
            n.NtCreateFile(
                c.byref(handle), access, c.byref(attributes), c.byref(status), None, 0x80, 3, disposition, 0x200020 | (1 if directory else 0x40), None, 0
            )
        )
        tag = Tag()
        if not k.GetFileInformationByHandleEx(handle, 9, c.byref(tag), c.sizeof(tag)):
            k.CloseHandle(handle)
            raise c.WinError(c.get_last_error())
        if tag.attributes & 0x400:
            k.CloseHandle(handle)
            raise PermissionError("output_reparse_point_forbidden")
        return handle

    return c, w, n, k, Status, Rename, check, opened


def _windows_publish(api: _WindowsAPI, directory: ctypes.c_void_p, handle: ctypes.c_void_p, name: str) -> None:
    c, w, n, k, Status, Rename, check, _ = api
    encoded = name.encode("utf-16-le")
    size = max(c.sizeof(Rename), Rename.name.offset + len(encoded))
    buffer = c.create_string_buffer(size)
    rename = Rename.from_buffer(buffer)
    rename.replace, rename.root, rename.length = True, directory.value, len(encoded)
    c.memmove(c.addressof(buffer) + Rename.name.offset, encoded, len(encoded))
    # Another writer can still hold the just-published target. Retry only the
    # atomic rename on the same validated handles. Persistent denials surface.
    import time

    for delay in (0, 0.002, 0.004, 0.008, 0.016, 0.032, 0.064, 0.128):
        if delay:
            time.sleep(delay)
        status = n.NtSetInformationFile(handle, c.byref(Status()), buffer, size, 10)
        if status >= 0 or (status & 0xFFFFFFFF) not in (0xC0000022, 0xC0000043):
            break
    check(status)


def _windows_write(root: Path, name: str, body: bytes, subdirectory: str | None) -> None:
    api = _windows_api()
    c, w, n, k, Status, Rename, check, opened = api
    with ExitStack() as stack:
        # Hold every ancestor without FILE_SHARE_DELETE. Windows cannot rename
        # or replace those directories while the operation is in progress.
        directory = opened(None, "\\??\\" + root.anchor, directory=True)
        stack.callback(k.CloseHandle, directory)
        for part in (*root.parts[1:], *((subdirectory,) if subdirectory else ())):
            try:
                child = opened(directory, part, directory=True)
            except FileNotFoundError:
                child = opened(directory, part, directory=True, create=True)
            directory = child
            stack.callback(k.CloseHandle, directory)
        try:
            target = opened(directory, name)
        except FileNotFoundError:
            target = None
        if target:
            k.CloseHandle(target)  # rename replaces a name; never follows it
        handle = opened(directory, ".era-output-" + uuid.uuid4().hex, create=True, writable=True)
        published = False
        try:
            for offset in range(0, len(body), 1024 * 1024):
                chunk = body[offset : offset + 1024 * 1024]
                count = w.DWORD()
                buffer = c.create_string_buffer(chunk)
                if not k.WriteFile(handle, buffer, len(chunk), c.byref(count), None) or count.value != len(chunk):
                    raise c.WinError(c.get_last_error())
            if not k.FlushFileBuffers(handle):
                raise c.WinError(c.get_last_error())
            _windows_publish(api, directory, handle, name)
            published = True
        finally:
            if not published:
                delete = w.BOOLEAN(True)
                # Delete only the exclusive temporary handle, never a pathname.
                n.NtSetInformationFile(handle, c.byref(Status()), c.byref(delete), c.sizeof(delete), 13)
            k.CloseHandle(handle)


def atomic_output(root: str | Path, name: str, body: bytes, *, subdirectory: str | None = None) -> Path:
    """Publish bytes atomically under a pinned, link-free directory hierarchy.

    POSIX directory descriptors retain the selected directory identity even if
    an ancestor is renamed; the replacement path is never followed. Windows
    ancestor handles additionally deny renames until publication completes.
    """
    root, name = _root_parts(root), output_name(name)
    if not isinstance(body, bytes):
        raise TypeError("output_body_must_be_bytes")
    if subdirectory is not None:
        output_name(subdirectory)
    if os.name == "nt":
        _windows_write(root, name, body, subdirectory)
    elif os.name == "posix" and hasattr(os, "O_NOFOLLOW") and os.open in os.supports_dir_fd:
        _posix_write(root, name, body, subdirectory)
    else:
        raise PermissionError("output_platform_not_supported")
    return root / subdirectory / name if subdirectory else root / name
