# Первый отчёт и допуск опыта

Начните с [настройки](setup.md), которая создаёт пустую память и файл `owner-session.json`. Клиенты используют настроенный доступ к модели. Каждый пример запускайте на отдельном новом профиле для проверки с нуля либо по очереди после закрытия предыдущего владельца. В командах ниже `python` и `era-terminal` принадлежат окружению установленной Era.

## Обычный чат Codex

Выполните команды в терминале текущего чата. В `report.json` сохраните реальный результат работы, например `{"outcome":"success","journal":"Сравнил три номера.","result":"Два различных номера."}`, если именно это было сделано. Используйте один ключ задачи во всех командах.

```text
python -m era.hosts.desktop_session --config owner-session.json status
python -m era.hosts.desktop_session --config owner-session.json ask --task-key orders-1 --text "Сколько уникальных номеров в списке A1, A1, B2?"
python -m era.hosts.desktop_session --config owner-session.json finish --task-key orders-1 --report-file report.json
```

Для реальной установки замените относительный путь конфигурации абсолютным. На пустой памяти ответ к `ask` может содержать пустой список карточек. Успешный `finish` возвращает `report_recorded`, `outcome_verification=unverified_claim` и `publication=not_requested`. В квитанции `publication_requested=false`, список `accepted_versions` пуст. Точно такой же `finish` возвращает сохранённый ответ.

## Управляемый терминал Era

Выполните из каталога проекта следующую команду для настроенного Codex с уже выполненным входом исполнителя:

```text
era-terminal chat --config /absolute/path/to/owner-session.json --project . --worker-use-existing-login
```

В открывшемся чате введите `/era status`. В `host.publication_mode` будет `request_on_report`. Затем отправьте задание: «Используй Era. Определи число уникальных номеров в списке A1, A1, B2. Если в работе появился полезный приём, передай его на проверку». Исполнитель открывает задачу, читает выдачу и вызывает `report_result`. В конце хода терминал выводит `publication_receipt`. Если модель завершила ход без отчёта, значение равно `null`.

## Свой адаптер Python

В этом примере метод `submit_report` получает явный выбор режима. Сохраните код как `first_report.py` и выполните `python first_report.py /absolute/path/to/owner-session.json`. Программа проверяет число уникальных номеров обычным Python и предлагает на рассмотрение собственное наблюдение. При настроенном модельном доступе вызовы FA могут тарифицироваться провайдером.

```python
import sys
import time
import uuid
from pathlib import Path
from era.hosts.standalone_session import StandaloneSession

with StandaloneSession(sys.argv[1]) as owner:
    owner.start(uuid.uuid4().hex, "orders-example", str(Path.cwd().resolve()), client="python-adapter")
    for publish in (False, True):
        task = uuid.uuid4().hex
        owner.open_task(task, "Сколько уникальных номеров в A1, A1, B2?", deadline=time.time() + 900)
        cards = owner.query(task)["artifacts"]
        numbers = ["A1", "A1", "B2"]
        count = len(set(numbers))
        assert count == 2
        result = owner.submit_report(task, outcome="success", publish=publish,
            journal=f"Python проверил три номера; получено карточек: {len(cards)}.",
            result=f"Различных номеров: {count}.",
            experience_candidates=["При подсчёте уникальных номеров сравните размер списка и множества."])
        print(result["publication_receipt"])
    owner.close()
```

В Bastion SDK по умолчанию запрашивает публикацию. Проверка допуска зависит от состояния обучения, результата и заимствования. Значение `report_recorded=true` подтверждает запись отчёта. Поле `publication_requested` отражает запрос на проверку. Только `accepted_versions` перечисляет принятые версии. В `candidates` видны отдельные решения, включая пропущенный дубликат и отказ панели. Для `held` и `rejected` причину показывает `reason`. Сохранение отчёта и даже успешное окончание хода модели сами по себе не подтверждают новый опыт.

Для прохождения панели Bastion нужны минимум два голоса из трёх. Независимая новая запись может пройти без панели. В Solo решение принимает FA, в Anarchy он классифицирует допустимые входные данные. В сетевом отчёте проверяйте `admitted`, а при последующем чтении в Solo и Anarchy — `advisories`. [Ответы на вопросы FA](network.md)
