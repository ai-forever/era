"""Evaluate candidates on the environment's task set for generation comparisons."""

from __future__ import annotations
from collections.abc import Callable, Iterator

import json
import math
import re

from ..storage import database as db
from . import executor, memory
from ..models import llm


EVAL_SYSTEM = """[ОЦЕНКА] You evaluate a worker's result against the task criterion in Era's
evaluation environment. Decide whether the result meets the criterion in substance.
Return JSON only: {"passed":bool,"score":0..1,"reason":"one sentence"}"""


def add_task(
    text: str,
    criteria: str = "",
    must_contain: list[str] | None = None,
    source: str = "ручной",
    source_task_id: str | None = None,
    env: str = "общая",
    class_key: str = "",
    holdout: int = 0,
) -> str | None:
    """Register an evaluation task, or return None for a duplicate or when the class is full."""
    from . import settings

    c = db.polygon_records()
    if source == "из-задачи" and class_key:
        cap = settings.get_int("POLYGON_CAP_PER_CLASS")
        count = c.count_active_class(class_key)
        if count is None:
            raise RuntimeError("polygon_class_count_missing")
        if count[0] >= cap:
            return None
    key = " ".join(text.casefold().split())
    dup = any(
        " ".join(r["text"].casefold().split()) == key and json.loads(r["must_contain"]) == (must_contain or [])
        for r in c.matching_criteria(env, criteria.strip())
    )
    if dup:
        return None
    pid = db.new_id("pg")
    c.insert_exercise(
        pid, env, text.strip(), criteria.strip(), json.dumps(must_contain or [], ensure_ascii=False), source, source_task_id, class_key, db.now(), int(holdout)
    )
    c.commit()
    db.log("полигон.добавлено", pid, {"источник": source, "holdout": bool(holdout)})
    return pid


def capture_from_task(task_id: str) -> str | None:
    """Capture a verified successful task with explicit criteria for future evaluation."""
    import zlib

    c = db.polygon_records()
    t = c.source_task(task_id)
    if not t or not t["done_criteria"].strip() or not t["learning_allowed"]:
        return None
    hd = int(zlib.crc32(t["text"].strip().lower().encode("utf-8")) % 3 == 0)
    return add_task(t["text"], t["done_criteria"], source="из-задачи", source_task_id=task_id, env=t["env"], class_key=t["class_key"], holdout=hd)


def load_tasks(class_key: str = "", env: str = "", limit: int | None = 12, holdout: bool | None = None, *, native_only: bool = False) -> list[dict]:
    """Load evaluation tasks, preferring the native environment and matching class."""
    c = db.polygon_records()
    rows = [dict(r) for r in c.active_exercises()]
    if native_only:
        rows = [r for r in rows if r.get("env") == env and (not class_key or r.get("cls") == class_key)]
    if holdout is not None:
        rows = [r for r in rows if bool(r.get("holdout")) == holdout]
    for r in rows:
        r["must_contain"] = json.loads(r["must_contain"])
    rows.sort(key=lambda r: ((r.get("env") != env) if env else False, (r.get("cls") != class_key) if class_key else False))
    if env:
        native = [r for r in rows if r.get("env") == env]
        if native:
            rows = native + [r for r in rows if r.get("env") != env]
    return rows[:limit]


