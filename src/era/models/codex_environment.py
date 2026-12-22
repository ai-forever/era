"""Environment for native Codex clients; authentication belongs to the selected home."""

import os
from pathlib import Path
from typing import Literal
from .model_environment import model_environment


_SYSTEM = (
    "PATH",
    "PATHEXT",
    "SYSTEMROOT",
    "WINDIR",
    "COMSPEC",
    "PROGRAMFILES",
    "PROGRAMFILES(X86)",
    "PROGRAMW6432",
    "PROGRAMDATA",
    "HOME",
    "USERPROFILE",
    "HOMEDRIVE",
    "HOMEPATH",
    "APPDATA",
    "LOCALAPPDATA",
    "USER",
    "USERNAME",
    "LOGNAME",
    "TEMP",
    "TMP",
    "TMPDIR",
    "XDG_CONFIG_HOME",
    "XDG_DATA_HOME",
    "XDG_CACHE_HOME",
    "XDG_RUNTIME_DIR",
    "DBUS_SESSION_BUS_ADDRESS",
    "LANG",
    "LANGUAGE",
    "LC_ALL",
    "LC_CTYPE",
    "LC_MESSAGES",
    "TZ",
)
_NETWORK = (
    "HTTPS_PROXY",
    "HTTP_PROXY",
    "ALL_PROXY",
    "NO_PROXY",
    "https_proxy",
    "http_proxy",
    "all_proxy",
    "no_proxy",
    "SSL_CERT_FILE",
    "SSL_CERT_DIR",
    "NODE_EXTRA_CA_CERTS",
)
_TERMINAL = ("SHELL", "TERM", "COLORTERM", "TERM_PROGRAM")
_ROLE = {
    "fa": (),
    "worker": _TERMINAL,
    "login": (*_TERMINAL, "BROWSER", "DISPLAY", "WAYLAND_DISPLAY", "XAUTHORITY"),
}


def codex_environment(
    home: Path,
    role: Literal["fa", "worker", "login"],
    *,
    private_key_env: str | None = None,
) -> dict[str, str]:
    """Build a fresh child environment for this launch and Codex profile.

    The worker and its login never receive the owner's configured model key,
    even if its variable name coincides with a normally supported setting.
    """
    names = set((*_SYSTEM, *_NETWORK, *_ROLE[role]))
    if os.name == "nt":
        names = {name.upper() for name in names}
        private_key_env = private_key_env.upper() if private_key_env else None
    if private_key_env:
        names.discard(private_key_env)
    environment = model_environment()
    child = {name: value for name in names if (value := environment.get(name)) is not None}
    child["CODEX_HOME"] = str(home)
    return child
