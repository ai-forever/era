def prepare_answer(draft, pending, answer):
    """Resume a Solo report, or send an explicit unknown for a structured Bastion proposal."""
    if draft.get("action") != "report" or pending.get("state") != "clarification_required":
        raise ValueError("Expected a pending report")
    if not isinstance(answer, str) or not answer.strip() or len(answer) > 4000:
        raise ValueError("Supply the worker's answer or the explicit word unknown")
    if pending.get("memory_mode") == "solo":
        if pending.get("phase") != "write":
            raise ValueError("The question belongs to a read")
    elif pending.get("phase") == "read" or not pending.get("context_id") or answer != "unknown":
        raise ValueError("Use prepare_revision to update a Bastion proposal")
    elif (draft.get("positive_experience") or {}).get("context_id") != pending["context_id"]:
        raise ValueError("Use the pending structured Bastion report")
    return dict(draft, clarification_id=pending["clarification_id"], clarification_answer=answer)


def prepare_revision(draft, pending, items, observation):
    """Build the full next Bastion report using the owner's current clarification."""
    if pending.get("state") != "clarification_required" or not pending.get("context_id"):
        raise ValueError("Expected a pending Bastion contribution")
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
