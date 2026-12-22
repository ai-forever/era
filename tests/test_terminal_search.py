"""Transport boundaries, evidence integrity and optional search navigation."""

import json
import time
from pathlib import Path
from unittest.mock import Mock

import pytest

from era.hosts.query_fa import QueryFABackend, QueryFAError
from era.hosts.session_contracts import safe_receipt, RECEIPT_SCHEMA
from era.models.model_runtime import TaskCompletion, ModelRuntimeError
from era.models.transport_common import context_token_bound
from era.retrieval.query_selection import select_query
from era.storage import fts
from era.storage.query_operations import QueryOperations
from . import test_postgres_storage
from .test_query_verification import _card, _publish, _selection

cluster = test_postgres_storage.cluster


def _query(backend: QueryFABackend, question: str = "How do I install this package?") -> dict:
    return backend.select(question=question, selection_context={"query_id": "q", "deadline": time.time() + 30})


def _model(tmp_path: Path, context: int, transport: Mock) -> TaskCompletion:
    config = dict(model_backend="openai-compatible", fa_model="reader", context_tokens=context, max_output_tokens=2048, runtime_root=str(tmp_path))
    return TaskCompletion(config, operation_id="q", deadline=time.time() + 40, is_active=lambda: True, transport=transport)


def _inventory(tmp_path: Path, long_titles: bool = False) -> tuple[Path, dict]:
    cards = [_card(i, "Read the release history.") for i in range(120)]
    for c in cards:
        c["title"] += " for archived packages"
        c["beacon"]["address"]["constraints"] = [
            "Windows x64",
            "Запуск в терминале",
            "Подтвердите параметры установленной версии",
            "Доступен журнал обновлений",
        ]
        if long_titles:
            c["title"] += " — восстановление параметров предыдущей версии приложения по журналу старой версии рабочего окружения"
    target = cards[-1]
    target.update(title="Installation", body="Install this package.")
    target["beacon"]["address"]["constraints"] = ["Инструкция", "Новое"]
    return _publish(tmp_path, cards), target


@pytest.mark.parametrize(
    "context,long_titles,turns,method", [(16384, False, 12, "browse"), (32000, True, 12, "browse"), (65536, False, 13, "browse"), (16384, False, 16, "address")]
)
def test_last_card_through_real_runtime(tmp_path: Path, context: int, long_titles: bool, turns: int, method: str) -> None:
    path, target = _inventory(tmp_path, long_titles)
    starts = []
    question = "How do I install this package?"

    def complete(payload: dict, **_: object) -> dict:
        assert context_token_bound(payload) <= context
        prompt = json.loads(payload["messages"][1]["content"])
        assert prompt["question"] == question
        if len(payload["messages"]) == 2:
            starts.append(prompt)
            assert prompt["plan"]["browse_then_read_fits_turns"]
        data = json.loads(payload["messages"][-1]["content"])
        page = data.get("inventory_page") or data["tool_observation"]
        hit = next((c for c in page["cards"] if c.get("title") == "Installation"), None)
        if page.get("action") == "read":
            assert hit and hit["body"] == target["body"]
            action = {"action": "select", "selections": [{"id": hit["id"], **_selection(hit, question, hit["body"])}]}
        elif hit:
            if method == "address":
                assert page["total"] == 1
            action = {"action": "read", "ids": [hit["id"]]}
        elif method == "address":
            action = {"action": "address", "address": {"constraints": ["ИНСТРУКЦИЯ"]}, "offset": 0, "limit": 100}
        else:
            action = {"action": "browse", "offset": page["next_offset"], "limit": 100}
        return {
            "choices": [{"message": {"role": "assistant", "content": json.dumps(action)}, "finish_reason": "stop"}],
            "_era_transport": {"status": "completed", "model": payload["model"], "backend": "openai-compatible", "physical_attempts": 1},
        }

    runtime = _model(tmp_path, context, Mock(complete=complete))
    result = _query(QueryFABackend(path, completion=runtime, max_turns=turns), question)
    assert [c["id"] for c in result["materials"]] == [target["id"]]
    assert len(starts) == 2 and starts[0] == starts[1]
    assert result["fa_trace"]["plan"]["effective_turns"] == 12
    assert max(event["turn"] for event in result["fa_trace"]["turns"]) <= 12
    assert len(runtime.records) == result["retrieval_counts"]["addressing_model_requests"] <= 12


def test_last_runtime_slot_cannot_be_extended(tmp_path: Path) -> None:
    transport = Mock()
    runtime = _model(tmp_path, 32000, transport)
    request = dict(operation_id="q", turn=13, system="system", messages=[{"role": "user", "content": "hello"}])
    with pytest.raises(ModelRuntimeError, match="fa_invalid_request"):
        runtime(request, "era_query_verifier", time.time() + 30)
    assert not runtime.records and not transport.complete.called


