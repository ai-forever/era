"""Offline Python 3.12 installation of the bundled wheel and a fresh Era memory.

One distribution serves Windows x64, macOS on Apple Silicon and Linux x86-64
(including Cloud.ru ML Space and a Linux guest on an Intel Mac).
"""

import argparse
import json
import os
import platform
import sys

from .host import check_host
from .integrity import verify
from .offline import install_fresh, new_external
from .preflight import check
from .version import ROOT, VERSION


def main():
    sys.dont_write_bytecode = True
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--check", action="store_true", help="Only verify this host, the interpreter, the bundle and (on Linux) --data-root storage")
    parser.add_argument("--venv")
    parser.add_argument("--data-root")
    parser.add_argument("--namespace")
    parser.add_argument("--backend", choices=("codex", "openrouter", "openai-compatible"), default="codex")
    parser.add_argument("--fa-model")
    parser.add_argument("--worker-model")
    parser.add_argument("--verifier-model")
    parser.add_argument("--verifier-effort")
    parser.add_argument("--base-url")
    parser.add_argument("--api-key-env")
    proxy = parser.add_mutually_exclusive_group()
    proxy.add_argument("--proxy-url", help="Explicit HTTP(S) proxy for the HTTP model backend")
    proxy.add_argument("--proxy-env", help="Environment variable containing the HTTP(S) proxy URL")
    proxy.add_argument("--no-proxy", action="store_true", help="Explicitly use a direct model connection")
    parser.add_argument("--codex-use-existing-login", action="store_true", help="Reuse Codex's existing local login for FA only; do not copy credentials")
    parser.add_argument("--context-tokens", type=int, default=262144)
    parser.add_argument("--max-output-tokens", type=int, default=8192)
    args = parser.parse_args()
    if not args.check:
        missing = [flag for flag in ("venv", "data_root", "namespace") if not getattr(args, flag)]
        if missing:
            parser.error("the following arguments are required: " + ", ".join("--" + flag.replace("_", "-") for flag in missing))
    try:
        route = check_host()
    except ValueError as error:
        parser.error(str(error))
    bundle = ROOT
    verify(bundle, host=route)
    storage = None
    if route == "linux-x86_64" and args.data_root:
        # Predates the move of `core` memory to Postgres (see docs/ru/postgres-migration.md):
        # originally for SQLite WAL and the single-writer file lock, both removed. Other
        # local files still live under the data root, so the check is kept pending review.
        try:
            _, storage = check(args.data_root)
        except (ValueError, OSError) as exc:
            parser.error(str(exc))
    if args.check:
        print(
            json.dumps(
                {
                    "status": "host_supported",
                    "platform": route,
                    "python": platform.python_version(),
                    "bundle": "verified",
                    "data_root_filesystem": storage,
                    "version": VERSION,
                },
                ensure_ascii=True,
            )
        )
        return
    venv = new_external(args.venv, bundle)
    data = new_external(args.data_root, bundle)
    if venv == data or venv.is_relative_to(data) or data.is_relative_to(venv):
        parser.error("venv and memory root must be separate directories")
    if args.backend != "codex" and (not args.fa_model or not args.worker_model):
        parser.error("Select both --fa-model and --worker-model for this backend")
    if args.codex_use_existing_login and args.backend != "codex":
        parser.error("--codex-use-existing-login requires --backend codex")
    os.umask(0o077)
    python = install_fresh(bundle, venv, data, args)
    print(
        json.dumps(
            {
                "status": "installed",
                "platform": route,
                "python": str(python),
                "config": str(data / "owner-session.json"),
                "initial_artifacts": 0,
                "version": VERSION,
            },
            ensure_ascii=True,
        )
    )
