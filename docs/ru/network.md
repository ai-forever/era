# Общая память для двух сетевых клиентов

Один процесс владельца обслуживает одну установку Era и один namespace. Клиенту нужны установленный пакет Era, HTTPS-адрес, сертификат доверенного центра и собственные сертификат и закрытый ключ. База памяти, доступ к моделям и журнал остаются на узле владельца.

## Запуск владельца

1. Создайте обучаемую установку штатной командой `era-terminal setup` по [руководству](../../skills/era/references/setup.md). Используйте файл `owner-session.json` этой установки. Для уже работающего профиля завершите локальную сессию перед переходом на сетевой запуск.
2. Выпустите серверный сертификат с назначением TLS Server Authentication и DNS-именем либо IP в Subject Alternative Name. Каждому клиенту выдайте отдельный сертификат с назначением TLS Client Authentication. Для клиентских и серверных сертификатов можно использовать разные доверенные центры. На каждом узле параметр `--ca` указывает центр доверия **для другой стороны**.
3. Создайте на узле владельца файл `grants.json`. Ключ записи — 64 строчные шестнадцатеричные цифры SHA-256 DER-сертификата клиента. В OpenSSL этот отпечаток выводит `openssl x509 -in client.crt -noout -fingerprint -sha256`. Удалите двоеточия и приведите буквы к нижнему регистру.

```json
{
  "clients": {
    "<отпечаток сертификата A>": {
      "client": "terminal-a", "agent": "analyst",
      "namespace": "team", "permissions": ["read", "publish"]
    },
    "<отпечаток сертификата B>": {
      "client": "terminal-b", "agent": "analyst",
      "namespace": "team", "permissions": ["read"]
    }
  }
}
```

4. Разрешите запись в файл прав только администратору сервиса. Запустите процесс в окружении Python с установленной Era. Подставьте локальный сетевой интерфейс узла владельца.

```text
python -m era.hosts.network serve --config /data/era/owner-session.json --grants /data/era/grants.json --ca clients-ca.crt --cert server.crt --key server.key --host 192.0.2.10 --port 8443
```

По умолчанию слушается `127.0.0.1`. При сетевом запуске укажите адрес доступного клиентам интерфейса и настройте разрешения сетевого экрана. Несколько клиентов могут одновременно держать открытые задачи. Владелец последовательно выполняет работу по задачам. Продолжительный вызов модели может задержать другие запросы. Готовую квитанцию Bastion можно получить отдельно.

## Запрос и передача опыта

Клиент читает один объект JSON из стандартного ввода в UTF-8. В оболочке с перенаправлением stdin используйте файл `request.json` с явным `namespace`.

```text
python -m era.hosts.network request --endpoint https://era.example.org:8443 --ca server-ca.crt --cert client.crt --key client.key < request.json
```

Для использования из [обычного чата Codex](../../skills/era/references/network.md) сохраните на клиенте профиль. Относительные пути отсчитываются от его каталога.

```json
{"endpoint":"https://era.example.org:8443","namespace":"team","ca":"server-ca.crt","cert":"client.crt","key":"client.key"}
```

Команда `python -m era.hosts.network request --profile client.json --request-file request.json` работает с файлами в UTF-8. В Python тот же профиль принимает `era.hosts.network.NetworkClient("client.json").request(payload)`. Клиент проверяет имя и цепочку серверного сертификата. Оба способа подключения используют TLS 1.2 или выше.

Пример рассчитан на отдельную тестовую установку со сбором опыта и клиента с правами `read` и `publish`. Он может вызывать модели и публиковать учебную процедуру. Для каждого нового запуска задайте новые идентификаторы сессии и операции. До отправки сохраните исходные запросы, абсолютный срок `deadline` и активный режим владельца. Срок в примере истекает через 15 минут. В учебной задаче дополнительных наблюдений нет, поэтому на вопрос FA клиент один раз отвечает `unknown`.

