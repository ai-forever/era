"""Which hosts and interpreters the bundled wheels support."""

from importlib.util import find_spec
import os
import platform
import re
import sys


def host_platform():
    """Return the supported installation route of the running interpreter."""
    machine = platform.machine().lower()
    if sys.platform == "win32":
        if machine not in {"amd64", "x86_64"}:
            raise ValueError("Use 64-bit CPython 3.12 for Windows x64 (AMD64).")
        return "windows-x64"
    if sys.platform == "darwin":
        if machine != "arm64":
            raise ValueError("Use a native arm64 Python on Apple Silicon. On an Intel Mac install this distribution inside an x86_64 Linux VM.")
        release = platform.mac_ver()[0].partition(".")[0]
        if not release.isdecimal() or int(release) < 11:
            raise ValueError("These offline wheels require macOS 11 or newer.")
        return "macos-arm64"
    if sys.platform == "linux":
        if machine != "x86_64":
            raise ValueError("Use Linux x86_64. Other Linux architectures have no bundled wheels.")
        try:
            glibc = os.confstr("CS_GNU_LIBC_VERSION") or ""
        except (ValueError, OSError):
            glibc = ""
        version = re.fullmatch(r"glibc (\d+)\.(\d+)(?:\.\d+)?", glibc)
        if not version or tuple(map(int, version.groups())) < (2, 34):
            raise ValueError("Use a Linux image with glibc 2.34 or newer for the bundled wheels.")
        return "linux-x86_64"
    raise ValueError("Supported hosts: Windows x64, macOS 11+ on Apple Silicon, Linux x86_64 with glibc 2.34+.")


def check_host():
    route = host_platform()
    if sys.implementation.name != "cpython" or sys.version_info[:2] != (3, 12):
        raise ValueError("Use CPython 3.12 for the bundled wheels.")
    if not find_spec("venv") or not find_spec("ensurepip"):
        raise ValueError("Install CPython 3.12 with the venv and ensurepip modules.")
    return route
