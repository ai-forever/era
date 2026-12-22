import json
import sys
import time
import uuid

from era.hosts.network import NetworkClient


def recall(config_path, question, ask=input, *, save=None):
    """Read one fact. An optional save callback journals each request before sending."""
    client = NetworkClient(config_path)
    scope = {"session": uuid.uuid4().hex, "task": "lookup"}
    request_failed = False

    def send(action, **fields):
        nonlocal request_failed
        body = dict(scope, action=action, **fields)
        if save is not None:
            save(body)
        try:
            return client.request(body)
        except (Exception, KeyboardInterrupt) as error:
            request_failed = True
            error.era_request = body
            error.add_note(f"Failed {action} for session {scope['session']}, task {scope['task']}.")
            raise

    send("open", text=question, deadline=time.time() + 900)
    try:
        reply = send("query")
        if prompt := reply.get("clarification"):
            answer = ask(prompt["question"] + " ").strip()
            reply = send("answer_clarification", clarification_id=prompt["clarification_id"], answer=answer or "UNKNOWN")
        if reply.get("fact_status") in {"attributed", "confirmed"}:
            for note in reply["advisories"]:
                print(reply["fact_evidence"], note["body"], sep=" | ")
    except BaseException as error:
        if not request_failed:
            try:
                send("close")
            except (Exception, KeyboardInterrupt) as cleanup:
                error.era_cleanup_error = cleanup
                error.add_note(f"Closing session {scope['session']} also raised {type(cleanup).__name__}.")
        raise
    send("close")
    return reply


if __name__ == "__main__":
    if len(sys.argv) != 3:
        raise SystemExit("Usage: python recall.py CLIENT_PROFILE 'QUESTION'")
    result = recall(sys.argv[1], sys.argv[2])
    if result.get("fact_status") not in {"attributed", "confirmed"} or not result.get("advisories"):
        print("No selected factual advisory.")
        print(json.dumps(result, indent=2, ensure_ascii=False))