_ASSIGNMENT = re.compile(r"(?<![\w.-])([\w.-]+)=([\w+/-]+(?:\.[\w+/-]+)*)")
_CLAUSES = re.compile(
    r"(?<=[.!?])(?=\s)|;|(?<![\w.=+/-])(?:but|however|even though|although|whereas|однако|хотя|но)"
    r"(?![\w.=+/-])",
    re.I,
)
_PERIOD_EN = r"(?:day|week|month|quarter|year)"
_PERIOD_RU = r"(?:д(?:ень|ня|ню|не|н[её]м)|недел\w*|месяц\w*|квартал\w*|год\w*)"
_INTERVAL_EN = rf"(?:\d+|an?|one|two|three|four|five|several|a few)\s+{_PERIOD_EN}s?"
_INTERVAL_RU = r"(?:\d+|один|одну|два|две|три|четыре|пять|несколько|пару)\s+(?:день|дня|дней|недел\w*|месяц\w*|лет|год\w*)"
_PAST_POINT = (
    rf"(?:yesterday|{_INTERVAL_EN}\s+ago|last\s+{_PERIOD_EN}|before\s+(?:the\s+)?(?:migration|update|change)|"
    rf"(?:поза)?вчера|вчерашн\w*|{_INTERVAL_RU}\s+назад|(?:прошл|минувш)\w*\s+{_PERIOD_RU}|"
    r"до\s+(?:миграции|обновления|изменения))"
)
_FUTURE_POINT = (
    rf"(?:tomorrow|in\s+{_INTERVAL_EN}|next\s+{_PERIOD_EN}|(?:после)?завтра|через\s+{_INTERVAL_RU}|следующ\w*\s+{_PERIOD_RU}|"
    rf"к\s+концу\s+(?:следующ\w*\s+)?{_PERIOD_RU})"
)
_PROJECTION = (
    r"(?:(?:target|plan|goal)(?:\s+(?:for|is|value)|(?=\s*:))|forecast|planned|projected|"
    r"expect(?:s|ed)?|will\s+(?:be|switch|become|show|have|set|change)|"
    r"ожидается|ожидаем\w*|планируется|запланирован\w*|прогноз\w*|целев\w*)"
)
_NONCURRENT_TIME = re.compile(rf"\b(?:{_PAST_POINT}|{_FUTURE_POINT}|{_PROJECTION})\b", re.I)
# A past observation or future copula must govern the field itself. A past
# reporting verb may introduce a distinct current fact ("showed that now ...").
_TENSED_ASSIGNMENT = re.compile(
    r"(?<![\w.=+/-])(?:was|were|showed|listed|стоял[оаи]?|значил(?:ся|ась|ось|ись)|"
    r"составлял[оаи]?|был[оаи]?|будет|будут)(?:\s*[:—–])?\s+" + _ASSIGNMENT.pattern,
    re.I,
)
# An open-ended interval gives a start date, not the date of the assertion.
_SINCE = re.compile(
    rf"\b(?:since\s+(?:yesterday|{_INTERVAL_EN}\s+ago|last\s+{_PERIOD_EN}|(?:the\s+)?migration)|"
    rf"со?\s+(?:(?:поза)?вчерашнего\s+дня|(?:прошл|минувш)\w*\s+{_PERIOD_RU}|момента\s+миграции))\b",
    re.I,
)
_SEPARATE_NOTE = re.compile(rf"^\s*(?:{_PAST_POINT}|{_FUTURE_POINT})\s*,?\s+(?:we|they|he|she|I|мы|они|он[аи]?)\s+\w+", re.I)
_CONTEXT_SWITCH = re.compile(
    r"(?:,\s*(?:(?:and|а|и)\s+)?|\s+(?:and|while|а|и)\s+|\s+[—–]\s+)"
    r"(?=(?:(?:we|they|it|I|мы|они|он[аи]?|реестр|(?:the|our)\s+(?:ledger|record|team))\s+|the\s+)?"
    rf"(?:{_PAST_POINT}|{_FUTURE_POINT}|{_PROJECTION}|"
    r"until\s+yesterday|by\s+(?:the\s+end\s+of\s+)?next\s+\w+|"
    r"now|today|current\w*|final|former\w*|previous\w*|archiv\w*|old|historical|"
    r"теперь|сейчас|сегодня|текущ\w*|итог\w*|ранее|прежн\w*|архив\w*|(?:в|из)\s+архив\w*)\b(?![.=+/-]))",
    re.I,
)
_HISTORICAL = re.compile(
    r"\b(?:previous(?:ly)?|former(?:ly)?|prior|historical(?:ly)?|used to|obsolete|superseded|earlier|"
    r"old|outdated|archived|archival|the archives?|(?:in|from|per) (?:an? )?archives?|"
    r"archives?(?=\s*(?:[:|]|list(?:s|ed)?\b|shows?\b|records?\b|says?\b|"
    r"(?:entry|extract|snapshot|ledger|worksheet|file|register|log|invoice|copy|report|version|data|table)\b|$))|"
    r"раньше|ранее|прежде|прежн\w*|прошл\w*|устаревш\w*|стар(?:ый|ая|ое|ые|ом|ой|ых|ого|ую)|"
    r"предыдущ\w*|архив(?:н\w*|е|а|у|ом|ы|ах|ов)?)\b",
    re.I,
)
_MENTION = re.compile(
    r"\b(?:if|unless|hypothetical|example|sample|template|unknown|uncertain|whether|unconfirmed|"
    r"unverified|rumou?r|allegedly|"
    r"если|пример\w*|например|шаблон\w*|неизвестно|предполож\w*|непроверенн\w*|"
    r"слух\w*)\b|\?",
    re.I,
)
_DENIED = re.compile(
    r"\b(?:not|never|false|incorrect|untrue|rejected|refuted|disproved|erroneous|wrong|"
    r"не|нет|ложно|неверно|опроверг\w*|опроверже\w*|отклон[её]н\w*|ошибоч\w*)\b",
    re.I,
)
_CURRENT = re.compile(r"\b(?:now|today|current(?:ly)?|final|теперь|сейчас|сегодня|текущ\w*|актуальн\w*|действующ\w*|итог\w*)\b", re.I)
_CORRECTION = re.compile(r"\b(?:correction|corrected|instead|исправлен\w*|поправка|вместо)\b", re.I)
_REFERENCE = re.compile(
    r"\b(?:(?:that|this|the\s+preceding)\s+(?:statement|claim|report|value)|"
    r"it\s+(?:was|has\s+been)|(?:это|то|данное)\s+(?:сообщение|значение|утверждение))\b",
    re.I,
)
_RETRACTION = re.compile(r"\b(?:retracted|withdrawn|revoked|опроверг\w*|отозван\w*)\b", re.I)
_UNCHANGED = re.compile(r"\b(?:not|never|не)\s+(?:(?:been|было)\s+)?$", re.I)
_CONFIRMATION = r"(?:confirms?|verif(?:ies|ied)|confirmed|подтвержда\w*|подтвержд[её]н\w*)"
# A dated modifier between commas may describe the source of a confirmation.
# Preserve the date inside the confirmed proposition ("confirms that yesterday ...").
_SOURCE_MODIFIER = re.compile(
    rf",\s*(?:imported|updated|created|обновл[её]нн\w*|созданн\w*|загруженн\w*)\s+{_PAST_POINT}\s*,"
    rf"(?=\s*(?:(?:now|currently|today|сейчас|сегодня)\s+)?{_CONFIRMATION}\b)",
    re.I,
)
# An archived source may participate in a present-day confirmation. Only mask
# the source when it leads into that confirmation, never its reported contents.
_CONFIRMING_SOURCE = re.compile(
    r"\b(?:(?:(?:former|archived?|archival|yesterday['’]s)\s+(?:ledger|document|record|file|register|worksheet|invoice|snapshot)|"
    r"the archives?)|(?:архивн|вчерашн)\w*\s+(?:реестр\w*|журнал\w*|документ\w*|ведомост\w*|таблиц\w*|сним\w*)|архив)"
    r"(?=\s+(?:(?:now|currently|today|сейчас|теперь|сегодня)\s+)?" + _CONFIRMATION + r"\b)",
    re.I,
)


