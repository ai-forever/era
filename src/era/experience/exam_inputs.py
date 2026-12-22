"""Input consistency for paired exams, shared across the two executors only."""

from collections.abc import Iterable
from ctypes import CDLL
from types import ModuleType
from contextvars import ContextVar
from collections.abc import Callable
from typing import TypeVar
from contextlib import ExitStack
from functools import lru_cache
import hashlib
import json
import os
from pathlib import Path
import re
import sys

from ..foundation import config


_active: ContextVar["ExamInputs | None"] = ContextVar("era_exam_inputs", default=None)
_Result = TypeVar("_Result")


@lru_cache(maxsize=1)
def _windows_journal_api() -> tuple[ModuleType, ModuleType, CDLL]:
    import ctypes as c
    from ctypes import wintypes as w

    if sys.platform != "win32":
        raise OSError("unavailable_exam_file_journal")
    k = c.WinDLL("kernel32", use_last_error=True)
    k.CreateFileW.argtypes = [w.LPCWSTR, w.DWORD, w.DWORD, c.c_void_p, w.DWORD, w.DWORD, w.HANDLE]
    k.CreateFileW.restype = w.HANDLE
    k.CloseHandle.argtypes = [w.HANDLE]
    k.DeviceIoControl.argtypes = [w.HANDLE, w.DWORD, c.c_void_p, w.DWORD, c.c_void_p, w.DWORD, c.POINTER(w.DWORD), c.c_void_p]
    return c, w, k


def _journal_version(name: str | Path) -> tuple[int, bytes]:
    c, w, k = _windows_journal_api()
    # The per-file USN can coalesce writes until a writer closes. Require a
    # reader-only share here so an outstanding writer cannot hide its changes.
    h = k.CreateFileW(str(name), 0x80000000, 1, None, 3, 0, None)
    if h == c.c_void_p(-1).value:
        raise c.WinError(c.get_last_error())
    try:
        data = c.create_string_buffer(4096)
        used = w.DWORD()
        if not k.DeviceIoControl(h, 0x900EB, None, 0, data, len(data), c.byref(used), None):
            raise c.WinError(c.get_last_error())
        # USN_RECORD_V2/V3 prefix contains the file ID, parent ID, and USN.
        major = int.from_bytes(data.raw[4:6], "little")
        end = {2: 32, 3: 48}.get(major)
        if end is None or used.value < end:
            raise OSError("unavailable_exam_file_journal")
        return (major, data.raw[8:end])
    finally:
        k.CloseHandle(h)


def _watch_declared_files(names: Iterable[str], stack: ExitStack) -> Callable[[], bool]:
    """Return a stability check, or raise if this filesystem cannot supply one."""
    paths = [Path(name) for name in names]
    parents = sorted({parent for path in paths for parent in path.parents}, key=lambda p: len(p.parts))
    # Bind the directory chain as well as the leaf. An opaque executor can
    # otherwise see a different tree while the monitored inode stays untouched.
    # Hosts using aliases can declare canonical paths or certify a snapshot.
    if any(path.resolve(strict=True) != path for path in paths):
        raise OSError("noncanonical_exam_input_path")
    if sys.platform == "win32":
        c, _, k = _windows_journal_api()
        # Pin the containing directory. Regular Windows renames also refuse
        # to move ancestors with an open descendant denying delete sharing.
        for parent in {path.parent for path in paths}:
            # FILE_READ_ATTRIBUTES, SHARE_READ|SHARE_WRITE, BACKUP_SEMANTICS.
            h = k.CreateFileW(str(parent), 0x80, 3, None, 3, 0x02000000, None)
            if h == c.c_void_p(-1).value:
                raise c.WinError(c.get_last_error())
            stack.callback(k.CloseHandle, h)
        journal = {name: _journal_version(name) for name in paths}
        return lambda: all(_journal_version(name) == version for name, version in journal.items())

    def stamps() -> list[tuple[int, int, int, int, int]]:
        versions = []
        for path in paths:
            s = path.stat()
            versions.append((s.st_dev, s.st_ino, s.st_size, s.st_mtime_ns, s.st_ctime_ns))
        return versions

    if sys.platform == "linux":
        import ctypes as c

        libc = c.CDLL(None, use_errno=True)
        fd = libc.inotify_init1(os.O_CLOEXEC | os.O_NONBLOCK)
        if fd < 0:
            raise OSError(c.get_errno(), "inotify_init1")
        stack.callback(os.close, fd)
        for path in parents + paths:
            # MODIFY, ATTRIB, DELETE_SELF and MOVE_SELF. Reads never invalidate
            # the exam. For ancestors only observe removal and relocation.
            mask = 0x0C00 if path in parents else 0x0C06
            if libc.inotify_add_watch(fd, os.fsencode(path), mask) < 0:
                raise OSError(c.get_errno(), "inotify_add_watch")
        initial = stamps()

        def unchanged() -> bool:
            try:
                os.read(fd, 65536)
            except BlockingIOError:
                return stamps() == initial
            return False  # Includes overflow and watch invalidation.

        return unchanged
    import select

    if hasattr(select, "kqueue"):
        queue = select.kqueue()
        stack.callback(queue.close)
        relocations = select.KQ_NOTE_DELETE | select.KQ_NOTE_RENAME | select.KQ_NOTE_REVOKE
        changes = []
        for path in parents + paths:
            flags = relocations
            if path not in parents:
                flags |= select.KQ_NOTE_WRITE | select.KQ_NOTE_EXTEND | select.KQ_NOTE_ATTRIB
            fd = os.open(path, getattr(os, "O_EVTONLY", os.O_RDONLY))
            stack.callback(os.close, fd)
            changes.append(select.kevent(fd, filter=select.KQ_FILTER_VNODE, flags=select.KQ_EV_ADD | select.KQ_EV_CLEAR, fflags=flags))
        queue.control(changes, 0, 0)
        initial = stamps()
        return lambda: not queue.control(None, 1, 0) and stamps() == initial
    raise OSError("unavailable_exam_file_watch")


