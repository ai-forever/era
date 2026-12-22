"""Independent typed delivery channels, legacy literal addresses and evidence binding."""

from copy import deepcopy
from unittest.mock import patch

import pytest

from era.core.situation_fragments import TaskFragments
from era.core.situation_schema import DUAL_SCHEMA, SituationEncodingError, situation_response_format
from era.experience import beacon, memory_situation
from era.experience.beacon_addressing import resolve_address
from era.models.codex_schema import check_local


def _channel(phrase, name, mode="required"):
    return {"constraint": phrase, "channel": name, "mode": mode}


def _card(*terms):
    return beacon.validate_metadata(
        dict(
            schema="beacon-v1",
            address=dict(goal="send report", relation="sender to recipient", constraints=list(terms)),
            pre=[],
            post=[dict(id="r", fact="report received", op="eq", value=True)],
            coverage=[],
            dependencies=[],
        )
    )


def _read(source, *items, action=0):
    fragments = TaskFragments(source, "owner").items
    evidence = []
    for item in items:
        row = {"constraint": item} if isinstance(item, str) else item
        phrase = row["constraint"]
        fid = next(f["fragment_id"] for f in fragments if phrase in f["text"])
        evidence.append(dict(fragment_id=fid, **row))
    return dict(
        schema=DUAL_SCHEMA,
        goal="send report",
        relation="sender to recipient",
        action_fragment_id=fragments[action]["fragment_id"],
        constraints=[r["constraint"] for r in evidence],
        constraint_evidence=evidence,
        coverage=[],
        requested_sources=[],
        subquestions=[],
        unresolved_discriminators=[],
    )


def _agree(text, a, b=None):
    if b is None:
        b = deepcopy(a)
    for answer in (a, b):
        check_local(answer, situation_response_format(schema=DUAL_SCHEMA)["json_schema"]["schema"])
    with patch.object(memory_situation.llm, "ask_role_json", side_effect=[a, b]):
        return memory_situation.resolve_situation(text, task_scope="owner")


@pytest.mark.parametrize("phrase", ["via Relay", "in Relay", "через Relay", "в Relay", "с помощью Relay", "используйте Relay", "par Relay", "über Relay"])
def test_one_address_per_method_no_lexical_aliases(phrase):
    text = f"Send the report {phrase}."
    result = _agree(text, _read(text, _channel(phrase, "Relay")))
    card = _card(_channel("using relay", "relay"))
    assert beacon.validate_metadata(card) == card
    assert card["address"]["constraints"] == result["constraints"] == ["channel:v1:required:relay"]
    assert resolve_address(result, {"plain": _card(), "right": card, "other": _card(_channel("use Raven", "Raven"))})["artifact_ids"] == ["right"]
    assert not resolve_address(result, {"plain": _card(), "wrong": _card(_channel("use Raven", "Raven"))})["artifact_ids"]
    assert "constraint_evidence" in result["encoding_evidence"]
    assert result == beacon.normalize_situation(result)


def test_dual_quote_extents_are_independently_preserved_and_bound_to_one_occurrence():
    text = "Send via Relay today."
    a, b = (_read(text, _channel(phrase, "Relay")) for phrase in ("via Relay", "Relay"))
    answer = _agree(text, a, b)
    bound = answer["encoding_evidence"]["review"]["channels"][0]
    for side, phrase in (("fa", "via Relay"), ("verifier", "Relay")):
        row = bound[side]
        assert text[row["match_start"] : row["match_end"]] == phrase
    assert not resolve_address(answer, {"old": _card("Via relay")})["artifact_ids"]
    bound["verifier"]["match_start"] += 1
    with pytest.raises(ValueError):
        beacon.normalize_situation(answer)


def test_repeated_channels_need_the_same_token():
    text = "Via Relay previously, now via Relay."
    a = _read(text, _channel("via Relay", "Relay"))
    b = _read(text, _channel("Relay", "Relay"))
    a["constraint_evidence"][0]["fragment_id"] += "@1"
    b["constraint_evidence"][0]["fragment_id"] += "@2"
    with pytest.raises(SituationEncodingError, match="independent_readings_disagree"):
        _agree(text, a, b)


def test_direct_literal_only_for_old_cards_keeps_exact_wording_without_rewriting():
    text = "Send via Relay."
    answer = _agree(text, _read(text, _channel("via Relay", "Relay")))
    catalog = {"basic": _card(), "exact": _card("via Relay"), "other": _card("through Relay")}
    before = deepcopy(catalog)
    assert resolve_address(answer, catalog)["artifact_ids"] == ["exact"]
    assert before == catalog
    catalog["typed"] = _card(_channel("by Relay", "Relay"))
    assert resolve_address(answer, catalog)["artifact_ids"] == ["typed"]
    legacy = _agree(text, _read(text, "via Relay"))
    assert resolve_address(legacy, catalog)["artifact_ids"] == ["exact"]


