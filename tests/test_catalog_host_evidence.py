"""Host evidence survives an empty worker interview only via separate review and native admission."""

from copy import deepcopy
import pytest
from era.experience import catalog_experience as ce, host_steps
from era.hosts.host_signing import sign_host_event
from era.hosts.experience_dialogue import _events
from era.foundation.runtime_io import digest
from tests import test_signed_step_recovery as lab

profile = lab.profile
GET = dict(step=1, operation="GET /api_docs/api_descriptions", status=200, nonempty=True, shape="list", catalog="billing.list_invoices,billing.show_invoice")
BINDING = dict(task_id="task", agent_id="agent", borrow_id="borrow")


@pytest.mark.parametrize(
    "value",
    [
        "",
        None,
        "billing.login",
        "billing.show_password",
        "billing.show_identity",
        "billing.show_private",
        "billing.get_token",
        "billing.get_full_id",
        "billing.get_otp",
        "billing.show_account",
        "billing.show_phone",
        "billing.write_invoice",
        "billing.search_a,records.show_b",
        "billing.show_b,billing.show_a",
        "billing.show_b,billing.show_b",
        "store.show_x\n",
        "billing.show_9",
        "billing.show_name: text",
        "session.list_files",
        "billing.get_users(7)",
        "docs.get_answer",
        "billing.show_credential",
    ],
)
def test_disallowed_catalogs(value):
    assert not host_steps.valid_catalog(value)
    with pytest.raises(ValueError):
        host_steps.summarize(BINDING, [dict(GET, catalog=value)])


@pytest.mark.parametrize(
    "change",
    [
        dict(status=401),
        dict(status=204),
        dict(nonempty=False),
        dict(shape="dict"),
        dict(operation="GET /billing/invoices"),
        dict(operation="POST /api_docs/api_descriptions"),
    ],
)
def test_bad_proof(change):
    with pytest.raises(ValueError):
        host_steps.summarize(BINDING, [dict(GET, **change)])


def test_one_exact_catalog_per_step_and_app():
    with pytest.raises(ValueError):
        host_steps.summarize(BINDING, [GET, GET])

    def data(rows):
        return dict(BINDING, host_steps_v1=host_steps.summarize(BINDING, rows))

    a = data([GET])
    assert len(ce.items(a)) == 1 and ce.items(data([GET, dict(GET, step=2)])) == ce.items(a)
    assert ce.items(data([GET, dict(GET, step=2, catalog="billing.get_status")])) == []
    assert ce.items(BINDING) == []
    changed = deepcopy(a)
    changed["host_steps_v1"]["rows"][0]["count"] = 2
    with pytest.raises(ValueError):
        ce.items(changed)


def publish(network, *, proof=True):
    scope, opened, _, delivery = lab._open(network, "source")
    if proof:
        obs = host_steps.summarize(dict(task_id=opened["task_id"], agent_id=opened["agent_id"], borrow_id=delivery["borrow_id"]), [GET])
        event = dict(opened["observation_scope"], event_id="public-read", observation=obs)
        assert not network.owner.accept_host_event(sign_host_event(network.owner.host_key_path, event))["replayed"]
    blank = dict(context_id=opened["experience_request"]["context_id"], items=[])
    req = dict(scope, action="report", operation="pub", outcome="failure", result="No changes.", journal="Unresolved assignment.", positive_experience=blank)
    q = network.dispatch("client", req)
    assert q["state"] == "clarification_required" and len(q["questions"]) == 9
    req["clarification_id"] = q["clarification_id"]
    receipt = network.dispatch("client", req)
    assert receipt["state"] == "completed" and network.dispatch("client", req) == receipt
    key = opened["observation_scope"]["task_key"]
    native = network.owner.service.session_task(network.sid, key)
    logged = _events(network.owner, key, "experience_review")[-1]
    assert logged["draft"]["positive_experience"] == blank and logged["review"]["state"] == "declined"
    assert native["report"]["journal"] == req["journal"] and native["report"]["outcome"] == "failure"
    if proof:
        cat = logged["catalog"]
        assert cat["review"]["state"] == "ready" and cat["capture_sha256"] == digest(obs)
        assert ce.approved(native, logged["draft"], cat) == native["report"]["experience_candidates"]
        for mutation in [dict(items=[]), dict(context_id="other"), dict(capture_sha256="0" * 64), dict(review=dict(cat["review"], round=2))]:
            with pytest.raises(ValueError):
                ce.approved(native, logged["draft"], dict(cat, **mutation))
    return receipt


@lab.pytestmark
@pytest.mark.parametrize("proof", [True, False])
def test_host_read_after_decline(profile, proof):
    create, _, model = profile
    owner = lab._owner(create)
    model.seed = ("invoice", "inspect invoices", [], [], "")
    result = publish(owner, proof=proof)
    assert len(result["admitted"]) == int(proof)
    model.plan = {"goal": "prepare audit"}
    for i in range(5):
        owner = lab._owner(create)
        scope, _, query, seen = lab._open(owner, "same" + str(i))
        assert not seen["artifacts"] and len(seen["advisories"]) == int(proof)
        if proof:
            notice = seen["advisories"][0]
            assert notice["id"] == result["admitted"][0]["id"] and not notice["executable"]
            assert "billing.list_invoices" in notice["body"] and "Unresolved" not in notice["body"]
        assert owner.dispatch("client", query) == seen
        owner.dispatch("client", dict(scope, action="close"))


@pytest.mark.parametrize(
    "kind,name,expected",
    [
        ("app", "billing", True),
        ("application", "Billing", True),
        ("service", "billing", True),
        ("file", "billing", False),
        ("app", "billing-x", False),
        ("app", "store", False),
        ("app", "", False),
        ("app", "bılling", False),
        ("app", "bİlling", False),
    ],
)
def test_exact_public_catalog_scope(kind, name, expected):
    from era.hosts.advice_scope import source_matches

    item = dict(catalog_app="billing")
    src = dict(kind=kind, name=name)
    scope = dict(sources=[src], facts={})
    assert source_matches(item, scope) is expected
    assert not source_matches({}, scope)
    assert not source_matches(item, dict(scope, sources=[src, src]))
    assert not source_matches(item, dict(scope, facts={"source." + kind + ".id": "unrelated"}))
    assert source_matches({}, dict(sources=[]))
