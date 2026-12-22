"""One checked source remains usable. A shared text alone does not establish its attribution."""

from era.experience import fact_investigation as inquiry
from era.foundation.runtime_io import digest
from tests.test_source_dependence import _item, _root


def test_intake_aliases_do_not_upgrade_a_shared_passage():
    wording = digest("a reading")
    original = dict(_root(), observation_sha256=wording)
    alias = dict(original, root_sha256=digest("alias"), observation_sha256=digest("a reading."), observation_group_sha256=wording)
    independent = dict(_root("c"), observation_sha256=digest("other observation"))
    for supplied, count, level in (
        ([original], 1, "supported"),
        ([original, original], 1, "supported"),
        ([original, dict(alias, root_sha256=original["root_sha256"])], 1, "supported"),
        ([original, alias], 1, "probable"),
        ([dict(alias, copies=[original])], 1, "probable"),
        ([dict(original, copies=[alias])], 1, "probable"),
        ([dict(original, copies=[dict(alias, valid_until=1)])], 1, "supported"),
        ([dict(original, copies=[alias]), independent], 2, "supported"),
    ):
        ctx = inquiry.project(_item(), {"origins": supplied})
        assert ctx["verified_origins"] == count
        assert inquiry.confidence({}, {}, ctx, False, False, False) == level
        assert "root_sha256" not in str(ctx) and "observation_sha256" not in str(ctx)
