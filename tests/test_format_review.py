"""Bidirectional address migration checks. No owner database, model or in-place edits."""

from copy import deepcopy

import pytest

from era.hosts.format_review import approve_copy, restore_copy, review_format


def _address(*constraints):
    return {"goal": "prepare report", "relation": "inputs to result", "constraints": list(constraints)}


def _approve(source, review, **changes):
    args = {
        "card_id": review["card_id"],
        "version": review["version"],
        "owner": "fixture",
        "approved_review_sha256": review["review_sha256"],
        "confirmed_unconditional_output": True,
    }
    return approve_copy(source, review, **{**args, **changes})


@pytest.mark.parametrize("fmt", ["csv", "JSON", "tsv", "xml", "pdf"])
@pytest.mark.parametrize("reverse", [True, False])
def test_review_and_explicit_reversible_copy(fmt, reverse):
    source, target = _address("save as " + fmt), _address(fmt)
    if reverse:
        source, target = target, source
    originals = deepcopy((source, target))
    review = review_format(source, target, card_id="fixture", version=3)
    assert review["decision"] == "needs_owner_confirmation"
    for key in ("old_storage_new_request", "new_storage_old_request"):
        assert not review[key]["matched"] and review[key]["state"] == "ambiguous"
    assert review["old_storage_new_request"]["missing_constraints"] == source["constraints"]
    assert review["new_storage_old_request"]["missing_constraints"] == target["constraints"]
    result = _approve(source, review)
    assert result["draft"] == target and (source, target) == originals
    check = review_format(result["draft"], target, card_id="fixture", version=3)
    assert check["old_storage_new_request"]["matched"] and check["decision"] == "unchanged"
    restored = restore_copy(result["draft"], result["receipt"], expected_receipt_sha256=result["receipt_sha256"])
    assert restored == source and restored is not source
    result["draft"]["constraints"].append("extra")
    assert (source, target) == originals and review["target"] == target
    with pytest.raises(ValueError, match="draft_changed"):
        restore_copy(result["draft"], result["receipt"], expected_receipt_sha256=result["receipt_sha256"])


@pytest.mark.parametrize(
    "blocked",
    [
        _address("do not save as csv"),
        _address("не сохранять в CSV"),
        _address("csv if approved"),
        _address("save as csv unless archived"),
        _address("CSV or JSON"),
        _address("save as csv", "only after approval"),
        _address("save as csv", "channel:v1:forbidden:mail"),
        _address("save as xml"),
        _address(),
        {**_address("save as csv"), "goal": "send report"},
        {**_address("save as csv"), "relation": "person to person"},
    ],
)
def test_only_single_positive_unqualified_alias_can_be_approved(blocked):
    for source, target in ((blocked, _address("csv")), (_address("csv"), blocked)):
        review = review_format(source, target, card_id="fixture", version=3)
        assert review["decision"] == "manual_review_only"
        with pytest.raises(ValueError, match="manual_only"):
            _approve(source, review)


def test_owner_confirmation_is_bound_to_source_version_target_and_receipt():
    source = _address("save as csv")
    review = review_format(source, _address("csv"), card_id="fixture", version=3)
    for changes in ({"owner": " "}, {"confirmed_unconditional_output": False}, {"confirmed_unconditional_output": 1}):
        with pytest.raises(ValueError, match="owner_must_confirm"):
            _approve(source, review, **changes)
    for changes in ({"card_id": "different"}, {"version": 4}, {"approved_review_sha256": "wrong"}):
        with pytest.raises(ValueError, match="review_changed"):
            _approve(source, review, **changes)
    with pytest.raises(ValueError, match="review_changed"):
        _approve(_address("CSV"), review)
    with pytest.raises(ValueError, match="review_changed"):
        _approve(source, {**review, "target": _address("json")})
    result = _approve(source, review)
    with pytest.raises(ValueError, match="receipt_changed"):
        restore_copy(result["draft"], {**result["receipt"], "owner": "edited"}, expected_receipt_sha256=result["receipt_sha256"])
    with pytest.raises(ValueError, match="plain_format_address"):
        review_format({**source, "pre": ["unreviewed"]}, _address("csv"), card_id="fixture", version=3)
