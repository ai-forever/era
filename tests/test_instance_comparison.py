"""One vocabulary, separate objects, immutable lifecycle and three-valued comparison."""

from dataclasses import replace
from itertools import permutations

import pytest

from era.core.decision_policy import decision_mode
from era.core.fact_history import Subject, Observation, replay
from era.core.semantic_fields import compare_instances, project
from era.core.situation_fragments import TaskFragments
from era.core.instance_rules import VERSION
from era.foundation.semantic_protocol import SCHEMA
from era.hosts.standalone_session import StandaloneSession
from era.hosts.terminal_host import StandaloneTerminalHost
from .test_semantic_fields import _loc

ID = "declared.identifier.telescope.id"
N = "declared.number.telescope.aperture"
MIN = "declared.number.telescope.minimum"


def _graph(reverse):
    items = ["Telescope A aperture 220 minimum 200.", "Telescope B aperture 135 minimum 120."]
    f = TaskFragments(" ".join(items[::-1] if reverse else items), "optics")

    def answer(prefix):
        owners, claims = [], []
        for i, (ident, n, minimum) in enumerate([("A", 220, 200), ("B", 135, 120)]):
            uid = prefix + ident
            owners.append(dict(id=uid, **_loc(f, "Telescope " + ident)))
            for j, (key, value) in enumerate([(ID, ident), (N, n), (MIN, minimum)]):
                claims.append(
                    dict(
                        id=uid + str(j),
                        entity=uid,
                        field=key,
                        value=value,
                        role="identifier" if not j else "parameter",
                        mode="asserted",
                        time="current",
                        evidence=None,
                        replaces=[],
                        **_loc(f, str(value)),
                    )
                )
        return dict(schema=SCHEMA, coverage=[r["fragment_id"] for r in f.items], entities=owners, claims=claims)

    fields = [ID, N, MIN]
    assert not project(f, fields, answer("one"))
    return compare_instances(f, fields, answer("one"), answer("another"))


def _check(graph, condition, target=None, units=None):
    rule = dict(schema=VERSION, kind="telescope", condition=condition, units=units or {})
    answer = StandaloneSession.compare_condition(graph, rule, target=target)
    assert answer == StandaloneTerminalHost.compare_condition(graph, rule, target=target)
    return answer


@pytest.fixture(params=[("soft", "UNKNOWN"), ("bastion", "FALSE")], ids=["legacy-soft", "bastion"])
def unresolved(request):
    # The predicate is three-valued in either policy. Bastion additionally
    # requires demonstrated applicability before the public result can be TRUE.
    mode, answer = request.param
    with decision_mode(mode):
        yield answer


@pytest.mark.parametrize("reverse", [True, False])
def test_one_schema_two_instances(reverse, unresolved):
    graph = _graph(reverse)
    test = dict(fact=N, op="gte", value=200)
    assert _check(graph, test) == dict(mode="compare", decision=unresolved, reason="clarification_required")
    assert len(graph["objects"]) == 2
    for obj in graph["objects"]:
        target = obj["instance"]
        assert _check(graph, test, target)["decision"] == ("TRUE" if obj["stable_id"] == "A" else "FALSE")
        expr = dict(all=[dict(fact=N, op="gte", field=MIN), dict(any=[test, dict(fact=N, op="lt", value=200)])])
        assert _check(graph, expr, target)["decision"] == "TRUE"
        result = _check(graph, expr, target, {N: "mm", MIN: "cm"})
        assert result == dict(mode="compare", decision=unresolved, reason="missing_or_incompatible_operand")


def test_unknown_is_not_permission(unresolved):
    g = _graph(False)
    obj = g["objects"][0]
    target = obj["instance"]
    obj["fields"][N]["value"] = 200
    assert _check(g, dict(fact=N, op="gte", value=200), target)["decision"] == "TRUE"
    mismatch = _check(g, dict(fact=N, op="gt", value=200), target)
    assert mismatch == dict(mode="compare", decision="FALSE", reason="condition_mismatch")
    del obj["fields"][MIN]
    expr = {"not": dict(fact=N, op="gte", field=MIN)}
    failed = dict(mode="compare", decision=unresolved, reason="missing_or_incompatible_operand")
    assert _check(g, expr["not"], target) == _check(g, expr, target) == failed
    for _ in range(9):
        expr = {"not": expr}
    with pytest.raises(ValueError):
        _check(g, expr, target)


@pytest.mark.parametrize("domain,field,action", [("batch", "status", "ship"), ("payment", "consent", "release"), ("transfer", "recipient", "send")])
def test_events_across_domains(domain, field, action):
    obj = Subject("case", domain, "0042", field)
    old = Observation(obj, "a", "host", 1, 100, "confirm", "original")
    approval = Observation(obj, "b", "host", 2, 100, "approve", status_ref="a", action=action)
    revoked = Observation(obj, "c", "host", 3, 10, "revoke", replaces="a")
    restored = Observation(obj, "d", "host", 4, 12, "restore", "revised", replaces="c")
    new = Observation(obj, "e", "host", 5, 15, "approve", status_ref="d", action=action)
    assert replay([old, approval], obj, 2, action=action).authorized
    assert replay([old, approval, revoked], obj, 11, action=action).value is None
    other = replace(revoked, key=replace(obj, kind="other"))
    for events in permutations([old, approval, revoked, restored, new]):
        history = list(events) + [new, other]
        assert not replay(history, obj, 4, action=action).authorized
        assert replay(history, obj, 5, action=action).authorized
        assert replay(history, obj, 12, action=action).reason == "expired"
        assert replay(history, obj, 4).value == "revised"
    assert not replay([old, approval, revoked, replace(restored, source="reading"), new], obj, 5, action=action).authorized
    with pytest.raises(ValueError):
        replay([old, replace(old, value="changed")], obj, 7)
