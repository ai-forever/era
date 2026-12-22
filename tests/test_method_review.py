"""An address needs independent, evidence-bound agreement before card lookup."""

from copy import deepcopy
from unittest.mock import patch
import json

import pytest

from era.core.situation_fragments import TaskFragments
from era.core.situation_schema import SituationEncodingError
from era.experience import memory_situation as situation, beacon
from era.experience.address_convention import ADDRESS_CONVENTION
from era.experience.memory_typing import BEACON_TYPING_SYSTEM
from era.experience.beacon_addressing import resolve_address


def _answer(text, terms=(), times=(), scope="owner"):
    f = TaskFragments(text, scope)

    def cite(v):
        return next(r["fragment_id"] for r in f.items if v in r["text"])

    return dict(
        schema="beacon-situation-encoding-v4",
        action_fragment_id=f.items[0]["fragment_id"],
        goal="send report",
        relation="sender to recipient",
        constraints=list(terms),
        coverage=[dict(item=x, fragment_id=cite(x)) for x in times],
        constraint_evidence=[dict(constraint=x, fragment_id=cite(x)) for x in terms],
        unresolved_discriminators=[],
        subquestions=[],
        requested_sources=[],
    )


def _pair(text, a, b, **kw):
    with patch.object(situation.llm, "ask_role_json", side_effect=[a, b]) as ask:
        try:
            return situation.resolve_situation(text, task_scope="owner", **kw)
        finally:
            assert ask.call_count == 2
            first, second = ask.call_args_list
            assert first.args[0] == "fa" and second.args[0] == "verifier"
            assert first.args[2] != second.args[2] and first.args[3] == second.args[3]
            assert all(ADDRESS_CONVENTION in prompt for prompt in (first.args[2], second.args[2], BEACON_TYPING_SYSTEM))
            assert first.kwargs == second.kwargs and not first.kwargs["repair_json"]
            assert json.loads(first.args[3]) == {"fragments": TaskFragments(text, "owner").items}


def paired(text, terms=(), times=(), **kw):
    answer = _answer(text, terms, times)
    return _pair(text, answer, deepcopy(answer), **kw)


def test_edition_bound_to_action_preserves_required_channel_and_scope():
    text = "Черновик можно прислать по email. Для итогового отчёта используйте Telegram."
    a = _answer(text, ["используйте Telegram"])
    a["action_fragment_id"] = a["constraint_evidence"][0]["fragment_id"]
    result = _pair(text, a, deepcopy(a))
    assert "итогового отчёта" in result["encoding_evidence"]["review"]["action"]["source_quote"]
    address = {"goal": "send report", "relation": "sender to recipient", "constraints": ["используйте telegram"]}
    cards = {
        "target": {"address": address},
        "loose": {"address": dict(address, constraints=[])},
        "draft": {"address": dict(address, constraints=["по email"])},
        "other": {"address": dict(address, goal="send revised report")},
    }
    assert resolve_address(result, cards)["artifact_ids"] == ["target"]
    del cards["target"]
    assert not resolve_address(result, cards)["artifact_ids"]
    with pytest.raises(SituationEncodingError, match="independent_readings_disagree"):
        _pair(text, a, dict(a, goal="send revised report"))


@pytest.mark.parametrize(
    "text",
    [
        "Найди памятку по хранению товара.",
        "Выбери справку по обработке заявок.",
        "Использование email остаётся на ваше усмотрение.",
        "You have permission to use email.",
        "Отправьте отчёт. Вчера его прислали в Telegram.",
        "通知の送信方法は任意です。",
    ],
)
def test_topic_or_permission_is_not_a_required_method(text):
    result = paired(text)
    assert not result["constraints"]
    assert beacon.normalize_situation(result) == result


@pytest.mark.parametrize(
    "text,term",
    [
        ("Отправьте справку по email.", "по email"),
        ("Пришлите отчёт в Telegram", "в Telegram"),
        ("Отправьте отчёт через Telegram сегодня", "через Telegram"),
        ("Send report via Matrix", "via Matrix"),
        ("Использование email остаётся на ваше усмотрение", "email"),
        ("You have permission to use email", "email"),
        ("Envoyez le rapport par télécopie.", "par télécopie"),
        ("Используйте Lumen для итоговой версии.", "Используйте Lumen"),
    ],
)
@pytest.mark.parametrize("first", [True, False])
def test_one_missing_or_extra_method_blocks_before_search(text, term, first):
    a, b = _answer(text, [term]), _answer(text)
    with pytest.raises(SituationEncodingError, match="independent_readings_disagree"), patch.object(situation, "_source_exclusions") as lookup:
        _pair(text, a if first else b, b if first else a)
    lookup.assert_not_called()


def test_agree_on_arbitrary_language_direction_and_bind_all_decisions():
    text = "Remettez le dossier par porteur avant midi."
    result = paired(text, ["par porteur"], ["avant midi"], constraints=["owner default"])
    assert result["constraints"] == ["owner default", "par porteur"] and result["coverage"] == ["avant midi"]
    assert beacon.normalize_situation(result) == result
    for value in ({"goal": "delete"}, {"relation": "other"}, {"coverage": []}, {"constraints": ["par porteur"]}):
        with pytest.raises(ValueError):
            beacon.normalize_situation({**result, **value})


