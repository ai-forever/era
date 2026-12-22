"""Reference eligibility cannot turn incomplete execution semantics into an action plan."""

from __future__ import annotations

from copy import deepcopy
import json

import pytest

from era.core.scoped_catalog import prove
from era.core.situation_fragments import TaskFragments
from era.core.situation_schema import DUAL_SCHEMA, SCOPED_POLICY, SituationEncodingError, valid_catalog_evidence
from era.experience import memory_situation
from era.foundation.runtime_io import digest

TASK = "Collect the totals in SkyDesk. Prepare the separate summary in LogBook."
SCOPE = digest(["group", "session", "task"])


def fixture(text=TASK, scope=SCOPE):
    f = TaskFragments(text, scope)
    a, b = (r["fragment_id"] for r in f.items)
    first = dict(
        schema=DUAL_SCHEMA,
        action_fragment_id=a,
        goal="collect totals",
        relation="agent for requester",
        constraints=["in SkyDesk", "in LogBook"],
        constraint_evidence=[dict(constraint="in SkyDesk", fragment_id=a), dict(constraint="in LogBook", fragment_id=b)],
        subquestions=[
            dict(goal="collect totals", relation="agent for requester", fragment_id=a, constraints=["in SkyDesk"]),
            dict(goal="prepare summary", relation="agent for requester", fragment_id=b, constraints=["in LogBook"]),
        ],
        requested_sources=[],
        coverage=[],
        unresolved_discriminators=[],
    )
    second = deepcopy(first)
    second["relation"] = "reviewer for manager"
    target = dict(decision="public_catalogs", targets=[dict(name="SkyDesk", fragment_id=a), dict(name="LogBook", fragment_id=b)])
    return f, first, second, target


@pytest.mark.parametrize("ungrounded", [True, False])
@pytest.mark.parametrize("verdict", ["ok", "disagree", "abstain"])
def test_full_review(monkeypatch, ungrounded, verdict):
    f, x, y, answer = fixture()
    if ungrounded:
        x["subquestions"][1]["fragment_id"] = f.items[0]["fragment_id"]
    calls = []

    def ask(role, model, system, user, *, repair_json, response_format):
        calls.append((role, user))
        assert not repair_json and model == "fast"
        if len(calls) < 3:
            return deepcopy(x if role == "fa" else y)
        assert json.loads(user) == {"fragments": f.items}
        assert response_format["json_schema"]["name"] == "era_scoped_public_apps_v1"
        assert "[SCOPED PUBLIC APPS]" in system
        if verdict == "abstain" or (role == "verifier" and verdict == "disagree"):
            return dict(decision="abstain", targets=[])
        return deepcopy(answer)

    monkeypatch.setattr(memory_situation.llm, "ask_role_json", ask)
    with pytest.raises(SituationEncodingError) as raised:
        memory_situation.resolve_situation(TASK, task_scope=SCOPE)
    exc = raised.value
    assert str(exc) == ("ungrounded_subquestion_constraint" if ungrounded else "independent_readings_disagree")
    assert [r for r, _ in calls] == ["fa", "verifier", "fa", "verifier"]
    assert calls[0][1] == calls[1][1] and calls[2][1] == calls[3][1]
    assert exc.response_sha256 == digest([x, y])
    if verdict != "ok":
        assert exc.catalog_evidence is None
        return
    assert exc.catalog_evidence == dict(
        policy=SCOPED_POLICY,
        apps=["logbook", "skydesk"],
        task_sha256=f.task_sha256,
        scope_sha256=SCOPE,
        target_review_sha256=digest([SCOPED_POLICY, SCOPE, f.task_sha256, [answer, answer]]),
    )
    failure = dict(error_code="unsupported_situation" if ungrounded else "independent_readings_disagree", catalog_evidence=exc.catalog_evidence)
    if not ungrounded:
        failure.update(disagreement_fields=list(exc.disagreement_fields))
    assert valid_catalog_evidence(failure)
    for k in exc.catalog_evidence:
        bad = deepcopy(failure)
        del bad["catalog_evidence"][k]
        assert not valid_catalog_evidence(bad)
    for bad_apps in ([], ["skydesk"], ["logbook", "logbook"], ["SkyDesk", "a"], ["a", "b", 1], ["b", "a"]):
        assert not valid_catalog_evidence(dict(failure, catalog_evidence=dict(exc.catalog_evidence, apps=bad_apps)))
    assert not valid_catalog_evidence(dict(failure, error_code="response_schema"))
    assert not valid_catalog_evidence(dict(failure, disagreement_fields=["sources"]))


