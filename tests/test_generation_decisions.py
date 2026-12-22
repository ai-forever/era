"""Generation decisions require independent, valid task scores and an active parent."""

from unittest.mock import Mock

import pytest

from era.experience import fa_generations, polygon


def test_missing_parent_prevents_candidate_promotion():
    store = Mock()
    store.agent_status.return_value = None
    result = fa_generations._finish_generation(store, "g", "child", {"id": "parent", "env": "local"}, 1, 0, True, {}, "exam", False, False, None)
    assert not result["passed"] and result["reason"] == "inactive_generation_parent"
    store.reject_agent.assert_called_once_with("child")
    store.record_generation.assert_not_called()
    store.supersede_parent.assert_not_called()


@pytest.mark.parametrize("score", [True, None, "1", 10**400, -1, float("nan")])
def test_invalid_cached_score_cannot_supply_evidence(score):
    assert polygon.task_scores(1.0, [dict(task="a", cache_schema=polygon.EXAM_CRITERION, task_score=score)]) is None


def test_improvement_elsewhere_cannot_hide_a_regression():
    def trial(a, b):
        return 0.5, [dict(task="a", passed=a), dict(task="b", passed=b)]

    passed, _, _, _, details = polygon.exam(lambda: trial(True, False), lambda: trial(False, True), tol=0)
    assert not passed
    assert details[-1]["quality_gate"]["regressed_task_ids"] == ["a"]