```python
import time
from era.hosts.network import NetworkClient

client = NetworkClient("client.json")
scope = {"session": "chat-a", "task": "order-review"}
opening = {**scope, "action": "open", "deadline": time.time() + 900,
           "text": "Сосчитать уникальные заказы в выборке с ежедневным сбросом нумерации."}
opened = client.request(opening)
context = opened["experience_request"]["context_id"]
reply = client.request({**scope, "action": "query"})
if reply.get("state") == "clarification_required" and reply.get("phase") == "read":
    reply = client.request({**scope, "action": "answer_clarification",
                            "clarification_id": reply["clarification_id"], "answer": "unknown"})
recovery = reply.get("encoding_recovery")
if (reply.get("state") in {"clarification_required", "declined", "cancelled"}
        or reply.get("clarification") or (recovery and recovery.get("status") != "recovered")
        or (reply.get("availability") or {}).get("status") == "unavailable"):
    raise RuntimeError("Проверьте ответ на чтение перед продолжением", reply)

rows = [("A17", "2026-03-04"), ("A17", "2026-03-05"), ("A17", "2026-03-04")]
count = len(set(rows))
if count != 2:
    raise ValueError("Число заказов не совпало")
journal = f"В трёх строках с номером A17 за две даты найдено {count} разных заказа."
item = {"type": "procedure", "status": "observed_success",
        "goal": "Сосчитать уникальные заказы.", "when": "Нумерация заказов начинается заново каждый день.",
        "action": "Сосчитать уникальные пары номера и даты заказа.",
        "result": journal, "check": "Сверить итог с двумя ожидаемыми заказами.",
        "limits": "В пределах дня номер должен быть уникальным.", "evidence": journal}
report = {**scope, "action": "report", "operation": "order-review-result",
          "outcome": "success", "journal": journal, "result": journal,
          "positive_experience": {"context_id": context, "items": [item]}}
receipt = client.request(report)
if receipt.get("state") == "clarification_required":
    report = {**report, "clarification_id": receipt["clarification_id"],
              "clarification_answer": "unknown"}
    receipt = client.request(report)
print(receipt["state"], receipt.get("admitted", []))
```

Список `admitted` в итоговой квитанции содержит идентификаторы и версии принятых записей. В Bastion при исходе задачи `unknown` или `interrupted` публикация получает статус `held`. Ответ `unknown` на вопрос FA означает, что агент просит принять решение по имеющимся данным.

Клиент B открывает собственную задачу со своим `session` в том же namespace и вызывает `query`. Сравните допущенные пары `id/version` с записями в `artifacts` для Bastion и в `advisories` для Solo и Anarchy. Идентификаторы клиента и внешнего агента задаёт владелец в правах сертификата. Идентификатор агента в ответе `open` выдаёт сама Era.

## Ответы на уточнения

При `state="clarification_required"` сохраните сессию, задачу и операцию отчёта. Используйте последний `clarification_id`. Пока остаётся вопрос, пустой список в ответе ещё не определяет результат. Дождитесь решения перед сравнением версий или отправкой отчёта о работе. Ответ `decline` завершает диалог с читателем или автором в Solo, а также с читателем в Bastion. Для чтения и записи предусмотрено до двух раундов уточнений на каждый диалог. При поиске факта в Bastion возможен отдельный вопрос в поле `clarification`.

| Кто отвечает | Что передать |
| --- | --- |
| Читатель в Bastion или Solo (`phase="read"`) | Отправьте `answer_clarification` с полями `answer` и `clarification_id`. См. [prepare_read_answer](../../examples/recall.py). |
| Автор в Solo (`phase="write"`) | Добавьте к исходному `report` только `clarification_id` и `clarification_answer`. См. [prepare_answer](../../examples/contributor.py). |
| Автор в Bastion | Пришлите полный обновлённый `positive_experience`, укажите `clarification_id` на уровне отчёта и допишите новые наблюдения в конец журнала. Если новых сведений нет, сохраните исходное структурированное предложение и передайте `clarification_answer="unknown"` на уровне отчёта. Пустой список `items` отзывает все предложения. |

