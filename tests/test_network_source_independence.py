"""Live PostgreSQL and public network operations. Only model responses are scripted."""

import time
from types import SimpleNamespace

import pytest

from era.foundation.runtime_io import digest
from era.hosts import fact_origins as registry
from era.hosts.network_owner import RequestError
from tests import test_network_fact_attribution as prior

profile = prior.profile
pytestmark = prior.pytestmark
_TEXT = prior._TEXT


def _attest(net, label, observed, expires, content=None):
    return registry.register(net, _TEXT, _TEXT, root_sha256=digest(label), observed_at=observed, valid_until=expires, observation=content)


def test_confirmed_requires_two_origins_and_read_rechecks_on_replay_and_withdrawal(profile, monkeypatch):
    net, aid, _, _ = prior._seed(profile, monkeypatch)
    now = time.time()
    _, _, initial, before = prior.lab._open(net, "initial", prior._QUERY)
    assert before["fact_status"] == "attributed"
    assert _attest(net, "first", now - 10, now + 600) == []
    assert _attest(net, "alias", now - 9, now + 600, "  " + _TEXT.upper() + "  ") == []
    assert len(registry.for_statement(net, _TEXT, _TEXT)) == 1
    assert not net.dispatch("client", initial)["advisories"]
    assert prior.lab._open(net, "alias", prior._QUERY)[3]["fact_status"] == "attributed"
    assert _attest(net, "other", now - 8, now + 600, "Observer at the Lima venue witnessed the Orion premiere.") == []
    _, _, query, result = prior.lab._open(net, "confirmed", prior._QUERY)
    assert result["fact_status"] == "confirmed"
    assert result["advisories"][0]["id"] == aid
    assert result["advisories"][0]["body"] == "Independently corroborated: " + _TEXT
    assert digest("other") not in str(result) and "Observer" not in str(result)
    net = prior.lab._owner(profile[0])
    assert net.dispatch("client", query) == result
    assert registry.withdraw(net, _TEXT, _TEXT, root_sha256=digest("other"))
    assert not registry.withdraw(net, _TEXT, _TEXT, root_sha256=digest("other"))
    with pytest.raises(ValueError, match="stale_fact_origin"):
        _attest(net, "other", now - 8, now + 600, "Observer at the Lima venue witnessed the Orion premiere.")
    assert not net.dispatch("client", query)["advisories"]
    assert prior.lab._open(net, "rechecked", prior._QUERY)[3]["fact_status"] == "attributed"


def test_expiry_duplicate_and_session_fences(profile, monkeypatch):
    net, _, _, _ = prior._seed(profile, monkeypatch)
    now = time.time()
    _attest(net, "base", now - 8, now + 600)
    _attest(net, "extra", now - 7, now + 600, "Lima's evening programme records the Orion premiere.")
    _attest(net, "extra", now - 6, now + 300, "Lima's evening programme records the Orion premiere.")
    _attest(net, "extra", now - 6, now + 300, "Lima's evening programme records the Orion premiere.")
    assert len(registry.for_statement(net, _TEXT, _TEXT)) == 2
    for ns, sid in ((net.namespace, "new"), ("other", net.sid)):
        scoped = SimpleNamespace(namespace=ns, sid=sid, db=net.db)
        assert not registry.for_statement(scoped, _TEXT, _TEXT)
    assert not registry.for_statement(net, _TEXT + "!", _TEXT)
    assert not registry.for_statement(net, _TEXT, _TEXT + "!")
    _, _, query, result = prior.lab._open(net, "confirmed", prior._QUERY)
    assert result["fact_status"] == "confirmed"
    monkeypatch.setattr(registry, "time", SimpleNamespace(time=lambda: now + 301))
    assert len(registry.for_statement(net, _TEXT, _TEXT)) == 1
    assert not net.dispatch("client", query)["advisories"]
    assert prior.lab._open(net, "fresh", prior._QUERY)[3]["fact_status"] == "attributed"


def test_no_worker_origin_channel_or_malformed_attestations(profile):
    net = prior.lab._owner(profile[0])
    now = time.time()
    _, _, query, _ = prior.lab._open(net, "injection", prior._QUERY)
    for extra in (dict(owner_evidence=[]), dict(action="register", root_sha256=digest("a"))):
        with pytest.raises(RequestError):
            net.dispatch("client", dict(query, **extra))
    for start, end in ((now + 60, now + 61), (now - 10, now - 1), (True, now + 1), (now - 1, float("inf")), (float("nan"), now + 2)):
        with pytest.raises(ValueError, match="invalid_fact_origin"):
            _attest(net, "origin", start, end)
    with pytest.raises(ValueError, match="invalid_fact_origin"):
        registry.register(net, _TEXT, _TEXT, root_sha256="external-id", observed_at=now - 2, valid_until=now + 100)
    assert not registry.for_statement(net, _TEXT, _TEXT)
