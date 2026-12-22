"""Evidence of a finished task: claimed files, observed actions and applied artifacts."""

from __future__ import annotations

from ..storage.verifier_records import VerifierRecords

import json
import re


from ..storage.pg import Row

_EXT = r"(?:md|txt|csv|json|html|pdf|docx|xlsx|png|zip)"
_FILE_NAME = r"[\w:/\\.-]+\." + _EXT + r"\b"
_CONTRACTION = re.compile(r"\b(?:hasn|haven|hadn|wasn|weren|isn|aren|didn|doesn|don)['’]t\b")


def _strip_markdown(text: str) -> str:
    """Drop fenced code and list/bold/code decoration, not text."""
    text = re.sub(r"```.*?```", "", text, flags=re.S)
    text = text.replace("**", "").replace("__", "").replace("`", "")
    return re.sub(r"(?m)^\s*(?:[-*+]|\d+[.)])\s+", "", text)


def _prefix(clause: str, match: re.Match[str]) -> str:
    return _CONTRACTION.sub("not", clause[: match.start()].casefold())


def _trace_rows(record: dict) -> list | None:
    rows = record.get("trace")
    if not isinstance(rows, list):
        try:
            rows = json.loads(record.get("journal") or "[]")
        except (ValueError, TypeError):
            return None
    return rows if isinstance(rows, list) else None


def _completed_file_claim_audit(result: str, manifest: list | None) -> dict:
    """Conservative RU/EN completed-save claim check, not a truth classifier.

    Only a hash-verified durable output can support a detected creation claim.
    Negated, future, conditional and explicitly labelled example blocks are
    excluded. Unrecognised paraphrases remain for the substantive verifier.
    """
    # Markdown decoration does not turn an explicitly labelled template into
    # an actual operation claim.
    text = _strip_markdown(result)
    valid_paths = [str(item.get("path", "")).replace("\\", "/").casefold() for item in (manifest or []) if item.get("verified_hash") is True]

    def matched(name: str) -> bool:
        name = name.replace("\\", "/").casefold().lstrip("./")
        return any(path == name or path.endswith("/" + name) for path in valid_paths)

    claims = []
    for paragraph in re.split(r"\n\s*\n", text):
        if re.match(r"\s*(?:пример|шаблон|example|template)\s*[:：]", paragraph, re.I):
            continue
        for clause in re.split(r"(?<=[.!?;])\s+|\n", paragraph):
            if re.match(r"\s*>|\s*(?:пример|шаблон|example|template)\b", clause, re.I):
                continue
            if not re.search(r"\b(?:файл\w*|file\w*|диск\w*|era-outputs)\b|\." + _EXT + r"\b", clause, re.I):
                continue
            completed = False
            for match in re.finditer(
                r"\b(?:сохран[её]н[аоы]?|создан[аоы]?|записан[аоы]?|сохранил[аи]?|создал[аи]?|записал[аи]?|выгружен[аоы]?|saved|created|written|wrote)\b",
                clause,
                re.I,
            ):
                before = _prefix(clause, match)
                if re.search(
                    r"\b(?:если|когда|if|when|будет|будут|буду|будем|will|would|должен|должна|должно|должны|следует|надо|нужно|should|must)\b", before
                ):
                    continue
                if re.search(r"\b(?:не|not|never)(?:\s+(?:был[аои]?|были|успешно|was|been|yet|actually|successfully)){0,3}\s*$", before):
                    continue
                # Bounded subject modifiers: "No host files were written" is
                # still a denial. Do not consume arbitrary intervening words,
                # which could hide a separate affirmative creation claim.
                if re.search(
                    r"\b(?:no|none)\s+(?:(?:host|local|physical|temporary|new|actual)\s+){0,2}(?:files?|outputs?|reports?|[\w./\\-]+\."
                    + _EXT
                    + r")(?:\s+(?:was|were|has|have|had|been|ever|actually|successfully|yet))*\s*$",
                    before,
                ):
                    continue
                completed = True
            if not completed:
                continue
            names = re.findall(_FILE_NAME, clause, re.I)
            supported = bool(valid_paths) and (not names or all(matched(name) for name in names))
            claims.append({"text": clause[:500], "named_outputs": names, "supported_by_verified_manifest": supported})
    violations = ["unsupported_file_creation_claim"] if any(not claim["supported_by_verified_manifest"] for claim in claims) else []
    return {
        "schema": 1,
        "scope": "explicit_completed_file_claims_ru_en",
        "manifest_available": manifest is not None,
        "claims": claims,
        "violations": violations,
        "full_correctness": "UNMEASURED",
    }


_FILE_SUBJECT = r"\b(?:файл\w*|черновик\w*|file\w*|draft\w*|era-outputs)\b|" + _FILE_NAME