Если в Bastion первым ушёл список `experience_candidates`, перед ответом `unknown` замените его полем `positive_experience={"context_id": pending["context_id"], "items": [{"action": text} for text in original_texts]}`. Сохраните исходные тексты в том же порядке, результат, исход задачи и журнал. В Anarchy уточнений нет. [Подробнее о режимах](MEMORY-MODES.md#ответы-на-уточнения)

## Сетевые права

| Режим | Права | Операции |
| --- | --- | --- |
| Все | `read` | `open`, `query`, `close` |
| Все | `publish` | `report`, `receipt` |
| Все | `revoke` | `revoke` |
| Bastion и Solo | `read` | Ответ читателя через `answer_clarification` |
| Bastion | `read` | `retry_encoding` при устранимом сбое кодирования |
| Bastion | `publish` | `observation` с подписанным событием хоста |
| Bastion | `read` и `guidance` | `query` с `guidance=True`, ответ на привязанный к такому запросу вопрос FA и `clarify_address` с идентификаторами из предложения выбора |

До завершения диалога с `guidance` используйте тот же сертификат. Для восстановления кодирования отправьте `{**scope, "action": "retry_encoding", "recovery_id": "attempt-1"}`. Для получения результата этой попытки повторите запрос с теми же идентификаторами сессии, задачи и восстановления. Моделями управляет владелец.

## Потерянный ответ и отзыв

После обрыва запросите квитанцию в исходном режиме, в том же namespace и под той же парой клиент–агент. Сессию и текст отчёта для запроса квитанции указывать не требуется. У режимов общий граф, а операции учитываются раздельно. Если после смены режима квитанция не найдена, результат исходной записи остаётся неизвестным.

```json
{"action":"receipt","namespace":"team","operation":"order-review-result"}
```

| Режим | Нет квитанции | Конфликт |
| --- | --- | --- |
| Bastion | `operation_not_found` | После резервирования другая операция на ту же задачу или изменение нормализованного тела могут вызвать `operation_conflict`. |
| Solo и Anarchy | `unknown_operation` | При изменении исходного тела той же операции возможна ошибка `operation_payload_changed`. |

Если квитанции нет в исходном режиме под теми же правами, повторите последний сохранённый запрос без изменений, пока задача действительна. При статусе `unresolved` в Bastion владельцу нужно изучить журнал. Вопрос FA может прийти до итоговой квитанции. Отвечайте с тем же идентификатором операции.

Для ручного отзыва дайте выделенному административному сертификату разрешение `revoke` в нужном namespace. Укажите идентификатор карточки и причину отзыва.

```json
{"action":"revoke","namespace":"team","artifact":"<id>","reason":"Владелец отозвал устаревшую процедуру"}
```

При повторе выдачи с отозванной карточкой в Bastion возможна ошибка `borrow_no_longer_valid`. В Solo и Anarchy заново проверьте `advisories`. Историческая квитанция сохраняет ID и версию на момент допуска. Удалите запись клиента из `grants.json` атомарной заменой файла, чтобы запретить его следующие запросы. При ротации сертификата сохраните прежние `namespace`, `client`, `agent` и право `publish` для доступа к квитанциям.

## Приёмка на двух узлах

На первом узле запустите владельца и клиент A. На втором установите только клиент B с собственным сертификатом и каталогом. Используйте обычное сетевое соединение без общего диска, репликации базы и Git. A выполняет задачу, публикует допустимый материал, сохраняет ключ операции и завершает свой процесс. B открывает новый чат и сверяет полученные пары `id/version` с квитанцией A. Повторите запись после потери ответа и проверьте число принятых карточек у владельца. Отзовите карточку и повторите старый запрос и отправьте новый. Запрос чужого namespace и обращение с сертификатом, отсутствующим в правах, должны получить отказ. Для протокола сохраните версии пакетов, соответствие `id/version`, код ответа и число карточек. На одном компьютере тот же сценарий проверяет протокол и восстановление, а маршрутизация и правила доступа между двумя физическими узлами требуют отдельного запуска.

Сценарий `tools/verify_network_memory.py` рассчитан на прямую выдачу одной карточки в `artifacts` с точным совпадением текста. Он не ведёт диалог с FA и не проверяет `advisories`. Для проверки трёх режимов используйте описанную выше последовательность с обработкой уточнений. Для проверки чужого пространства в скрипте есть команда `verify-scope` с отдельным тестовым профилем.