_CONTEXT_LABEL = re.compile(
    rf"(?P<historical>{_PAST_POINT}|(?:archiv(?:e|ed|al)|former|previous|historical)(?:\s+values?)?|"
    r"архив|(?:архивн\w*|прежн\w*)(?:\s+значени\w*)?)|"
    r"(?P<current>today|сегодня|(?:current|final)(?:\s+values?)?|"
    r"(?:текущ\w*|актуальн\w*|итогов\w*)(?:\s+значени\w*)?)|"
    rf"(?P<planned>{_FUTURE_POINT}|forecast|plan(?:ned)?|targets?|план|прогноз|планов\w*(?:\s+значени\w*)?)|"
    r"(?P<example>examples?|samples?|hypotheses|hypothesis|conditional|conditions?|пример[ы]?|"
    r"гипотез[аы]|услови[ея])|"
    r"(?P<rejected>denial|denied|rejected|refuted|negation|отрицание|опровержение|опровергнуто|отклонено)",
    re.I,
)


def _unwrap_label(text: str) -> str | None:
    """Unwrap one whole Markdown label with balanced emphasis delimiters."""
    opening = re.match(r"^(\*+|_+)", text)
    if not opening:
        return text
    delimiter = opening[0]
    width = len(delimiter)
    if width > 3 or len(text) <= 2 * width or not text.endswith(delimiter):
        return None
    body = text[width:-width]
    if body[-1] == delimiter[0] or delimiter in body:
        return None
    return body.strip()


