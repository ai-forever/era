from era.experience.beacon import evaluate_condition, validate_metadata

# The beacon_json field of skill S21@2
metadata = validate_metadata(
    {
        "schema": "beacon-v1",
        "address": {"goal": "Count installed frames", "relation": "Photos to distinct frame marks", "constraints": ["One floor"]},
        "pre": [{"fact": "marks.stable", "op": "eq", "value": True}],
        "post": [{"id": "count_checked", "fact": "count.checked", "op": "eq", "value": True}],
        "dependencies": [{"artifact_id": "K05", "version": 1}, {"artifact_id": "T09", "version": 1}],
    }
)
condition = metadata["pre"][0]
for facts in ({}, {"marks.stable": False}, {"marks.stable": True}):
    print(evaluate_condition(condition, facts)["state"])
