# Установка Era 0.1.2

Настройка [проверки условий выдачи](batch-preview.md) определяет число запросов к моделям и требования к подтверждениям.

Для установки с нуля выберите новый профиль и [подготовьте PostgreSQL 16](postgres-migration.md). Если в PostgreSQL уже есть данные, изучите [правила работы с существующим профилем](postgres-migration.md). В Linux команда резервного копирования сохраняет обе схемы PostgreSQL и локальный профиль. Автоматического переноса старых баз SQLite нет.

Кандидат на выпуск `era-0.1.2.zip` рассчитан только на **Windows x64**. Для остальных систем из таблицы [соберите универсальный комплект](#сборка-из-исходного-кода) или укажите нужную платформу через `--platform`. До проверки на конкретной системе считайте установку на ней экспериментальной. Для ML Space отдельно проверьте постоянное хранение, перезапуск среды и восстановление.

Установщик `install.py` проверяет систему, интерпретатор и целостность комплекта. Для установки из готового комплекта интернет не нужен. Для обращения к модели потребуется доступ к выбранному провайдеру.

| Система | Что нужно | Раздел |
|---|---|---|
| Windows 10/11 x64 | CPython 3.12 x64, PowerShell | [Windows](#windows) |
| Mac с чипом Apple M1/M2 и новее | macOS 11+, нативный CPython 3.12 arm64 | [macOS](#macos-apple-silicon) |
| Mac с процессором Intel | Гостевая Linux x86-64 (например, Ubuntu 24.04) в виртуальной машине | [Linux](#linux-x86-64-и-intel-mac) |
| Linux x86-64 | glibc 2.34+, CPython 3.12 с `venv` и `ensurepip` | [Linux](#linux-x86-64-и-intel-mac) |
| Cloud.ru ML Space | Терминал JupyterLab, образ Linux x86-64 с CPython 3.12 | [ML Space](#cloudru-ml-space) |

Модель процессора Mac видна в меню Apple → «Об этом Mac» (строка «Чип» или «Процессор»). Закреплённая версия `cryptography` не поставляется для macOS на Intel, поэтому там Era работает внутри гостевой Linux.

## Быстрый старт

Для примера нужны CPython 3.12 с venv и ensurepip, [отдельная база PostgreSQL 16](postgres-migration.md#первая-установка) и Codex CLI. До входа в Codex можно проверить установку без вызова модели.

### Получите комплект

В PowerShell выполните `Get-FileHash .\era-0.1.2.zip -Algorithm SHA256` и сравните результат с контрольной суммой, полученной от поставщика этого архива. Распакуйте комплект в пустую папку. Из каталога с `BUNDLE_CONTENTS.json` переходите к [созданию профиля](#создайте-профиль).

### Сборка из исходного кода

Git и **Code → Download ZIP** дают исходный код. Для сборки универсального комплекта нужна сеть. Перейдите в корень исходников с файлом `tools/release/build.py`. В PowerShell выполните `py -3.12 -m venv ..\era-build`, затем `..\era-build\Scripts\Activate.ps1`. В Linux и macOS выполните `python3.12 -m venv ../era-build`, затем `. ../era-build/bin/activate`. Выберите пустой каталог вывода. Храните универсальный комплект отдельно от кандидата для Windows, поскольку имена архивов совпадают.

```sh
python -m pip install -r requirements/dev.txt .
python tools/release/build.py --out ../era-builds/dist --cache ../era-builds/cache/universal
python tools/release/compare.py ../era-builds/dist/era-0.1.2
cd ../era-builds/dist/era-0.1.2
```

Убедитесь, что `compare.py` не нашёл расхождений.

### Создайте профиль

Выполняйте команды по одной из папки с `BUNDLE_CONTENTS.json`. Выберите два новых абсолютных пути вне комплекта. При ошибке остановитесь. Первая команда проверяет комплект и систему, ожидается `host_supported`. Вторая подключается к БД и должна завершиться строкой со статусом `installed`.

**Windows PowerShell**

```powershell
py -3.12 -B install.py --check
py -3.12 -B install.py --venv "$HOME\era-env" --data-root "$HOME\era-data" --namespace team --backend codex
$era = "$HOME\era-env\Scripts\era-terminal.exe"
$config = "$HOME\era-data\owner-session.json"
& $era doctor --offline --check-mcp --config $config
& "$HOME\era-env\Scripts\python.exe" -B examples/beacon_contract.py
```

**Linux и macOS**

```sh
python3.12 -B install.py --check
python3.12 -B install.py --venv "$HOME/era-env" --data-root "$HOME/era-data" --namespace team --backend codex
era="$HOME/era-env/bin/era-terminal"
config="$HOME/era-data/owner-session.json"
"$era" doctor --offline --check-mcp --config "$config"
"$HOME/era-env/bin/python" -B examples/beacon_contract.py
```

Ожидайте `OFFLINE_VALIDATED` и `"mcp_import_ready": true`. Флаг `--check-mcp` дополнительно проверяет импорт FastMCP. Пример выводит три строки в порядке `unknown`, `false`, `true`. Доступ к модели проверяется отдельно.

Новый профиль работает в **Bastion**. Для перехода на Solo между задачами выполните `& $era switch-memory-mode --config $config --memory-mode solo` в PowerShell или `"$era" switch-memory-mode --config "$config" --memory-mode solo` в POSIX-оболочке. Перед переключением закройте процесс владельца. Подробности и вариант с Anarchy описаны в [руководстве по режимам](MEMORY-MODES.md).

Перед первым запросом выполните в той же оболочке `& $era login --config $config` в PowerShell или `"$era" login --config "$config"` в Linux и macOS. Если хотите использовать текущий вход Codex только для FA, добавьте `--codex-use-existing-login` при установке и пропустите отдельный вход.

При сбое проверьте первое сообщение об ошибке. Повторяйте установку с теми же путями, только если обе папки отсутствуют. [Существующий профиль](postgres-migration.md#существующие-данные) открывайте без переустановки.

## Две сессии SDK

В [примере](../../examples/shared_experience.py) клиент API пропускает записи, когда страница короче лимита. Первая сессия исправляет импорт задач из `/issues` и отправляет правило на рассмотрение владельцу Era. Вторая сессия ищет ту же ревизию для импорта из `/reviews`. Она читает имя заголовка из карточки, а Python по нему обходит страницы, включая пустую промежуточную.

**Используйте отдельный тестовый профиль.** Пример записывает опыт в память, требует подключения к PostgreSQL и может вызвать платные модели. Сами ответы API заданы локально. Из корня комплекта после настройки моделей выполните команду для своей ОС.

```powershell
& "$HOME\era-env\Scripts\python.exe" -I -B examples/shared_experience.py --config "$HOME\era-data\owner-session.json"
```

```sh
"$HOME/era-env/bin/python" -I -B examples/shared_experience.py --config "$HOME/era-data/owner-session.json"
```

При успешной передаче вы увидите одинаковые ID и версию в двух сессиях. Вместо одной записи `[21]` клиент вернёт `[21, 22, 23]`. Если владелец запрашивает уточнение, нет принятой ревизии, поиск её не вернул или в карточке не удалось распознать заголовок, пример завершится без подтверждения переноса. Повторный запуск создаёт новые сессии.

## Установка из скрипта

Добавьте `--json` к команде установки. В stdout поступит один объект JSON без вывода дочерних процессов. Предупреждения об очистке каталогов могут появиться в stderr. Сначала проверьте код завершения.

| Код | Статус | Действие |
|---|---|---|
| 0 | `installed` | Используйте пути из полей `config` и `python`. |
| 2 | `failed` | Проверьте параметры и требования к системе по сообщению в поле `error`. |
| 1 | `failed` | Проверьте комплект или этап установки, указанный в поле `error`. |

Если прокси требует пароль, используйте `--proxy-env ERA_PROXY_URL` и передайте адрес через окружение. Явный URL в команде может сохраниться в истории оболочки и списке процессов. Перед публикацией результата скройте локальные пути.

## Общие правила

- Распакуйте ZIP целиком в отдельный каталог и не добавляйте в него свои файлы: установщик сверяет комплект с `BUNDLE_CONTENTS.json`. Рядом с файлами в корне допускаются только заметки `.md`/`.txt`, архивы `.zip` и блокноты `.ipynb`.
- Для venv и памяти выберите **две новые раздельные** абсолютные папки **вне** распакованного комплекта. `install.py` создаёт новую установку и не перезаписывает существующую память.
- Для работы через Codex установите и авторизуйте Codex CLI в той же системе, где лежит память.
- Ключи и пароли вводите только в скрытом запросе своего терминала, не в чат и не в параметры команд.

Перед установкой можно проверить систему, интерпретатор и комплект. Команда ничего не создаёт:

```text
<python3.12> -B install.py --check [--data-root <будущая-папка-памяти>]
```

Ожидается JSON со `"status": "host_supported"` и обнаруженной платформой: `windows-x64`, `macos-arm64` или `linux-x86_64`. На Linux при указании `--data-root` дополнительно проверяется, что файловая система подходит для локальных файлов журнала и ключа хоста (NFS, CIFS и незнакомые типы отклоняются). Основная память (`core`) работает на Postgres, поэтому проверка на SQLite WAL больше не применяется.

Общие параметры `install.py`:

| Параметр | Назначение |
|---|---|
| `--venv`, `--data-root`, `--namespace` | Новый venv, новая папка памяти, имя пространства (обязательны) |
| `--backend codex\|openrouter\|openai-compatible` | Служебная модель Era (по умолчанию `codex`) |
| `--fa-model`, `--worker-model` | Модель Era и модель исполнителя (обязательны для `openrouter` и `openai-compatible`) |
| `--codex-use-existing-login` | Использовать действующий вход Codex для служебной модели |
| `--base-url`, `--api-key-env` | Адрес и имя переменной ключа для `openai-compatible` |
| `--no-proxy` / `--proxy-url` / `--proxy-env` | Прямое соединение, явный HTTP(S)-прокси или переменная с адресом прокси |

После успешной установки печатается JSON со `"status": "installed"`, путём к интерпретатору и к `owner-session.json`. Сохраните оба абсолютных пути: их передают чатам Codex.

## Windows

Откройте PowerShell в корне распакованного комплекта. Если launcher `py` отсутствует, замените `py -3.12` на полный путь к `python.exe` версии 3.12.

```powershell
py -3.12 -B install.py --check
$project = Read-Host 'Полный путь к существующей папке проекта Codex'
py -3.12 -B skills/era/scripts/install_skill.py --project $project

$eraBase   = Join-Path $env:LOCALAPPDATA 'Era'
$venv      = Join-Path $eraBase 'venv'
$data      = Join-Path $eraBase 'research'
$eraPython = Join-Path $venv 'Scripts/python.exe'
$eraConfig = Join-Path $data 'owner-session.json'
$faModel     = Read-Host 'Модель Era'
$workerModel = Read-Host 'Модель исполнителя'
```

Служебная модель через OpenRouter:

```powershell
py -3.12 -B install.py --venv $venv --data-root $data --namespace research --backend openrouter --fa-model $faModel --worker-model $workerModel
```

Служебная модель через уже выполненный вход Codex:

```powershell
py -3.12 -B install.py --venv $venv --data-root $data --namespace research --backend codex --fa-model $faModel --worker-model $workerModel --codex-use-existing-login
```

Ключ OpenRouter на Windows хранится в защищённом профиле текущего пользователя. `$eraWindows` — путь к `scripts/era-windows.ps1` установленного skill (например, `$project\.agents\skills\era\scripts\era-windows.ps1`):

```powershell
& $eraWindows -Save -Config $eraConfig -Python $eraPython
& $eraWindows -Check -Config $eraConfig
& $eraPython -I -B -m era.hosts.terminal_cli doctor --offline --config $eraConfig
```

Ожидается `OFFLINE_VALIDATED`. Управляемый терминал: `& (Join-Path $venv 'Scripts/era-terminal.exe') chat --config $eraConfig --project $project --worker-use-existing-login`.

## macOS (Apple Silicon)

Откройте нативный Terminal (zsh) в корне комплекта. Проверка должна показать `3.12.x arm64`. Если показано `x86_64`, выберите arm64-сборку Python (не под Rosetta).

```zsh
python3.12 -c 'import platform, sys; print(sys.version.split()[0], platform.machine(), platform.mac_ver()[0])'
python3.12 -B install.py --check
python3.12 -B skills/era/scripts/install_skill.py --user

umask 077
ERA_BASE="$HOME/Library/Application Support/Era"
ERA_VENV="$ERA_BASE/venv"
ERA_DATA="$ERA_BASE/memory"
ERA_PY="$ERA_VENV/bin/python"
ERA_CONFIG="$ERA_DATA/owner-session.json"
read 'fa_model?Модель Era: '
read 'worker_model?Модель исполнителя: '
```

Через вход Codex:

```zsh
python3.12 -B install.py --venv "$ERA_VENV" --data-root "$ERA_DATA" \
  --namespace local --backend codex --codex-use-existing-login \
  --fa-model "$fa_model" --worker-model "$worker_model"
```

Через OpenRouter (для прокси замените `--no-proxy` на `--proxy-env ERA_PROXY_URL` и экспортируйте `ERA_PROXY_URL` так же скрыто):

```zsh
python3.12 -B install.py --venv "$ERA_VENV" --data-root "$ERA_DATA" \
  --namespace local --backend openrouter --fa-model "$fa_model" \
  --worker-model "$worker_model" --no-proxy
read -rs 'OPENROUTER_API_KEY?Ключ OpenRouter: '; printf '\n'
export OPENROUTER_API_KEY
"$ERA_PY" -I -B -m era.hosts.terminal_cli doctor --offline --config "$ERA_CONFIG"
```

Запускайте Codex CLI из этого же терминала, чтобы процесс Era унаследовал ключ. Приложение, запущенное из Finder, получает другое окружение.

## Linux x86-64 и Intel Mac

На Intel Mac создайте виртуальную машину Linux x86-64 (например, Ubuntu 24.04) и **скопируйте весь распакованный комплект на её локальный диск**. Проект, venv, память и Codex CLI тоже размещайте внутри гостевой системы; общие папки хоста (vboxsf, 9p, NFS) для памяти не подходят.

```bash
uname -m                                                    # x86_64
python3.12 -c "import platform; print(platform.libc_ver())"  # glibc 2.34+
umask 077
python3.12 -B skills/era/scripts/install_skill.py --user
era_base="${XDG_DATA_HOME:-$HOME/.local/share}/era"
venv="$era_base/venv"
data="$era_base/memory"
era_python="$venv/bin/python"
era_config="$data/owner-session.json"
python3.12 -B install.py --check --data-root "$data"
read -r -p 'Модель Era: ' fa_model
read -r -p 'Модель исполнителя: ' worker_model
```

Через вход Codex:

```bash
python3.12 -I -B install.py --venv "$venv" --data-root "$data" --namespace local \
  --backend codex --codex-use-existing-login --fa-model "$fa_model" --worker-model "$worker_model"
```

Через OpenRouter:

```bash
read -rs -p 'Ключ OpenRouter: ' OPENROUTER_API_KEY; printf '\n'
export OPENROUTER_API_KEY
python3.12 -I -B install.py --venv "$venv" --data-root "$data" --namespace local \
  --backend openrouter --fa-model "$fa_model" --worker-model "$worker_model" --no-proxy
"$era_python" -I -B -m era.hosts.terminal_cli doctor --offline --config "$era_config"
```

На Debian/Ubuntu модули venv и ensurepip ставятся пакетом `python3.12-venv`. Чаты Codex открывайте из этого терминала, например `codex -C "$project"`.

## Cloud.ru ML Space

Era работает внутри одного индивидуального Jupyter Server. GPU и права администратора не нужны. ZIP можно загрузить через файловый браузер JupyterLab и хранить на NFS, но **локальные файлы** (ключ хоста, журналы сессий) должны лежать на личном локальном томе: блокировка владельца и ключ хоста не работают надёжно на сетевых ФС. Домашний каталог ML Space обычно на NFS, поэтому установщик его отклонит. Основная память (`core`) работает на Postgres, поэтому SQLite WAL больше не актуален. Для первой пробы подойдёт личная папка в `/tmp` (overlay/tmpfs теряют данные при пересоздании окружения). [Хранилище Jupyter Server](https://cloud.ru/docs/aicloud/mlspace/concepts/faq__environments)

```bash
umask 077
read -r -p 'Каталог распакованного комплекта: ' ERA_BUNDLE
cd -- "$ERA_BUNDLE"; ERA_BUNDLE="$PWD"
read -r -p 'Личная абсолютная папка на локальном томе (Enter для временной): ' ERA_BASE
if [ -z "$ERA_BASE" ]; then ERA_BASE="$(mktemp -d /tmp/era-XXXXXXXX)"; fi
export ERA_BASE
export ERA_CONFIG="$ERA_BASE/memory/owner-session.json"
ERA_PY="$ERA_BASE/venv/bin/python"
python3.12 -B mlspace_preflight.py --data-root "$ERA_BASE/memory"
read -r -p 'Абсолютный путь проекта Codex: ' PROJECT
python3.12 -B skills/era/scripts/install_skill.py --project "$PROJECT"
```

Сохраните значение `ERA_BASE`: в новом терминале по нему восстанавливаются пути к конфигурации и интерпретатору.

```bash
read -r -p 'Модель Era: ' FA_MODEL
read -r -p 'Модель исполнителя: ' WORKER_MODEL
python3.12 -B install.py --venv "$ERA_BASE/venv" --data-root "$ERA_BASE/memory" \
  --namespace research --backend openrouter --fa-model "$FA_MODEL" --worker-model "$WORKER_MODEL"
read -rs -p 'Ключ OpenRouter: ' OPENROUTER_API_KEY; echo
export OPENROUTER_API_KEY
"$ERA_PY" -I -B -m era.hosts.terminal_cli doctor --offline --config "$ERA_CONFIG"
```

- Корпоративный endpoint с совместимым Chat Completions API: замените `--backend openrouter` на `--backend openai-compatible --base-url "$MODEL_API_URL" --api-key-env ERA_LLM_API_KEY` и экспортируйте `ERA_LLM_API_KEY` скрытым вводом.
- Прокси: добавьте `--proxy-env ERA_PROXY_URL` и передайте значение в окружении владельца. Переменные Bash-терминала не появляются в уже открытом ядре Jupyter.
- Через Codex: установите CLI в Jupyter Server, войдите и используйте `--backend codex --codex-use-existing-login`.
- Управляемый терминал: `"$ERA_BASE/venv/bin/era-terminal" chat --config "$ERA_CONFIG" --project "$PROJECT" --worker-use-existing-login`.

### Резервная копия памяти на временном сервере

Основная память (`core`) хранится в Postgres, а не в папке `memory` — `mlspace_backup.py` делает **и то, и другое** одним архивом: `pg_dump` нужной Postgres-схемы плюс холодная копия локальной папки памяти (ключ хоста и т.п.) вместе с файлом `.sha256`. Для этого на машине должны быть клиентские утилиты `pg_dump`/`pg_restore`/`psql` (пакет `postgresql-client` или аналог) и заданы переменные подключения `ERA_PG_HOST`/`ERA_PG_USER`/`ERA_PG_PASSWORD`/`ERA_PG_DBNAME` (и, при необходимости, `ERA_PG_PORT`). Закройте задачи, завершите процесс владельца, терминалы Era и ядра Jupyter, использующие эту память. Команда берёт блокировку владельца и делает холодную копию.

```bash
umask 077
export ERA_PG_HOST=... ERA_PG_USER=... ERA_PG_PASSWORD=... ERA_PG_DBNAME=...
read -r -p 'Полный путь нового архива в приватной папке: ' archive
python3.12 -I -B "$ERA_BUNDLE/mlspace_backup.py" backup --data-root "$ERA_BASE/memory" --archive "$archive"
```

После замены сервера восстановите ту же версию Era и **прежние абсолютные пути**, с теми же переменными `ERA_PG_*` (указывающими на целевой Postgres-сервер). Новый venv ставится установщиком с отдельной временной папкой для пустой памяти. Затем:

```bash
python3.12 -I -B "$ERA_BUNDLE/mlspace_backup.py" restore --data-root "$ERA_BASE/memory" --archive "$archive" && \
  "$ERA_PY" -I -B -m era.hosts.terminal_cli doctor --offline --config "$ERA_CONFIG"
```

Целевая папка `memory` должна отсутствовать, а Postgres-схема для неё — ещё не существовать; локальная часть появится только после проверки суммы, распаковки и сверки абсолютного пути. `mlspace_backup.py` работает на любой Linux x86-64.

## Проверка поставки (все системы)

Используйте интерпретатор созданного venv (`<venv>\Scripts\python.exe` на Windows, `<venv>/bin/python` на macOS и Linux) из корня комплекта:

```text
<python> -I -B -m era.hosts.terminal_cli doctor --offline --config <owner-session.json>
```

Для исправной установки `doctor` возвращает `OFFLINE_VALIDATED` и код 0.

## Первый чат

Откройте проект в Codex и в новом чате напишите «$era, настрой Era» или «Используй Era для этой задачи», указав абсолютные пути к Python Era и `owner-session.json`. Skill выполняет `status`, `ask` и `finish`. На пустой памяти список карточек может быть пустым. Подробности: [руководство skill](../../skills/era/references/setup.md) · [сетевой режим](network.md).
