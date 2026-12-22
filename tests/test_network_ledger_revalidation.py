"""Verify the complete ledger projection and bounded revalidation against an isolated owner."""

from itertools import permutations
import json
import time
from types import SimpleNamespace

import pytest

from era.core.evidence_policy import minimum_evidence, permits
from era.experience.fact_trust import resolve
from era.foundation.runtime_io import digest
from era.hosts import fact_origins as registry
from era.storage.pg import PgConnection
from tests import test_network_fact_attribution as prior
from tests.test_fact_trust_calibration import _card

profile = prior.profile
pytestmark = prior.pytestmark


def test_relabel_and_order_have_no_vote(profile):
    owner = prior.lab._owner(profile[0])
    now = time.time()
    for case in ("conflict", "same", "control"):
        outcomes = set()
        for order in permutations(range(3)):
            for reverse in (False, True):
                labels = sorted(map(digest, ("first", "second", "third")))
                r, s, t = (labels[i] for i in order)
                net = SimpleNamespace(db=owner.db, owner=owner.owner, namespace="test", sid=case + str(order) + ("reverse" if reverse else "forward"))
                c1 = "Orion was in Lima 2031."
                c2 = "Orion was in Quito 2031." if case == "conflict" else "Other reference. Orion was in Lima 2031."
                a = _card("A", report=c1)
                b = _card("B", "Quito" if case == "conflict" else "Lima", report=c2)
                bindings = [(a, c1), (b, c2)]
                rows = [(0, r, c1), (0, s, c1), (1, r, c2 if case == "conflict" else c1), (1, t, "Independently observed: " + c2)]
                if case == "control":
                    rows = [rows[0], rows[3]]
                for i, root, text in reversed(rows) if reverse else rows:
                    card, quote = bindings[i]
                    registry.register(net, card["claim"]["statement"], quote, root_sha256=root, observed_at=now, valid_until=now + 3600, observation=text)
                cards = [dict(c, origins=registry.for_statement(net, c["claim"]["statement"], q)) for c, q in bindings]
                verdict = resolve(cards, owner_evidence=registry.checked(cards))
                passes = []
                for level in ("probable", "supported", "confirmed"):
                    with minimum_evidence(level):
                        passes.append(permits(verdict["state"], verdict["diagnostics"]))
                diagnostics = verdict["diagnostics"]
                outcomes.add((verdict["state"], tuple(verdict["ids"]), diagnostics["supporting_lineages"], diagnostics["independent_roots"], tuple(passes)))
        if case == "conflict":
            assert outcomes == {("attributed", ("B",), 1, 1, (True, True, False))}
        else:
            assert outcomes == {("confirmed", ("A", "B"), 2, 1 if case == "same" else 2, (True, True, True))}


def test_terminal_punctuation_is_not_independent_or_a_change_to_citations(profile):
    net = prior.lab._owner(profile[0])
    now = time.time()
    statement = "Mass 1.2 kg on instrument A-12."
    for i, observation in enumerate((statement, statement[:-1], statement.upper() + "!", "Mass 12 kg on instrument A-12.", "Mass 1.2 kg on instrument A12.")):
        registry.register(net, statement, statement, root_sha256=digest(i), observed_at=now, valid_until=now + 600, observation=observation)
        assert len(registry.for_statement(net, statement, statement)) == max(1, i - 1)
    assert not registry.for_statement(net, statement, statement[:-1])