def _label_role(cell: str) -> str:
    text = _unwrap_label(cell.strip().removesuffix(":").rstrip())
    role = _CONTEXT_LABEL.fullmatch(text.removesuffix(":").strip()) if text is not None else None
    return role.lastgroup if role is not None and role.lastgroup is not None else ""


def _section_label(line: str) -> str | None:
    """Read a whole heading. Keep inline emphasis and field assignments untouched."""
    if _ASSIGNMENT.search(line):
        return None
    title = re.sub(r"^[-+*]\s+", "", line)
    atx = re.match(r"^#{1,6}\s+", title)
    if atx:
        title = re.sub(r"\s+#+$", "", title[atx.end() :])
    outer_colon = title.endswith(":")
    if outer_colon:
        title = title[:-1].rstrip()
    unwrapped = _unwrap_label(title)
    if unwrapped is None:
        return None
    if not (atx or outer_colon or unwrapped.endswith(":")):
        return None
    return unwrapped.removesuffix(":").strip()


def _labelled_lines(text: str) -> Iterator[tuple[str, str]]:
    """Apply explicit section, row or column labels to structured assignments."""
    heading = ""
    columns: list[str] = []
    for line in text.splitlines():
        label = line.strip()
        if not label:
            columns = []
            continue
        if "|" in label:
            cells = [cell.strip() for cell in label.strip("|").split("|")]
            roles = [_label_role(cell) for cell in cells]
            if any(roles) and not _ASSIGNMENT.search(line):
                columns = roles
                yield "", ""
                continue
            if columns and len(cells) == len(columns):
                for cell, column in zip(cells, columns):
                    if _ASSIGNMENT.search(cell):
                        yield cell, column or heading
                continue
            if any(roles):
                # With a single period label, the value and period columns
                # may appear in either order. Multiple labels introduce groups.
                named_roles = [role for role in roles if role]
                row_heading = named_roles[0] if len(named_roles) == 1 else heading
                for cell, role in zip(cells, roles):
                    if role:
                        row_heading = role
                    elif cell:
                        yield cell, row_heading
                continue
        columns = []
        section = _section_label(label)
        if section is not None:
            heading = _label_role(section) or section
            yield "", ""
            continue
        yield line, heading


def _assertion_clauses(text: str) -> Iterator[tuple[str, str]]:
    """Split coordinated assertions when the second assertion changes context."""
    for line, heading in _labelled_lines(text):
        if not line:
            yield "", ""
            continue
        for clause in _CLAUSES.split(line):
            parts = iter(_CONTEXT_SWITCH.split(_SOURCE_MODIFIER.sub(" ", clause)))
            pending = next(parts)
            for part in parts:
                # A trailing qualifier ("code=A, formerly") qualifies the
                # existing assignment; it has no independent value of its own.
                if _ASSIGNMENT.search(part):
                    split = bool(
                        _ASSIGNMENT.search(pending)
                        or (_NONCURRENT_TIME.search(pending) and _CURRENT.search(_ASSIGNMENT.sub(" ", part)) and not _MENTION.search(pending))
                    )
                else:
                    split = bool(_SEPARATE_NOTE.match(part) and _CURRENT.search(_ASSIGNMENT.sub(" ", pending)))
                if split:
                    yield pending, heading
                    pending = part
                else:
                    pending += " " + part
            if pending.strip():
                yield pending, heading


