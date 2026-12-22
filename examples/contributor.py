def prepare_revision(draft, pending, items, observation):
    """Build the full next report using the owner's current clarification."""
    if pending.get("state") != "clarification_required":
        raise ValueError("The owner has no pending clarification")
    revised = dict(draft)
    revised.pop("clarification_answer", None)
    revised.pop("experience_candidates", None)
    revised["clarification_id"] = pending["clarification_id"]
    revised["positive_experience"] = {"context_id": pending["context_id"], "items": items}
    if observation:
        revised["journal"] += "\n" + observation
    return revised


def continue_interview(client, draft, pending, items, observation, *, save=None):
    """Optionally journal the revision before sending it. Return request and reply."""
    revised = prepare_revision(draft, pending, items, observation)
    if save is not None:
        save(revised)
    try:
        reply = client.request(revised)
    except (Exception, KeyboardInterrupt) as error:
        error.era_request = revised
        error.add_note(f"Report request failed for operation {revised['operation']}.")
        raise
    return revised, reply