def error():
    err = SituationEncodingError("independent_readings_disagree")
    err.disagreement_fields = ("relation",)
    return err


@pytest.mark.parametrize(
    "invalid",
    ["bad_source", "invented", "new_detail", "action", "one", "ambiguous", "forbidden", "replaced", "fake_fragment", "unresolved", "unknown", "bad_roles"],
)
def test_must_abstain_before_extra_calls(invalid):
    f, a, b, _ = fixture()
    err = error()
    if invalid == "bad_source":
        b["requested_sources"].append({"name": "SkyDesk"})
    elif invalid == "invented":
        b["constraints"][0] = "in Other"
    elif invalid == "new_detail":
        b["subquestions"][0]["constraints"].append("as guest")
    elif invalid == "action":
        b["action_fragment_id"] = f.items[1]["fragment_id"]
    elif invalid == "one":
        b["subquestions"].pop()
    elif invalid == "ambiguous":
        b["constraint_evidence"][0].update(channel="absent", mode="required")
    elif invalid == "forbidden":
        b["constraint_evidence"][0].update(channel="SkyDesk", mode="forbidden")
    elif invalid == "replaced":
        err.disagreement_fields = ("sources",)
    elif invalid == "fake_fragment":
        b["subquestions"][1]["fragment_id"] = "unknown"
    elif invalid == "unresolved":
        b["unresolved_discriminators"].append({})
    elif invalid == "unknown":
        err = SituationEncodingError("unknown_situation_fragment")
    elif invalid == "bad_roles":
        b["relation"] = ""
    assert prove(f, SCOPE, {}, a, b, err, lambda *_: pytest.fail("unnecessary call")) is None


@pytest.mark.parametrize("word", ["do not", "Never", "Either", "only", "without", "optional", "не", "кроме", "либо"])
def test_veto(word):
    f, a, b, _ = fixture(word + " " + TASK)
    assert prove(f, SCOPE, {}, a, b, error(), lambda *_: pytest.fail("restriction")) is None


@pytest.mark.parametrize(
    "key", ["constraints", "source_conflicts", "unresolved_discriminators", "batch_restriction", "selected_address", "route_choices", "facts"]
)
def test_owner_fences(key):
    f, a, b, _ = fixture()
    assert prove(f, SCOPE, {key: {"source.app.id": "unrelated"}}, a, b, error(), lambda *_: pytest.fail("owner policy")) is None


@pytest.mark.parametrize("bad", ["one", "reordered", "duplicate", "invented", "case", "extra", "unrelated", "wrong_fragment", "wrong_decision", "ungrounded"])
def test_unusable_votes(bad):
    f, a, b, out = fixture()
    rows = out["targets"]
    if bad == "one":
        rows.pop()
    elif bad == "reordered":
        rows.reverse()
    elif bad == "duplicate":
        rows[1] = rows[0]
    elif bad == "invented":
        rows[0]["name"] = "Missing"
    elif bad == "case":
        rows[0]["name"] = "skydesk"
    elif bad == "extra":
        rows[0]["code"] = "unknown"
    elif bad == "unrelated":
        rows[0]["name"] = "totals"
    elif bad == "wrong_fragment":
        rows[0]["fragment_id"] = rows[1]["fragment_id"]
    elif bad == "wrong_decision":
        out["decision"] = "abstain"
    elif bad == "ungrounded":
        rows[0]["fragment_id"] = "unknown"
    assert prove(f, SCOPE, {}, a, b, error(), lambda *_: out) is None