def _current_field(text: str, field: str) -> set[str]:
    """Read affirmative field assertions. Conflicting unqualified values are ambiguous."""
    field = field.casefold()
    values: set[str] = set()
    seen_current = False
    antecedent: set[str] = set()
    for clause, heading in _assertion_clauses(text):
        hits = {m[2].casefold() for m in _ASSIGNMENT.finditer(clause) if m[1].casefold() == field}
        if not hits:
            withdrawal = _RETRACTION.search(clause)
            if antecedent and withdrawal and _REFERENCE.search(clause) and not _UNCHANGED.search(clause[: withdrawal.start()]):
                values.difference_update(antecedent)
            antecedent.clear()
            continue
        # Grammar belongs to the surrounding prose. Literal field names and values
        # such as current=false or status=unknown are data, including for adjacent fields.
        prose = _SINCE.sub(" ", _ASSIGNMENT.sub(" ", clause))
        prose = re.sub(r"\bas\s+expected\b", " ", prose, flags=re.I)
        antecedent = set()
        explicit_current = bool(_CURRENT.search(prose))
        if explicit_current:
            prose = _CONFIRMING_SOURCE.sub(" ", prose)
        context = f"{heading} {prose}" if heading else prose
        if _HISTORICAL.search(context) or _MENTION.search(context) or _NONCURRENT_TIME.search(context):
            continue
        if any(match[1].casefold() == field for match in _TENSED_ASSIGNMENT.finditer(clause)):
            continue
        if _DENIED.search(context) or _RETRACTION.search(context):
            values.difference_update(hits)
            continue
        current = explicit_current or bool(_CURRENT.search(heading))
        if (current and not seen_current) or _CORRECTION.search(context):
            values.clear()
        values.update(hits)
        antecedent = hits.copy()
        seen_current |= current
    return values


def _mechanical(result: str, task: dict) -> bool:
    for marker in task.get("must_contain", []):
        if re.fullmatch(r"[\w.-]+=[\w.+/-]+", marker):
            # A structured field must match a complete value, including units or suffixes.
            field, value = marker.split("=", 1)
            if _current_field(result, field) != {value.casefold()}:
                return False
        elif marker.casefold() not in result.casefold():
            return False
    return True


def agent_slice(agent: dict) -> list[dict]:
    """Resolve precisely the mutable memory payload used by this executor."""
    conf = json.loads(agent["config_json"]) if isinstance(agent["config_json"], str) else agent["config_json"]
    from . import weights, provenance

    now = weights.effective_time()
    slice_arts = []
    for ref in conf.get("slice_ids", []):
        a = memory.artifact_view(ref["id"])
        if (
            a
            and not a["retired"]
            and a["status"] in memory.READABLE
            and ("version" not in ref or type(ref["version"]) is int and ref["version"] == a["version"])
            and provenance.within_window(a, now)
            and provenance.is_usable(a["id"], now=now)["usable"]
        ):
            slice_arts.append(a)
    return slice_arts


def run_for_agent(agent: dict, tasks: list[dict], harness: dict | None = None) -> tuple[float, list]:
    """Run the agent on the specified tasks under its environment harness."""
    if not tasks:
        return 0.0, [{"note": "No evaluation tasks are available."}]
    slice_arts = agent_slice(agent)
    detail, passed_n = [], 0
    for t in tasks:
        run = executor.run_agent(agent, t["text"], slice_arts, t.get("criteria", ""), harness=harness)
        mech = _mechanical(run.get("result", ""), t)
        if t.get("criteria") and run.get("done"):
            ev = llm.ask_role_json("fa", "fast", EVAL_SYSTEM, f"Criterion: {t['criteria']}\nWorker result:\n{run.get('result', '')}")
            sem = llm.strict_bool(ev.get("passed"), "passed")
        else:
            sem = bool(run.get("done")) and run.get("outcome") == "успех"
        ok = mech and sem
        passed_n += int(ok)
        detail.append({"task": t["id"], "passed": ok, "mech": mech, "sem": sem, "outcome": run.get("outcome")})
    score = passed_n / len(tasks)
    db.log("полигон.прогон", agent["id"], {"score": score, "задач": len(tasks)})
    return score, detail


EXAM_CRITERION = "paired-majority-and-per-task-v2"


def task_scores(score: float, detail: list) -> dict[str, float] | None:
    """Validate a run's task-level evidence, including typed cached means.

    Native and reference executors use different task-id field names. Missing,
    duplicate or mismatched evidence cannot certify absence of regressions.
    """
    if not isinstance(detail, list) or not detail:
        return None
    result = {}
    for row in detail:
        if not isinstance(row, dict):
            return None
        task_id = row.get("task") or row.get("native_task_id")
        if not isinstance(task_id, str) or not task_id or task_id in result:
            return None
        if type(row.get("passed")) is bool:
            value = float(row["passed"])
        elif row.get("cache_schema") == EXAM_CRITERION:
            cached_score = row.get("task_score")
            if cached_score is None or type(cached_score) not in (int, float) or not 0 <= cached_score <= 1:
                return None
            value = float(cached_score)
        else:
            return None
        if not math.isfinite(value) or not 0 <= value <= 1:
            return None
        result[task_id] = value
    if not math.isfinite(score) or not math.isclose(sum(result.values()) / len(result), score, abs_tol=1e-12):
        return None
    return result