@pytest.mark.parametrize(
    "kind", ["coverage", "constraints", "requested_sources", "subquestions", "goal", "relation", "unresolved_discriminators", "action_fragment_id"]
)
def test_order_independent_but_all_material_elements_must_agree(kind):
    text = "Send file Orders via email today. Notify manager."
    a = _answer(text, ["via email"], ["today"])
    b = deepcopy(a)
    fid = a["action_fragment_id"]
    if kind == "constraints":
        b["constraints"], b["constraint_evidence"] = [], []
    elif kind == "requested_sources":
        b[kind] = [dict(kind="file", name="Orders", fragment_id=fid)]
    elif kind == "subquestions":
        b[kind] = [dict(goal="notify", relation="manager", constraints=[], fragment_id=fid)]
    elif kind == "unresolved_discriminators":
        b[kind] = [dict(feature="Orders", fragment_id=fid)]
    elif kind == "action_fragment_id":
        b[kind] = TaskFragments(text, "owner").items[1]["fragment_id"]
    else:
        b[kind] = [] if kind == "coverage" else "other"
    with pytest.raises(SituationEncodingError, match="independent_readings_disagree") as caught:
        _pair(text, a, b)
    expected = {"action_fragment_id": "action", "requested_sources": "sources"}.get(kind, kind)
    assert caught.value.disagreement_fields == (expected,)


def test_same_format_in_input_and_output_cannot_move_evidence():
    text = "Read XML. Return XML."
    first = _answer(text, ["XML"])
    second = deepcopy(first)
    second["constraint_evidence"][0]["fragment_id"] = TaskFragments(text, "owner").items[1]["fragment_id"]
    with pytest.raises(SituationEncodingError) as caught:
        _pair(text, first, second)
    assert caught.value.disagreement_fields == ("constraints",)


def test_conflicting_channel_polarity_and_deadline_have_only_field_names():
    text = "Send report via Relay before noon."
    first = _answer(text, ["via Relay"], ["before noon"])
    first["constraint_evidence"][0].update(channel="Relay", mode="required")
    second = deepcopy(first)
    second["constraint_evidence"][0]["mode"] = "forbidden"
    second["coverage"] = []
    for a, b in ((first, second), (second, first)):
        with pytest.raises(SituationEncodingError) as caught:
            _pair(text, a, b)
        assert caught.value.disagreement_fields == ("channels", "coverage")


@pytest.mark.parametrize("bad", [[], ["foo"], ["goal", "goal"], ["relation", "goal"], [None], [["goal"]], "goal"])
def test_disagreement_diagnostics_cannot_contain_free_text(bad):
    from era.core.situation_schema import valid_disagreement_fields

    assert not valid_disagreement_fields(bad)


def test_one_pair_for_different_order_and_preserve_negated_phrase():
    text = "Use channel X, do not use channel Y."
    a = _answer(text, ["Use channel X", "do not use channel Y"])
    b = deepcopy(a)
    b["constraints"].reverse()
    b["constraint_evidence"].reverse()
    out = _pair(text, a, b)
    assert out["constraints"] == ["do not use channel y", "use channel x"]


@pytest.mark.parametrize("case", ["scope", "ordinal", "missing", "not_literal", "duplicate", "other_type", "revision", "offset", "time", "extra", "schema"])
def test_identical_wrong_structures_are_not_evidence(case):
    text = "By email or by email today?"
    a = _answer(text, ["email"])
    row = a["constraint_evidence"][0]
    fid = row["fragment_id"]
    row["fragment_id"] += "@2"
    if case == "scope":
        row["fragment_id"] = TaskFragments(text, "other").items[0]["fragment_id"] + "@2"
    elif case == "ordinal":
        row["fragment_id"] = fid + "@0"
    elif case == "missing":
        row["fragment_id"] = fid
    elif case == "not_literal":
        a["constraints"] = ["mail"]
        row["constraint"] = "mail"
    elif case == "duplicate":
        a["constraint_evidence"] *= 2
    elif case == "other_type":
        a["constraints"] = [None]
    elif case == "revision":
        a["action_fragment_id"] = TaskFragments(text + " X", "owner").items[0]["fragment_id"]
    elif case == "offset":
        row["fragment_id"] = fid + "@3"
    elif case == "time":
        a["coverage"] = [dict(item="Friday", fragment_id=fid)]
    elif case == "extra":
        a["address"] = {}
    elif case == "schema":
        a["schema"] = "beacon-situation-encoding-v3"
    with pytest.raises(SituationEncodingError):
        _pair(text, a, deepcopy(a))


def test_equal_words_in_one_fragment_have_distinct_positions():
    text = "Earlier email, now email."
    a = _answer(text, ["email"])
    b = deepcopy(a)
    a["constraint_evidence"][0]["fragment_id"] += "@1"
    b["constraint_evidence"][0]["fragment_id"] += "@2"
    with pytest.raises(SituationEncodingError, match="independent_readings_disagree"):
        _pair(text, a, b)
    good = _pair(text, b, b)
    assert good["encoding_evidence"]["constraint_evidence"][0]["match_start"] == text.rindex("email")
    bad = deepcopy(good)
    bad["encoding_evidence"]["review"]["verifier"] = "0" * 64
    with pytest.raises(ValueError):
        beacon.normalize_situation(bad)