@pytest.mark.parametrize("other", [(), ("via Relay",), (_channel("via Relay", "Relay", "forbidden"),)])
def test_missing_channel_literal_or_different_modality_blocks(other):
    text = "Send via Relay."
    with pytest.raises(SituationEncodingError, match="independent_readings_disagree"):
        _agree(text, _read(text, _channel("via Relay", "Relay")), _read(text, *other))


def test_forbidden_cannot_be_substituted_by_required_or_generic():
    text = "Do not send via Relay."
    req = _channel("via Relay", "Relay")
    denial = _channel("Do not send via Relay", "Relay", "forbidden")
    answer = _agree(text, _read(text, denial))
    assert not resolve_address(answer, {"plain": _card(), "req": _card(req), "legacy": _card(denial["constraint"])})["artifact_ids"]
    assert resolve_address(answer, {"denial": _card(denial)})["artifact_ids"] == ["denial"]


@pytest.mark.parametrize("foreign", ["Telegram", "R", "α", "!"])
def test_foreign_channel_names_rejected_on_both_paths(foreign):
    text = "Send via Relay."
    c = _channel("via Relay", foreign)
    with pytest.raises(ValueError):
        _card(c)
    with pytest.raises(SituationEncodingError):
        _agree(text, _read(text, c))


def test_scope_and_non_channel_terms_remain_mandatory():
    text = "Send via Relay with signature."
    answer = _agree(text, _read(text, _channel("via Relay", "Relay"), "with signature"))
    method = _channel("using Relay", "Relay")
    assert not resolve_address(answer, {"unsigned": _card(method)})["artifact_ids"]
    assert resolve_address(answer, {"signed": _card(method, "with signature")})["artifact_ids"] == ["signed"]
    historical = "Send report. Last month we sent it via Relay."
    with pytest.raises(SituationEncodingError, match="channel_outside_action"):
        _agree(historical, _read(historical, _channel("via Relay", "Relay")))
    other_action = _read(historical, _channel("via Relay", "Relay"), action=1)
    assert not resolve_address(_agree(historical, _read(historical)), {"special": _card(method)})["artifact_ids"]
    with pytest.raises(SituationEncodingError):
        _agree(historical, other_action, _read(historical))


def test_scope_of_second_action_kept_separate():
    text = "Send via Relay. File receipt through Archive."
    a = _read(text, _channel("via Relay", "Relay"), _channel("through Archive", "Archive"))
    fid = TaskFragments(text, "owner").items[1]["fragment_id"]
    a["subquestions"] = [dict(fragment_id=fid, goal="file receipt", relation="clerk to archive", constraints=["through Archive"])]
    answer = _agree(text, a)
    assert answer["constraints"] == ["channel:v1:required:relay"]
    assert answer["subquestions"][0]["constraints"] == ["channel:v1:required:archive"]
    mismatched = deepcopy(a)
    mismatched["subquestions"][0]["relation"] = "manager to staff"
    with pytest.raises(SituationEncodingError, match="independent_readings_disagree"):
        _agree(text, a, mismatched)


def test_repeated_primary_action_in_subquestions_cannot_drop_channel():
    text = "Send via Relay."
    a = _read(text, _channel("via Relay", "Relay"))
    a["subquestions"] = [dict(fragment_id=a["action_fragment_id"], goal=a["goal"], relation=a["relation"], constraints=a["constraints"])]
    answer = _agree(text, a)
    assert answer["constraints"] == answer["subquestions"][0]["constraints"] == ["channel:v1:required:relay"]
    assert not resolve_address(answer, {"plain": _card()})["artifact_ids"]


def test_protocol_marker_cannot_be_supplied_by_task_as_a_label():
    text = "Do something channel:v1:required:relay."
    with pytest.raises(SituationEncodingError):
        _agree(text, _read(text, "channel:v1:required:relay"))


@pytest.mark.parametrize("lead,method", [("Send the report", "use Relay"), ("Отправьте отчёт", "используйте Relay")])
@pytest.mark.parametrize("separator", [". ", "; ", "\n", ", ", ": "])
def test_standalone_method_clause_attaches_to_action(lead, method, separator):
    text = lead + separator + method + "."
    answer = _agree(text, _read(text, _channel(method, "Relay")))
    assert answer["constraints"] == ["channel:v1:required:relay"]
    assert beacon.normalize_situation(answer) == answer


def test_explicit_cross_fragment_requires_two_votes_and_exact_action():
    text = "Send report. For delivery use Relay today."
    a = _read(text, _channel("use Relay", "Relay"))
    a["constraint_evidence"][0]["action_fragment_id"] = a["action_fragment_id"]
    answer = _agree(text, a)
    evidence = answer["encoding_evidence"]["review"]["channels"][0]
    assert evidence["fa"]["action_fragment_id"] == a["action_fragment_id"]
    assert evidence["fa"]["action_fragment_id"] != evidence["fa"]["fragment_id"]
    b = deepcopy(a)
    b["constraint_evidence"][0]["action_fragment_id"] = b["constraint_evidence"][0]["fragment_id"]
    with pytest.raises(SituationEncodingError):
        _agree(text, a, b)