def exam_gate(details: list, prev_avg: float, cand_avg: float, majority: bool, tol: float) -> dict:
    """No task may lose quality by being compensated by another task."""
    prev: dict[str, float] = {}
    cand: dict[str, float] = {}
    evidence_valid = True
    task_ids = None
    rows = [row for row in details if "run" in row]
    for row in rows:
        ps = task_scores(row["prev"], row["prev_detail"])
        cs = task_scores(row["cand"], row["cand_detail"])
        if ps is None or cs is None or set(ps) != set(cs):
            evidence_valid = False
            break
        if task_ids is None:
            task_ids = set(ps)
        if set(ps) != task_ids:
            evidence_valid = False
            break
        for key in task_ids:
            prev[key] = prev.get(key, 0) + ps[key]
            cand[key] = cand.get(key, 0) + cs[key]
    task_means = {key: {"prev": prev[key] / len(rows), "cand": cand[key] / len(rows)} for key in sorted(prev)} if evidence_valid and rows else {}
    regressions = [key for key, value in task_means.items() if value["cand"] < value["prev"] - tol - 1e-12]
    aggregate_ok = cand_avg >= prev_avg - tol - 1e-12
    task_ok = bool(task_means) and evidence_valid and not regressions
    return {
        "criterion": EXAM_CRITERION,
        "paired_majority": majority,
        "aggregate_non_regression": aggregate_ok,
        "task_evidence_valid": bool(task_means) and evidence_valid,
        "per_task_non_regression": task_ok,
        "per_task_means": task_means,
        "regressed_task_ids": regressions,
        "passed": majority and aggregate_ok and task_ok,
        "improvement_demonstrated": False,
    }


def exam(
    run_prev: Callable[[], tuple[float, list]],
    run_cand: Callable[[], tuple[float, list]],
    tol: float,
    runs: int = 2,
    stop_check: Callable[[], bool] | None = None,
    *,
    criterion: str = EXAM_CRITERION,
) -> tuple[bool, float, float, int, list]:
    """Compare repeated trial results to reduce single-run noise and check regression per task."""
    if criterion != EXAM_CRITERION:
        raise ValueError("Unknown generation exam criterion")
    if not math.isfinite(tol) or not 0 <= tol <= 1:
        raise ValueError("Invalid generation exam tolerance")
    runs = max(2, int(runs))
    verdicts: list[bool] = []
    prevs: list[float] = []
    cands: list[float] = []
    details: list[dict] = []

    def run_once(**extra: object) -> None:
        ps, pd = run_prev()
        cs, cd = run_cand()
        prevs.append(ps)
        cands.append(cs)
        verdicts.append(cs >= ps - tol - 1e-12)
        details.append({"run": len(verdicts), "prev": ps, "cand": cs, "prev_detail": pd, "cand_detail": cd, **extra})

    aborted = False
    for _ in range(runs):
        if stop_check and stop_check():
            aborted = True
            details.append({"aborted": "The evaluation budget was exhausted."})
            break
        run_once()
    if not aborted and sum(verdicts) * 2 == len(verdicts):  # A deciding run breaks a tie.
        if stop_check and stop_check():
            aborted = True
            details.append({"aborted": "The evaluation budget ended before a deciding run."})
        else:
            run_once(tiebreak=True)
    majority = (not aborted) and sum(verdicts) * 2 > len(verdicts)
    prev_avg = sum(prevs) / max(1, len(prevs))
    cand_avg = sum(cands) / max(1, len(cands))
    gate = exam_gate(details, prev_avg, cand_avg, majority, tol)
    if details:
        details[-1]["quality_gate"] = gate
    return (gate["passed"], prev_avg, cand_avg, len(verdicts), details)