_FILE_EXISTS = re.compile(
    r"\b(?:существу[ею]т|существуют|име[ею]тся|имеются|находится|находятся|"
    r"лежит|лежат|доступ[её]н|доступн[аоы]|exists?|available|located|present)\b|"
    r"\b(?:is|are)\s+(?:in|at)\b",
    re.I,
)


def _path_key(path: str) -> str:
    return str(path).replace("\\", "/").casefold().strip(" .,:;\"'")


def _path_matches(path: str, name: str) -> bool:
    path, name = _path_key(path), _path_key(name)
    return bool(name) and (path == name or path.endswith("/" + name))


def _existing_file_claims(text: str) -> list[dict]:
    """Recognised affirmative existence/location claims, not arbitrary prose.

    Questions, instructions, future/conditional/negative statements and labelled
    examples are not assertions. This bounded grammar remains visible in audit.
    """
    text = _strip_markdown(text)
    claims = []
    for paragraph in re.split(r"\n\s*\n", text):
        if re.match(r"\s*(?:пример|шаблон|example|template)\s*[:：]", paragraph, re.I):
            continue
        for clause in re.split(r"(?<=[.!?;])\s+|\n|,\s*(?:но|а|but|yet)\s+", paragraph, flags=re.I):
            if (
                not re.search(_FILE_SUBJECT, clause, re.I)
                or clause.rstrip().endswith("?")
                or re.match(r"\s*(?:>|пример\b|шаблон\b|example\b|template\b)", clause, re.I)
            ):
                continue
            affirmative = False
            for match in _FILE_EXISTS.finditer(clause):
                before = _prefix(clause, match)
                if re.search(
                    r"\b(?:если|когда|if|when|будет|будут|станет|станут|will|would|should|must|may|might|could|can|"
                    r"долж\w*|может|могут|следует|надо|нужно|необходимо|возможно|проверь\w*|убедись|check|verify|ensure)\b",
                    before,
                ):
                    continue
                if re.search(r"\b(?:не|not|never|нет|no|none)\b[^,;.!?]*$", before):
                    continue
                if re.search(r"\bнет\s+файл\w*\s*,\s*котор\w*\s*$", before):
                    continue
                affirmative = True
            if not affirmative:
                continue
            names = re.findall(_FILE_NAME, clause, re.I)
            # Explicit relative/absolute directories, including the public output
            # folder. No filename is invented from a generic word such as "draft".
            dirs = re.findall(r"\bera-outputs\b(?:[/\\][\w./\\-]+)?", clause, re.I)
            dirs += re.findall(
                r"\b(?:в|in|at)\s+(?:(?:папке|каталоге|folder|directory)\s+)?"
                r"[\"\']?([\w][\w:/\\.-]*)",
                clause,
                re.I,
            )
            refs = list(dict.fromkeys(_path_key(x) for x in names + dirs))
            claims.append({"text": clause[:500], "named_outputs": names, "references": refs})
    return claims


def _captured_existing_paths(record: dict | None) -> list[str]:
    """Only successful durable files_read/list observations, no fresh IO.

    A listing establishes existence at observation time, never file creation,
    content truth or later persistence. Reject malformed/nested error returns.
    """
    rows = _trace_rows(record or {})
    if rows is None:
        return []
    paths = []
    for row in rows:
        if not isinstance(row, dict) or row.get("kind") != "tool" or row.get("error_type") or row.get("error"):
            continue
        args, observation = row.get("args"), row.get("observation")
        if not isinstance(args, dict):
            continue
        if row.get("tool") == "files_read" and isinstance(observation, str):
            if isinstance(args.get("path"), str) and args["path"]:
                paths.append(_path_key(args["path"]))
        elif row.get("tool") == "files_list" and isinstance(observation, list):
            for item in observation:
                if (
                    isinstance(item, dict)
                    and item.get("dir") is False
                    and not item.get("error")
                    and not item.get("error_type")
                    and isinstance(item.get("path"), str)
                    and item["path"]
                ):
                    paths.append(_path_key(item["path"]))
    return list(dict.fromkeys(paths))