def native_task() -> None:
    """Count a native task only while an exam input measurement is active."""
    exam = _active.get()
    if exam is not None:
        exam.native_tasks += 1


def call_tool(name: str, arguments: dict, implementation: Callable[..., str | dict | list[dict]]) -> str | dict | list[dict]:
    """Track the tool input revision or reuse the captured web response during a measurement."""
    exam = _active.get()
    if exam is None or name not in ("files_read", "files_list", "web_fetch"):
        return implementation(**arguments)
    if name == "web_fetch":
        url = arguments["url"]
        if url in exam.web:
            return exam.web[url]
    try:
        result = implementation(**arguments)
    except Exception:
        exam.consistent = False
        raise
    if name == "web_fetch":
        if not isinstance(result, str):
            exam.consistent = False
            raise ValueError("invalid_exam_web_response")
        exam.web[url] = result
    else:
        key = (name, arguments.get("path", ""), arguments.get("pattern", "*"))
        version = result.get("revision") if isinstance(result, dict) else None
        if not isinstance(version, str) or not version or exam.local.setdefault(key, version) != version:
            exam.consistent = False
    return result


class ExamInputs:
    def __init__(self) -> None:
        self.web: dict[str, str] = {}
        self.local: dict[tuple[str, str, str], str] = {}
        self.native_tasks = 0
        self.consistent = True
        self.opaque = False
        self.revision = config.exam_input_revision() or ""
        self.certified = bool(re.fullmatch("[a-f0-9]{64}", self.revision))
        # A host using a custom executor can declare its complete set of input files.
        self.files = self.file_versions()

    @staticmethod
    def file_versions() -> dict[str, str]:
        """Hash each explicitly declared host input file and return the digests by path."""
        names = json.loads(config.exam_input_files_json())
        if not isinstance(names, list) or not all(isinstance(n, str) and Path(n).is_absolute() for n in names):
            raise ValueError("invalid_exam_input_files")
        versions = {}
        for name in sorted(set(names)):
            path = Path(name)
            if not path.is_file():
                raise ValueError("exam_input_file_unavailable")
            with path.open("rb") as f:
                versions[name] = hashlib.file_digest(f, "sha256").hexdigest()
        return versions

    def measure(self, run: Callable[[], _Result], task_count: int) -> _Result:
        """Run a measured callback while checking declared files and the expected count of native tasks."""
        before = self.native_tasks
        token = _active.set(self)
        try:
            with ExitStack() as stack:
                stable = None
                if self.files:
                    try:
                        stable = _watch_declared_files(self.files, stack)
                    except (OSError, AttributeError):
                        pass
                self.check_host_files()
                result = run()
                self.check_host_files()
                if self.native_tasks - before != task_count:
                    self.opaque = True
                    if self.files:
                        try:
                            self.consistent &= stable() if stable is not None else self.certified
                        except OSError:
                            self.consistent = False
        finally:
            _active.reset(token)
        return result

    def check_host_files(self) -> None:
        """Compare current host file digests with the versions captured at measurement startup."""
        if self.files:
            try:
                self.consistent &= self.files == self.file_versions()
            except (OSError, ValueError):
                self.consistent = False

    def valid(self) -> bool:
        """Report whether the observed native or declared inputs support a consistent measurement."""
        from . import tools_env

        if not self.consistent or self.opaque and not (self.certified or self.files):
            return False
        if self.revision != (config.exam_input_revision() or ""):
            return False
        try:
            if self.files != self.file_versions():
                return False
            for (name, path, pattern), revision in self.local.items():
                args = dict(path=path, offset=0, limit=1, revision=revision)
                if name == "files_list":
                    args["pattern"] = pattern
                result = tools_env.TOOL_IMPLS[name](**args)
                if not isinstance(result, dict) or result.get("revision") != revision:
                    return False
        except (OSError, ValueError, TypeError, IndexError):
            return False
        return True
