# Установка через Codex

Универсальный комплект `era-0.1.2.1.zip` содержит зависимости для Windows x64, Linux x86-64 и macOS на Apple Silicon. У отдельных сборок в имени архива есть суффикс `-windows-x64`, `-linux-x86_64` или `-macos-arm64`.

Основной пример рассчитан на Windows и PowerShell. Для других систем см. [macOS](#macos-apple-silicon), [Linux и Intel Mac](#linux-x86-64-и-intel-mac) и [ML Space](#cloudru-ml-space). Полная инструкция по установке — `docs/ru/INSTALL.md` в распакованном комплекте. Понадобятся распакованный комплект Era, Python 3.12 и Codex. При запуске из корня комплекта `install.py --check` покажет обнаруженную платформу и проверит комплект, ничего не создавая. Исполнителем в открытом чате остаётся выбранная в нём модель. В настройках Era укажи её идентификатор как worker. Служебная модель Era подбирает опыт и готовит инструкции для задачи. Для неё можно выбрать вход Codex или OpenRouter.

Новый владелец работает в Bastion. Для переключения режима завершите открытые задачи, остановите процесс владельца и выполните `era-terminal switch-memory-mode --config <путь-к-owner-session.json> --memory-mode solo`. Допустимы `bastion`, `solo` и `anarchy`. Выбор сохраняется для всех клиентов установки.

## 1. Установить skill

Из корня распакованного комплекта вызови один из вариантов. Для проекта укажи существующую папку, которую открывают исследователи. Если launcher `py` отсутствует, замени `py -3.12` на путь к установленному Python 3.12.

```powershell
py -3.12 -B skills/era/scripts/install_skill.py --project $project
```

Для разных проектов одного пользователя используй `py -3.12 -B skills/era/scripts/install_skill.py --user`. Проектный вариант копирует skill в `.agents/skills/era`, пользовательский — в `skills/era` каталога профиля Codex (по умолчанию `~/.codex`). Если уже установлена другая копия, установщик покажет её путь и остановится. В следующем сообщении вызови `$era`. Если список skills ещё не обновился, открой новый чат в нужном проекте.

## 2. Создать установку и память

Выбери две новые абсолютные папки вне распакованного комплекта. Пример расположения для одного пространства памяти:

```powershell
$eraBase = Join-Path $env:LOCALAPPDATA 'Era'
$venv = Join-Path $eraBase 'venv'
$data = Join-Path $eraBase 'research'
$eraPython = Join-Path $venv 'Scripts/python.exe'
$eraConfig = Join-Path $data 'owner-session.json'
```

Для OpenRouter выбери доступную в аккаунте служебную модель (полный идентификатор вида `vendor/model`) и доступную модель исполнителя Codex. Подставь их в `$faModel` и `$workerModel`. Из корня комплекта запусти:

```powershell
py -3.12 -B install.py --venv $venv --data-root $data --namespace research --backend openrouter --fa-model $faModel --worker-model $workerModel
```

Для подключения через прокси добавь в эту же команду **один** параметр маршрута. Для HTTP(S)-прокси без пароля используй `--proxy-url $proxyUrl`. Укажи полный адрес и порт HTTP-входа из настроек своего прокси. Для прокси с учётными данными используй `--proxy-env ERA_PROXY_URL` и настрой защищённый ввод ниже. По умолчанию Era обращается к OpenRouter напрямую. Эти параметры определяют маршрут служебной модели.

Для служебной модели Codex с уже выполненным локальным входом используй другой вариант установки:

```powershell
py -3.12 -B install.py --venv $venv --data-root $data --namespace research --backend codex --fa-model $faModel --worker-model $workerModel --codex-use-existing-login
```

Здесь обе модели должны быть доступны в Codex. Вход Codex и вход OpenRouter независимы. Установка должна сообщить о создании пустой памяти и вернуть путь конфигурации. Сохрани для обоих чатов только абсолютные пути к `$eraPython` и `$eraConfig`. Переменные PowerShell из одного вызова инструмента могут отсутствовать в следующем. Повторный `install.py` для настроенного пространства не требуется.

## 3. Предоставить ключ OpenRouter

Пропусти этот шаг для служебной модели Codex. Пользователь создаёт обычный API-ключ своего аккаунта на [странице ключей OpenRouter](https://openrouter.ai/settings/keys). Если ключ уже передаётся процессу Era через `OPENROUTER_API_KEY`, можно сразу вызывать Python. При выбранном `--proxy-env` процессу также нужна указанная переменная. Введённое в другом терминале значение не попадает автоматически в уже запущенный Codex.

На Windows для постоянной работы из desktop-чатов пользователь может один раз выполнить в **своём интерактивном PowerShell** команду ниже. `$eraWindows` — абсолютный путь к `scripts/era-windows.ps1` в установленном skill. Скрипт попросит ключ через скрытый ввод. При выбранном `--proxy-env ERA_PROXY_URL` он также попросит полный адрес прокси. Не проси отправлять значения в чат, параметры команд или файлы проекта.

```powershell
& $eraWindows -Save -Config $eraConfig -Python $eraPython
& $eraWindows -Check -Config $eraConfig
```

Профиль защищён Windows для текущего пользователя, хранится в его локальных данных Era и привязан к конфигурации и выбранному интерпретатору. Второй чат на том же ПК может использовать этот профиль. Для замены ключа или после согласованного изменения конфигурации повтори `-Save` с флагом `-Replace`. `-Check` проверяет доступность защищённого профиля локально.

Теперь вызывай те же команды Era через скрипт. Он передаёт секрет только в окружение процесса на время вызова:

```powershell
& $eraWindows -Config $eraConfig -EraArguments @('status')
& $eraWindows -Config $eraConfig -EraArguments @('ask','--task-key',$taskKey,'--text',$taskText)
& $eraWindows -Config $eraConfig -EraArguments @('finish','--task-key',$taskKey,'--report-file',$reportPath)
```

## 4. Проверить из Codex

Вызови `$era` и передай реальную задачу. Для связи используй команду `ask` из [основного сценария](../SKILL.md), отдельный ключ этой задачи и рабочий каталог проекта. Запомни `session_id`, `task_id`, `namespace`, квитанцию и количество карточек. На свежей памяти пустой список карточек допустим. Зафиксируй, повлияли ли инструкции Era на действия исполнителя. При сетевой ошибке проверь выбранный маршрут и видимость ключа именно в процессе Era. При ответе 401 проверь действительность ключа в аккаунте OpenRouter.

## Управляемый терминал

При необходимости проверенного обучения в новом разговоре Codex запусти терминал Era. Заверши открытую задачу в обычном чате перед передачей памяти этому хосту. С действующим локальным входом Codex для исполнителя:

```powershell
$terminal = Join-Path $venv 'Scripts/era-terminal.exe'
& $terminal chat --config $eraConfig --project $project --worker-use-existing-login
```

Для служебной модели OpenRouter ключ и выбранный защищённый адрес прокси, если он используется, должны быть доступны процессу терминала через окружение. Windows-скрипт выше обслуживает только команды обычного desktop-чата. Для служебной модели Codex установи пакет с её выбранным способом входа. Во время работы `/era status` показывает состояние, `/exit` закрывает сеанс.

## macOS (Apple Silicon)

Нужны macOS 11 или новее, нативный CPython 3.12 для arm64 с модулями venv и ensurepip, Terminal (zsh) и авторизованный Codex CLI. Команда `python3.12 -c 'import platform; print(platform.machine())'` должна вывести `arm64`; при `x86_64` выбери arm64-сборку Python. Из корня распакованного комплекта:

```zsh
python3.12 -B skills/era/scripts/install_skill.py --user
umask 077
ERA_BASE="$HOME/Library/Application Support/Era"
ERA_VENV="$ERA_BASE/venv"
ERA_DATA="$ERA_BASE/memory"
ERA_PY="$ERA_VENV/bin/python"
ERA_CONFIG="$ERA_DATA/owner-session.json"
read 'fa_model?Идентификатор модели Era: '
read 'worker_model?Идентификатор модели исполнителя: '
python3.12 -B install.py --venv "$ERA_VENV" --data-root "$ERA_DATA" \
  --namespace local --backend openrouter --fa-model "$fa_model" \
  --worker-model "$worker_model" --no-proxy
read -rs 'OPENROUTER_API_KEY?Ключ OpenRouter: '; printf '\n'
export OPENROUTER_API_KEY
"$ERA_PY" -I -B -m era.hosts.terminal_cli doctor --offline --config "$ERA_CONFIG"
```

Для служебной модели Codex замени `--backend openrouter ... --no-proxy` на `--backend codex --codex-use-existing-login` с моделями, доступными в Codex; ключ OpenRouter тогда не нужен. Для прокси вместо `--no-proxy` укажи `--proxy-env ERA_PROXY_URL` и экспортируй `ERA_PROXY_URL` скрытым вводом (`read -rs 'ERA_PROXY_URL?Адрес HTTP(S)-прокси: '`). Открывай Codex CLI из этого же терминала: приложение из Finder получает другое окружение. Команды `status`, `ask`, `finish` вызывай так же, как в разделе Linux ниже, с `"$ERA_PY"` и `"$ERA_CONFIG"`.

## Linux x86-64 и Intel Mac

Нужны Linux x86-64 с glibc 2.34 или новее, Python 3.12 с `venv` и `ensurepip`, Bash и установленный Codex. На Intel Mac всё это выполняется внутри гостевой Linux x86-64 (например, Ubuntu 24.04): скопируй весь комплект на локальный диск гостевой системы и держи там же проект, venv, память и Codex CLI. Из корня распакованного комплекта установи skill для своего пользователя. Для одного проекта вместо `--user` укажи `--project "$project"`, где `project` — абсолютный путь к открываемому проекту. На Linux установщик проверяет, что папка памяти лежит на локальной файловой системе (NFS и CIFS отклоняются).

```bash
python3.12 -B skills/era/scripts/install_skill.py --user
era_base="${XDG_DATA_HOME:-$HOME/.local/share}/era"
venv="$era_base/venv"
data="$era_base/research"
era_python="$venv/bin/python"
era_config="$data/owner-session.json"
```

Выбери новые пути для venv и памяти. В **своей интерактивной Bash-сессии** укажи в `fa_model` полный идентификатор служебной модели OpenRouter, в `worker_model` — модель своего чата Codex. Для прямого подключения:

```bash
python3.12 -B install.py --venv "$venv" --data-root "$data" --namespace research \
  --backend openrouter --fa-model "$fa_model" --worker-model "$worker_model"
read -rs -p 'OpenRouter API key: ' OPENROUTER_API_KEY; printf '\n'
export OPENROUTER_API_KEY
```

Для прокси добавь `--proxy-env ERA_PROXY_URL` к вызову `install.py` при первой установке. В той же сессии выполни `read -rs -p 'HTTP(S) proxy URL: ' ERA_PROXY_URL; printf '\n'`, затем `export ERA_PROXY_URL`. Если используешь вход Codex для служебной модели, при установке выбери `--backend codex --codex-use-existing-login` и модели, доступные в Codex. В этом варианте ключ OpenRouter не нужен.

Открой Codex из подготовленного окружения, например `codex -C "$project"`. Вызовы Era из чата должны унаследовать переменные с ключом и выбранным прокси. Если Codex фильтрует окружение инструментов, передай разрешённые переменные по именам через настройки запуска своего клиента. Значения секретов остаются вне конфигурации. Из каждого чата последовательно вызови модуль с абсолютными путями:

```bash
"$era_python" -I -B -m era.hosts.desktop_session --config "$era_config" status
"$era_python" -I -B -m era.hosts.desktop_session --config "$era_config" ask --task-key "$task_key" --text "$task_text"
"$era_python" -I -B -m era.hosts.desktop_session --config "$era_config" finish --task-key "$task_key" --report-file "$report_path"
```

Значения `era_python`, `era_config`, ключ задачи, её текст и путь отчёта задай в оболочке конкретного вызова. Чтобы запустить управляемый терминал с уже выполненным входом исполнителя, используй `"$venv/bin/era-terminal" chat --config "$era_config" --project "$project" --worker-use-existing-login`.

## Cloud.ru ML Space

В терминале JupyterLab действуют команды раздела Linux выше с двумя особенностями. Домашний каталог ML Space обычно лежит на NFS, а живой памяти нужен личный локальный том (для пробы подойдёт папка в `/tmp`). Перед установкой проверь выбранное место:

```bash
umask 077
read -r -p 'Личная абсолютная папка на локальном томе (Enter для временной): ' ERA_BASE
if [ -z "$ERA_BASE" ]; then ERA_BASE="$(mktemp -d /tmp/era-XXXXXXXX)"; fi
python3.12 -B mlspace_preflight.py --data-root "$ERA_BASE/memory"
python3.12 -B install.py --venv "$ERA_BASE/venv" --data-root "$ERA_BASE/memory" \
  --namespace research --backend openrouter --fa-model "$fa_model" --worker-model "$worker_model"
```

Сохрани значение `ERA_BASE`. Переменные Bash-терминала не попадают в уже открытое ядро Jupyter. Для корпоративного endpoint используй `--backend openai-compatible --base-url "$MODEL_API_URL" --api-key-env ERA_LLM_API_KEY`. Перед заменой временного сервера закрой задачи и сделай холодную копию памяти: `python3.12 -I -B mlspace_backup.py backup --data-root "$ERA_BASE/memory" --archive <архив>`. Восстановление — `restore` по прежнему абсолютному пути. Подробности — раздел ML Space в `docs/ru/INSTALL.md` комплекта.

[Подключение к сетевому владельцу](network.md)