def _file_claim_audit(
    result: str,
    manifest: list | None,
    record: dict | None = None,
    current_task: str = "",
) -> dict:
    audit = _completed_file_claim_audit(result, manifest)
    audit.update(schema=2, scope="explicit_file_claims_ru_en")
    for claim in audit["claims"]:
        claim["kind"] = "creation"
    verified_paths = [str(item.get("path", "")) for item in (manifest or []) if item.get("verified_hash") is True]
    observed_paths = _captured_existing_paths(record)
    # Only declarative premises in the current task, never appended memory or
    # the generated answer. A supplied premise is not an observed filesystem fact.
    premises = _existing_file_claims(current_task)
    for claim in _existing_file_claims(result):
        refs = claim["references"]

        def supported(paths: list[str] | set[str]) -> bool:
            if not refs:
                return bool(paths)
            names = list(dict.fromkeys(_path_key(name) for name in claim["named_outputs"]))
            locations = [ref for ref in refs if not re.search(_FILE_NAME, ref, re.I)]

            def at_location(path: str, location: str) -> bool:
                return _path_matches(path, location) or ("/" + location + "/") in ("/" + _path_key(path) + "/")

            if names:
                # A different file in the requested directory cannot establish
                # this named file's location. Bind both to the same observation.
                return all(any(_path_matches(path, name) and all(at_location(path, location) for location in locations) for path in paths) for name in names)
            return all(any(at_location(path, ref) for path in paths) for ref in refs)

        by_manifest, by_observation = supported(verified_paths), supported(observed_paths)
        by_premise = bool(refs) and any(set(refs) <= set(p["references"]) for p in premises)
        claim.update(
            kind="existence",
            supported_by_verified_manifest=by_manifest,
            supported_by_captured_observation=by_observation,
            supported_by_current_task_premise=by_premise,
            support_scope="existence_at_observation_or_supplied_premise_not_creation",
        )
        audit["claims"].append(claim)
        if not (by_manifest or by_observation or by_premise):
            if "unsupported_file_existence_claim" not in audit["violations"]:
                audit["violations"].append("unsupported_file_existence_claim")
    return audit


def _observed_actions(record: dict | None) -> dict:
    """Expose captured successful tool rows, never the agent's final assertion."""
    if record is None:
        return {"provenance": "unavailable", "entries": []}
    rows = _trace_rows(record)
    if rows is None:
        return {"provenance": "durable_execute", "trace_available": False, "entries": []}
    successful = [row for row in rows if isinstance(row, dict) and row.get("kind") == "tool" and not row.get("error_type") and not row.get("error")]
    entries, remaining = [], 8000
    for row in successful[:20]:
        # Only captured tool data; result/done rows are deliberately excluded.
        encoded = json.dumps(row, ensure_ascii=False)
        excerpt = encoded[: min(2000, remaining)]
        remaining -= len(excerpt)
        entries.append({"tool": row.get("tool"), "captured_row": excerpt, "truncated": len(excerpt) < len(encoded)})
    return {
        "provenance": "durable_execute",
        "trace_available": True,
        "scope": "tool_returned_without_exception_not_semantic_success",
        "entries": entries,
        "successful_tool_count": len(successful),
        "entries_truncated": len(successful) > len(entries),
    }


def _applied_artifact_evidence(store: VerifierRecords, borrow: Row | dict | None) -> dict:
    """Bounded, version-matched evidence; never look up an unborrowed claim.

    The borrow schema stores id/version, not a body snapshot. Read only that
    version from the artifact store and expose this limitation explicitly.
    """
    if borrow is None:
        return {"status": "borrow_evidence_unavailable", "entries": []}
    try:
        applied = json.loads(borrow["applied_ids"] or "[]")
        listing = json.loads(borrow["artifact_ids"] or "[]")
        if not isinstance(applied, list) or not isinstance(listing, list):
            raise ValueError("invalid borrow evidence")
        versions = {item["id"]: item.get("version") for item in listing if isinstance(item, dict) and isinstance(item.get("id"), str)}
        claims = list(dict.fromkeys(a for a in applied if isinstance(a, str)))
    except (ValueError, TypeError, KeyError):
        return {"status": "borrow_evidence_unavailable", "entries": []}
    entries = []
    remaining = 6000
    for aid in claims[:10]:
        entry: dict[str, object] = {"id": aid}
        entries.append(entry)
        if aid not in versions:
            entry["status"] = "not_in_borrow_no_lookup"
            continue
        version = versions[aid]
        entry["borrowed_version"] = version
        if type(version) is not int or version < 1:
            entry["status"] = "borrowed_version_unavailable"
            continue
        row = store.artifact_evidence(aid, version)
        if not row:
            entry["status"] = "borrowed_version_unavailable"
            continue
        body = row["body"]
        excerpt = body[: min(2000, remaining)]
        remaining -= len(excerpt)
        entry.update(
            status="version_matched_artifact_store",
            version=row["version"],
            title=row["title"][:120],
            body=excerpt,
            body_truncated=len(excerpt) < len(body),
            captured_execution_snapshot=False,
        )
    return {
        "status": "claimed_application_not_independent_proof",
        "entries": entries,
        "claims_count": len(claims),
        "entries_truncated": len(claims) > len(entries),
    }