def test_observation_identity_is_precise_but_shared_renderings_alone_do_not_authenticate(profile):
    net = prior.lab._owner(profile[0])
    now = time.time()
    card = _card("A")
    text = card["claim"]["statement"]
    quote = "log entry A"
    first = digest("first")
    registry.register(net, text, quote, root_sha256=first, observed_at=now - 3, valid_until=now + 600)
    registry.register(net, text, quote, root_sha256=first, observed_at=now - 2, valid_until=now + 600, observation=text)
    (proof,) = registry.for_statement(net, text, quote)
    assert proof["observation_sha256"] == digest(text.casefold())
    assert proof["observation_group_sha256"] == digest(text[:-1].casefold())
    with pytest.raises(ValueError, match="stale_fact_origin"):
        registry.register(net, text, quote, root_sha256=first, observed_at=now - 2, valid_until=now + 600, observation=text[:-1])
    # Emulate an older, hash-only owner ledger with an exact copy of its statement.
    with net.db as db:
        db.execute("DELETE FROM network_fact_observation_groups WHERE observation_hash=?", (proof["observation_sha256"],))
    registry.register(net, text, quote, root_sha256=digest("alias"), observed_at=now, valid_until=now + 600, observation=text[:-1])
    cards = [dict(card, origins=registry.for_statement(net, text, quote))]
    assert len(cards[0]["origins"]) == 1
    records = registry.checked(cards)
    assert {p.observation_sha256 for p in records} == {digest(text.casefold()), digest(text[:-1].casefold())}
    for pair in permutations(records):
        verdict = resolve(cards, owner_evidence=pair)
        assert verdict["state"] == "attributed" and verdict["diagnostics"]["reason"] == "reported"
        with minimum_evidence("supported"):
            assert not permits(verdict["state"], verdict["diagnostics"])


def test_batch_and_replay_dependencies(profile, monkeypatch):
    net, aid, _, _ = prior._seed(profile, monkeypatch)
    model = profile[2]
    base = model.complete
    other = "Aquila premiered in Warsaw"

    def provide(request, **kw):
        answer = base(request, **kw)
        name = (request.get("response_format") or {}).get("json_schema", {}).get("name")
        message = answer["choices"][0]["message"]
        data = json.loads(message["content"])
        if name == "era_experience_intake_v1":
            data["fact_checks"][0]["support"] = other
        if name == "era_fact_typing_v1":
            data["claim"].update(subject="Aquila", value="Warsaw")
            data["title"] = "Aquila location"
        message["content"] = json.dumps(data, ensure_ascii=False)
        return answer

    monkeypatch.setattr(model, "complete", provide)
    scope, opened, _, _ = prior.lab._open(net, "second", "Record the announcement.")
    item = dict(
        type="fact",
        status="observed_success",
        goal="Record the venue",
        when="During the premiere",
        action="Read the venue announcement",
        result=other,
        check="The venue is in the event announcement.",
        limits="Only this premiere",
        evidence=other,
    )
    receipt = net.dispatch(
        "client",
        dict(
            scope,
            action="report",
            operation="venue",
            outcome="success",
            result="Recorded",
            journal=other,
            positive_experience=dict(context_id=opened["experience_request"]["context_id"], items=[item]),
        ),
    )
    assert receipt["admitted"]
    ops = []
    execute = PgConnection.execute

    def track(db, sql, *args, **kwargs):
        if "FROM network_fact_origins WHERE binding=" in sql:
            ops.append(len(args[0][0]))
        return execute(db, sql, *args, **kwargs)

    monkeypatch.setattr(PgConnection, "execute", track)
    for count in (1, 8, 100, 1000):
        ops.clear()
        group = {str(i): (f"Report {i}", f"Quote {i}") for i in range(count)}
        assert registry.project(net, net.db, group) == {k: [] for k in group}
        assert ops == [count]
    ops.clear()
    _, _, query, reply = prior.lab._open(net, "reader", prior._QUERY)
    assert reply["advisories"][0]["id"] == aid
    assert ops == [2, 2]
    monkeypatch.setattr(PgConnection, "execute", execute)
    registry.register(net, other, other, root_sha256=digest("other"), observed_at=time.time() - 3, valid_until=time.time() + 600)
    net = prior.lab._owner(profile[0])
    assert net.dispatch("client", query) == reply
    registry.register(net, prior._TEXT, prior._TEXT, root_sha256=digest("mine"), observed_at=time.time() - 3, valid_until=time.time() + 600)
    stale = net.dispatch("client", query)
    assert not stale["advisories"] and stale["fact_reason"] == "fact_context_changed"
