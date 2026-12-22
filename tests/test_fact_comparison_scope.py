"""An owner's narrowly scoped comparison is never evidence, reader advice or a research hop."""

from types import SimpleNamespace
from contextlib import nullcontext
from era.core.decision_policy import decision_mode
from era.experience import practice, memory_reads
from era.hosts import fact_sources, fact_context, advice_scope, fact_pending
from era.storage import database as db
from tests.test_fact_trust_calibration import _card
from tests.test_writer_confirmation_context import _root


def test_comparison_is_local_and_nonconfirming(monkeypatch):
    subject = "The Croften county board"
    card = dict(_card("a", "Petra Kyle", subject=subject, period=""), pre_json="[]")
    incoming = card["claim"]["statement"].replace("Petra Kyle", "Maro Dain")
    req = dict(class_key=card["class_key"], refresh_snapshot=dict(versions={"a": 1}, hashes={"a": practice.content_hash(card)}))
    scope = dict(env=card["env"], constraints=["From shared knowledge"], request=req, denied=set(), sources=[], conflicts={}, entries={}, facts={})
    task = dict(agent_id="m", borrow_id="b", envelope={})
    net = SimpleNamespace(namespace="a", sid="sid")
    monkeypatch.setattr(db, "document_read", nullcontext)
    monkeypatch.setattr(
        db, "network_owner_records", lambda: SimpleNamespace(active_lease=lambda b: dict(agent_id="m", closed_at=None, expires_at=1e11, env="local"))
    )
    monkeypatch.setattr(db, "memory_rows", lambda: SimpleNamespace(graph_artifacts=lambda: {"a": card}))
    monkeypatch.setattr(db, "now", lambda: 10)
    monkeypatch.setattr(advice_scope, "live_scope", lambda *a, **k: scope)
    monkeypatch.setattr(memory_reads, "revalidate_material", lambda *a: card)
    monkeypatch.setattr(fact_pending, "dependencies", lambda n: set())
    monkeypatch.setattr(
        fact_sources, "_proofs", lambda n, k, candidates, t: {k: dict(literal=True, quote="proof", origins=[_root("r"), _root("s")]) for k in candidates}
    )

    def prior(statement=incoming):
        return fact_context.visible_facts(net, "task", task, statement)

    with decision_mode("soft"):
        assert not prior()
    with decision_mode("strict"):
        (peer,) = prior()
        assert peer["value"] == "Petra Kyle" and peer["comparison_only"] and peer["status"] == "attributed"
        assert not fact_sources.collect(net, "task", task, "b", statement=incoming)[0]
        assert not prior("New " + incoming) and not prior(incoming.replace(subject, subject + " West"))
        assert scope["constraints"] == ["From shared knowledge"]
        for key, bad in (("sources", ["other"]), ("denied", {"a"}), ("conflicts", {"a": 1}), ("env", "foreign"), ("facts", {"source.app.id": "secret"})):
            old = scope[key]
            scope[key] = bad
            assert not prior()
            scope[key] = old
        scope["constraints"] = []
        (peer,) = prior()
        assert peer["status"] == "confirmed" and "comparison_only" not in peer
        scope["constraints"] = ["other"]
        req["refresh_snapshot"]["hashes"]["a"] = "bad"
        assert not prior()
