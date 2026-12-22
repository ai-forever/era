from era.experience import fa, weights
from era.storage import database as db


def agent_activity(worker_id):
    passport = fa.passport_view(worker_id)
    if passport is None:
        return None
    health = passport["routing_health"]
    used = db.memory_rows().verified_history(worker_id)
    return {
        "worker_id": worker_id,
        "generation": passport["generation"],
        "availability": passport["availability"],
        "counted_outcomes": health["sample_n"],
        "verified_successes": health["verified_success_n"],
        "success_rate": health["success_rate"],
        "distinct_successful_cards": len(used),
    }


def contribution_score(author_id, topic):
    return weights.author_score(author_id, topic)
