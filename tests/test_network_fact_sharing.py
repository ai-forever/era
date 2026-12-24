"""Directional cross-passport factual recall requires the owner policy and live grants."""

import json
import time

import pytest

from era.hosts.fact_sharing import share_facts
from era.hosts.network_owner import RequestError
from era.experience import memory
from . import test_network_fact_attribution as facts

profile = facts.profile
pytestmark = facts.pytestmark


def test_fact_pair(profile, monkeypatch):
    _, acl, _ = profile
    grants = json.loads(acl.read_text())
    grants["clients"]["client"]["permissions"].append("shared_facts_author")
    grants["clients"]["peer"] = dict(namespace="team", client="other", agent="worker2", permissions=["read", "shared_facts"])
    grants["clients"]["third"] = dict(namespace="team", client="third", agent="worker3", permissions=["read"])
    acl.write_text(json.dumps(grants))
    rule = dict(namespace="team", author_class="dispatch", reader_class="archive.reader")
    with share_facts(**rule):
        net, aid, _, _ = facts._seed(profile, monkeypatch)
        author = memory.artifact_view(aid)["author_id"]
        opening = dict(namespace="team", session="reader", task="r", action="open", text=facts._QUERY, deadline=time.time() + 540, class_hint="archive.reader")
        query = dict(namespace="team", session="reader", task="r", action="query")
        for hint in ("dispatch", "archive.reader", " dispatch "):
            with pytest.raises(RequestError, match="access_denied"):
                net.dispatch("third", dict(opening, class_hint=hint))
        with pytest.raises(RequestError, match="access_denied"):
            net.dispatch("peer", dict(opening, class_hint="dispatch"))
        opened = net.dispatch("peer", opening)
        assert opened["agent_id"] != author
        reply = net.dispatch("peer", query)
        assert not reply["artifacts"] and not reply["ready_to_execute"]
        assert [a["id"] for a in reply["advisories"]] == [aid] and "Private" not in str(reply)
        assert net.dispatch("peer", query) == reply
        grants["clients"]["peer"]["permissions"].remove("shared_facts")
        acl.write_text(json.dumps(grants))
        with pytest.raises(RequestError, match="access_denied"):
            net.dispatch("peer", query)
        grants["clients"]["peer"]["permissions"].append("shared_facts")
        acl.write_text(json.dumps(grants))
    assert not net.dispatch("peer", query)["advisories"]
    with share_facts(**rule):
        memory.revoke(aid, "withdrawn")
        assert not net.dispatch("peer", query)["advisories"]
