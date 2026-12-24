# Install Era and configure Codex

The universal kit `era-0.1.2.1.zip` includes dependencies for Windows x64, Linux x86-64 and macOS on Apple Silicon. Single-platform archives have a `-windows-x64`, `-linux-x86_64` or `-macos-arm64` suffix.

Use Python 3.12 and a working Codex installation. `install.py --check` reports the detected platform and verifies the package without creating anything. Choose an existing project and two **new, separate** directories outside the distribution for the virtual environment and memory. Each installation starts with a new memory. A running Desktop chat keeps the worker model selected in that chat. The service model is configured in the Era owner. [Русская версия](setup.md)

New owners start in Bastion. To switch all clients together, finish open tasks, stop the owner process and run `era-terminal switch-memory-mode --config <owner-session.json-path> --memory-mode solo`. The three choices are `bastion`, `solo` and `anarchy`.

## Install the skill

From the distribution directory, run `python -B skills/era/scripts/install_skill.py --project <absolute-project-directory>`. For all projects of one user, use `--user` instead. The installer refuses to overwrite a different skill. Open the project in Codex and invoke the Era skill. On Windows, `py -3.12` can select the interpreter.

## Configure an installation

In PowerShell choose paths and model IDs available to your account.

```powershell
$eraBase = Join-Path $env:LOCALAPPDATA 'Era'
$venv = Join-Path $eraBase 'venv'
$data = Join-Path $eraBase 'research'
$eraPython = Join-Path $venv 'Scripts/python.exe'
$eraConfig = Join-Path $data 'owner-session.json'
```

For OpenRouter, set `$faModel` and `$workerModel`, then run:

```powershell
py -3.12 -B install.py --venv $venv --data-root $data --namespace research --backend openrouter --fa-model $faModel --worker-model $workerModel
```

Choose `--no-proxy` for direct access or `--proxy-env ERA_PROXY_URL` to supply a proxy address to the owner at runtime. Use environment-variable names in shared configuration. Keep keys, authenticated proxy URLs and passwords out of command history, reports and chat.

For the owner's existing Codex login, choose the Codex backend explicitly. Its service calls use the selected profile. An isolated profile needs its own normal Codex login.

```powershell
py -3.12 -B install.py --venv $venv --data-root $data --namespace research --backend codex --fa-model $faModel --worker-model $workerModel --codex-use-existing-login
```

Save the absolute interpreter and configuration paths for later chats. Do not reinstall over an existing memory. On macOS or Linux run the same `install.py` from the same distribution with `python3.12` and the same options. On Linux the installer also rejects a memory directory on NFS, CIFS or an unknown filesystem. The installed interpreter is at `<venv>/bin/python`.

## Supply an OpenRouter key

Set `OPENROUTER_API_KEY` and any selected proxy variable in the environment that **starts the Era process**. A setting in another shell does not change a running Codex process. To create or rotate a key, use the [OpenRouter account page](https://openrouter.ai/settings/keys).

On Windows, the skill's `scripts/era-windows.ps1` supports protected storage for the current Windows user. In an interactive PowerShell window, use the full script path in `$eraWindows`. The script prompts locally and ties the saved profile to the configuration and interpreter. Use `-Replace` to update an existing saved profile.

```powershell
& $eraWindows -Save -Config $eraConfig -Python $eraPython
& $eraWindows -Check -Config $eraConfig
& $eraWindows -Config $eraConfig -EraArguments @('status')
& $eraWindows -Config $eraConfig -EraArguments @('ask','--task-key',$taskKey,'--text',$taskText)
& $eraWindows -Config $eraConfig -EraArguments @('finish','--task-key',$taskKey,'--report-file',$reportPath)
```

On a POSIX host, provision the secret through the process environment or your secret manager. In interactive Bash, `read -rs -p 'OpenRouter API key: ' OPENROUTER_API_KEY` and `export OPENROUTER_API_KEY` avoid putting the secret in shell history. Start Era from that environment.

## Connect the worker

Run `doctor --offline` with the installed `era-terminal`, then invoke the skill and use a real task from its project folder. Use `status`, then `ask`; report the returned status and whether any cards were used. A fresh memory can answer successfully with no cards. An HTTP 401 requires checking the configured key in its provider account.

For a managed conversation that may request publication, first finish the open ordinary Desktop task. With the worker's existing Codex login:

```powershell
$terminal = Join-Path $venv 'Scripts/era-terminal.exe'
& $terminal chat --config $eraConfig --project $project --worker-use-existing-login
```

On macOS or Linux, use `<venv>/bin/era-terminal`. The managed terminal's OpenRouter service needs its own process environment; the Windows Desktop helper runs Desktop commands only. In the managed terminal, use `/era status` for the current binding and `/exit` to close it. [Publication routes](publication.en.md)
