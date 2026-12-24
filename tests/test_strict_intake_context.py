"""Source blockers are diagnostics. The FA retains its own signed decision."""

import json
from copy import deepcopy
import pytest
from tests.test_strict_decision import _case, _answer
from era.experience import strict_decision as final


@pytest.mark.parametrize("override", [True, False])
def test_precheck_is_per_item_and_cannot_fabricate_decisions(monkeypatch, override):
    raw, data, receipt = _case()
    raw["items"][0]["result"] = "Delta did not move to city 0."
    receipt["experience_sha256"] = final.digest(raw)
    before = deepcopy(data)
    seen = []

    def answer(role, tier, system, user, **kwargs):
        hints = json.loads(user)["source_blockers"]
        assert [x["item"] for x in hints] == [0]
        assert set(hints[0]) == {"reason", "item"}
        seen.append(hints)
        return _answer(raw, [override, True])

    monkeypatch.setattr(final.llm, "ask_role_json", answer)
    if override:
        with pytest.raises(ValueError, match="invalid_strict_decision"):
            final.choose(data, receipt)
        assert len(seen) == 2 and "final_decisions" not in receipt
    else:
        final.choose(data, receipt)
        assert [r["decision"] for r in receipt["final_decisions"]] == ["reject", "accept"]
        assert len(seen) == 1
    assert data == before
