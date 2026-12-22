# Choose the platform and storage

Use PostgreSQL 16. These are installation targets. Until the same ZIP has a native install, doctor, SDK and restart record for the target, treat it as experimental. ML Space remains experimental until persistent storage survives restart and recovery has been rehearsed.

One distribution serves every supported host. The `dependencies/` directory (produced by the build step) holds the Windows, macOS and Linux wheels; `install.py` detects the host, verifies the package and lets pip pick the matching wheels offline. A platform-only build (`--platform windows-x64|macos-arm64|linux-x86_64`) holds the wheels of that platform alone and installs only there. Run `install.py --check` first to see the detected route without creating anything. The full Russian guide is [`docs/ru/INSTALL.md`](../ru/INSTALL.md) in the distribution.

| Environment | Installation route |
|---|---|
| Windows x64 | CPython 3.12 x64. Run `py -3.12 -B install.py ...` from PowerShell and keep its environment and memory in separate directories outside the distribution. |
| Apple Silicon | macOS 11 or later, a local disk and native CPython 3.12 arm64. Verify the interpreter with `python3.12 -c "import platform; print(platform.machine())"`. An Apple Silicon interpreter should print `arm64`. |
| Intel Mac | Copy the whole distribution into an x86-64 Linux guest with CPython 3.12, venv, ensurepip and glibc 2.34 or later, and follow the Linux route. Run Codex in that same guest and keep the active memory on its local disk. |
| Linux x86-64 | CPython 3.12 with venv and ensurepip, glibc 2.34 or later. The installer rejects a memory directory on NFS, CIFS or an unknown filesystem. |
| ML Space | In a JupyterLab terminal, select Linux x86-64 and CPython 3.12. Use a persistent local filesystem for the local journal and key files. The `core` memory runs on Postgres, so the active memory directory does not need SQLite WAL support. Run `python3.12 -B mlspace_preflight.py --data-root <path-to-new-memory>` before installation. |

Use the [setup guide](../../skills/era/references/setup.en.md) to create the environment, configure the models and run the first task. On POSIX, the executable paths are `<venv>/bin/python` and `<venv>/bin/era-terminal`; on Windows they are `<venv>\Scripts\python.exe` and `<venv>\Scripts\era-terminal.exe`. The package installs bundled dependencies offline. Model calls require access to the chosen provider. An integration using Codex also needs an installed Codex CLI and its chosen login.

On Apple Silicon, choose the arm64 interpreter if Terminal currently reports `x86_64`. On an Intel Mac, the Linux route uses the pinned Linux wheels. Inside the guest check `uname -m` and `python3.12 -c "import platform; print(platform.libc_ver())"`.

On ML Space, a directory in `/tmp` is suitable for a disposable trial. An overlay or tmpfs can disappear when the environment is replaced. Save the original absolute path and keep the virtual environment separate from the memory. To preserve the memory, close active sessions and use the distribution's backup program to export to durable storage. Restore to a new destination and run the installed owner's offline check. Inspect the ML Space section of [`docs/ru/INSTALL.md`](../ru/INSTALL.md) before using its backup and restore commands. The backup program runs on any Linux x86-64 host.

```text
python3.12 -I -B mlspace_backup.py backup --data-root <memory> --archive <backup>
python3.12 -I -B mlspace_backup.py restore --data-root <restored-memory> --archive <backup>
<venv>/bin/era-terminal doctor --offline --config <restored-owner-session.json>
```