@pytest.mark.parametrize("wrapped", [True, False])
def test_context_failure_is_never_charged_as_transport(tmp_path: Path, wrapped: bool) -> None:
    path = _publish(tmp_path, [_card(1, "Install.")])
    runtime = _model(tmp_path, 4096, Mock())

    def proxy(request: dict, purpose: str, deadline: float) -> object:
        return runtime(request, purpose, deadline)

    with pytest.raises(QueryFAError, match="fa_context_would_omit_history") as exc:
        _query(QueryFABackend(path, completion=proxy if wrapped else runtime))
    assert not runtime.records
    assert exc.value.retrieval_counts["addressing_model_requests"] == exc.value.retrieval_counts["provider_dispatches"] == 0
    assert "context" in exc.value.fa_trace["continuation"]


def test_oversized_verifier_stops_before_first_dispatch(tmp_path: Path) -> None:
    path = _publish(tmp_path, [_card(1, "Install.")])
    dispatch = Mock()
    with pytest.raises(QueryFAError, match="fa_context_would_omit_history"):
        _query(QueryFABackend(path, completion=dispatch, fits_request=lambda _, role: role == "era_query_fa"))
    dispatch.assert_not_called()


@pytest.mark.parametrize("stop", ["browse", "abstain"])
def test_partial_review_is_not_no_match(tmp_path: Path, stop: str) -> None:
    path, _ = _inventory(tmp_path)
    action = {"action": "browse", "offset": 5, "limit": 1} if stop == "browse" else {"action": "abstain", "reason": "No match on page."}
    complete = Mock(return_value=action)
    with pytest.raises(QueryFAError, match="fa_incomplete_inventory") as exc:
        _query(QueryFABackend(path, completion=complete, max_turns=4))
    assert 0 < exc.value.fa_trace["listed"]["fa"] < 120
    assert not exc.value.fa_trace["plan"]["browse_then_read_fits_turns"]
    assert safe_receipt({"schema": RECEIPT_SCHEMA, "reason": exc.value.code})["continuation"] == exc.value.fa_trace["continuation"]
    assert complete.call_count == (1 if stop == "browse" else 2)


@pytest.mark.parametrize(
    "word,actual,claim,support,ok",
    [
        ("+35", "−35", "35", "35", False),
        ("+35", "+35", "+35", "+35", True),
        ("−35", "−35", "−35", "−35", True),
        ("1.99", "1.02", "1", "1", False),
        ("3,01", "3,10", "3", "3", False),
        ("A-17", "B-17", "17", "17", False),
        ("A-17", "A-17", "A-17", "A-17", True),
        ("A-17", "B-17", "A-17", "B-17", False),
        ("+35", "−35", "+35", "−35", False),
        ("A-17", "A-17", "A", "A", False),
        ("в", "в", "в", "в", False),
        ("‘+’", "‘+’", "‘+’", "‘+’", True),
        ("„+“", "„+“", "„+“", "„+“", True),
        ("『+』", "『+』", "『+』", "『+』", True),
        ("«?»", "«!»", "Explain «?».", "Use «!».", False),
        ("请发布新版本", "现在发布新版本", "发布新版本", "发布新版本", True),
    ],
)
def test_complete_values(word: str, actual: str, claim: str, support: str, ok: bool) -> None:
    card = _card(1, f"Use {actual}.")
    reading = {card["id"]: _selection(card, claim, support)}
    result = select_query([card], f"Explain {word}.", semantic_selection=(reading, reading))
    assert bool(result["materials"]) == ok
    if not ok:
        assert result["outcome"] == "insufficient_semantic_evidence"


@pytest.mark.parametrize("reason,used", [("fa_context_would_omit_history", False), ("fa_incomplete_inventory", False), ("fa_provider_failure", True)])
def test_failed_clarification_retains_ambiguous_dispatch(reason: str, used: bool) -> None:
    db = Mock()
    child = {"request": {"parent_query_id": "parent"}, "receipt": {"reason": reason}}
    db.execute.side_effect = [[], [("failed", json.dumps(child))]]
    assert QueryOperations(db).clarification_used("s", "t", "parent") == used


def test_search_after_many_excluded_versions_and_long_prompts(cluster) -> None:
    cluster.execute(
        "INSERT INTO artifacts(id,kind,class_key,env,title,body,author_id,status,created_at,source_task_id) "
        "SELECT 'entry-'||s,'skill','topic.app','env','title','источник handbook','author','верифицированный',5,'task' FROM generate_series(1000,1300) s"
    )
    filler = " ".join("omit" + str(i) for i in range(30))
    for keyword in ("ИСТОЧНИК", "HANDBOOK"):
        for query in (keyword + " " + filler, filler + " " + keyword):
            found = fts.candidates(cluster, query, eligible=lambda row: row["id"] == "entry-1300", limit=4)
            assert [r["id"] for r in found] == ["entry-1300"]