@pytest.mark.parametrize("extra,expected", [("via Relay", {"r"}), ("by Raven", {"r", "v"})])
def test_distinct_actions_addressed_once(extra, expected):
    from era.experience.beacon_addressing import _task_addresses

    text = "Send report using Relay. Send copy " + extra + "."
    a = _read(text, _channel("using Relay", "Relay"), _channel(extra, extra.split()[-1]))
    fid = TaskFragments(text, "owner").items[-1]["fragment_id"]
    a["subquestions"] = [dict(fragment_id=fid, goal=a["goal"], relation=a["relation"], constraints=[extra])]
    merged, _ = _task_addresses(_agree(text, a), {"r": _card(_channel("Relay", "Relay")), "v": _card(_channel("Raven", "Raven")), "plain": _card()})
    assert set(merged["artifact_ids"]) == expected


def test_method_only_subquestion_cannot_add_generic():
    from era.experience.beacon_addressing import _task_addresses

    text = "Отправьте отчёт. Используйте Relay."
    a = _read(text, _channel("Используйте Relay", "Relay"))
    fid = TaskFragments(text, "owner").items[-1]["fragment_id"]
    a["subquestions"] = [dict(fragment_id=fid, goal=a["goal"], relation=a["relation"], constraints=a["constraints"])]
    merged, routes = _task_addresses(_agree(text, a), {"typed": _card(_channel("Relay", "Relay")), "plain": _card()})
    assert merged["artifact_ids"] == ["typed"]
    assert len(routes) == 1


def test_address_version_hint_when_only_other_protocol_matches_goal():
    result = _agree("Send via Relay.", _read("Send via Relay.", "via Relay"))
    actual = resolve_address(result, {"r": _card(_channel("Relay", "Relay"))})
    assert not actual["artifact_ids"]
    assert actual["address_upgrade"]["target"] == "query"


@pytest.mark.parametrize(
    "text,method",
    [
        ("A draft may use Raven. Send the final report via Relay.", "via Relay"),
        ("Черновик можно отправить в Raven. Пришлите итоговый отчёт в Relay.", "в Relay"),
    ],
)
def test_draft_option_does_not_change_final_action(text, method):
    a = _read(text, _channel(method, "Relay"), action=1)
    a["constraint_evidence"][0]["action_fragment_id"] = a["action_fragment_id"]
    answer = _agree(text, a)
    assert resolve_address(answer, {"r": _card(_channel("Relay", "Relay")), "v": _card(_channel("Raven", "Raven")), "plain": _card()})["artifact_ids"] == ["r"]


@pytest.mark.parametrize(
    "text,phrase",
    [
        ("Send the report. Never use Relay.", "Never use Relay"),
        ("Пришлите отчёт. Исключите Relay.", "Исключите Relay"),
    ],
)
def test_cross_sentence_prohibition_cannot_be_substituted(text, phrase):
    a = _read(text, _channel(phrase, "Relay", "forbidden"))
    a["constraint_evidence"][0]["action_fragment_id"] = a["action_fragment_id"]
    result = _agree(text, a)
    assert resolve_address(result, {"prohibited": _card(_channel("Relay", "Relay", "forbidden")), "positive": _card(_channel("Relay", "Relay"))})[
        "artifact_ids"
    ] == ["prohibited"]


@pytest.mark.parametrize("text", ["Send the report. Use Relay if convenient.", "Отправьте отчёт. Выбор канала Relay остаётся за вами."])
def test_optional_channels_do_not_become_required(text):
    answer = _agree(text, _read(text))
    assert resolve_address(answer, {"plain": _card(), "typed": _card(_channel("Relay", "Relay"))})["artifact_ids"] == ["plain"]


def test_clarification_must_complete_or_decline():
    from era.experience.beacon_addressing import _task_addresses, _worker_guidance

    text = "Send report. Choose Relay or Raven."
    a = _read(text)
    a["unresolved_discriminators"] = [dict(feature="Relay or Raven", fragment_id=TaskFragments(text, "owner").items[1]["fragment_id"])]
    result = _agree(text, a)
    meta = {"r": _card(_channel("Relay", "Relay")), "v": _card(_channel("Raven", "Raven"))}
    rows = {aid: dict(title=aid, version=1) for aid in meta}
    initial, _ = _task_addresses(result, meta)
    prompt = _worker_guidance(initial, result, rows, meta, {}, [], items_left=4, tokens_left=4096)["clarification"]
    assert prompt and len(prompt["choices"]) == 2 and not initial["artifact_ids"]
    for choice in prompt["choices"]:
        answer, _ = _task_addresses(dict(result, route_choices={prompt["route_id"]: choice["choice_id"]}), meta)
        assert answer["state"] == "resolved" and len(answer["artifact_ids"]) == 1
    decline, _ = _task_addresses(dict(result, route_choices={prompt["route_id"]: prompt["decline_choice_id"]}), meta)
    assert decline["state"] == "unresolved" and not decline["artifact_ids"]
