"""Owner-only historical query practice bridge; never a worker tool.

The caller must provision a separate mutable learning root and an existing
addressed-v1 borrow. This module does not reselect materials, manufacture a
borrow, reopen a query task, or give old instructions new validity.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import math
from copy import deepcopy
from pathlib import Path
from ..storage import host_journals
import threading
import time

from .autonomy import canonical, cleaned, digest, _label
from ..foundation.runtime_io import external_path

from typing import Protocol
from contextlib import AbstractContextManager
from ..storage.pg import PgConnection


class _PracticeJournal(Protocol):
    """Session journal operations consumed by the practice adapter."""

    root: Path
    db: PgConnection
    lock: AbstractContextManager
    namespace: str
    query_backend: object

    def _response(self, sid: str, key: str, query_id: str) -> dict: ...
    def _fresh_response(self, sid: str, key: str, query_id: str) -> dict: ...
    def _query_transaction(self, *, write: bool = True) -> AbstractContextManager[None]: ...


class _PracticeAdapter(Protocol):
    """Operations required to validate and reconcile a report against a delivered source."""

    def describe(self, binding: dict) -> dict: ...
    def reconcile(self, operation_id: str) -> dict | None: ...
    def preflight(self, operation_id: str) -> None: ...
    def adjudicate(self, binding: dict, evidence: dict, operation_id: str) -> dict: ...


SCHEMA = "era-query-application-evidence-v1"


def _external_root(path: str | Path) -> Path:
    try:
        return external_path(Path(path).expanduser().absolute())
    except ValueError as exc:
        raise PermissionError("query_practice_requires_external_learning_root") from exc


def sign_application_capture(key_path: str | Path, body: dict) -> dict:
    """Trusted host capture helper. The key must not be available to workers."""
    return {"body": body, "signature": hmac.new(Path(key_path).read_bytes(), canonical(body).encode(), hashlib.sha256).hexdigest()}


class ExistingPracticeAdapter:
    """Use the real addressed verifier in an explicitly selected working DB.

    No process-global root switching is performed. A dedicated learning process
    must already be configured for this writable learning root.
    """

    def __init__(self, learning_root: str | Path) -> None:
        self.root = _external_root(learning_root)

    def _check(self) -> None:
        from ..foundation import config
        from ..experience import operations

        if Path(config.DATA_DIR).resolve() != self.root or not Path(config.DB_PATH).resolve().is_relative_to(self.root):
            raise PermissionError("query_practice_core_root_mismatch")
        if operations.held_out():
            raise PermissionError("query_practice_frozen_root")

    def describe(self, binding: dict) -> dict:
        """Check the active borrow binding and return the exact delivered artifacts."""
        self._check()
        from ..storage import database as db
        from ..experience import borrows, practice

        row = db.query_practice_records().borrow(binding["borrow_id"])
        if (
            not row
            or row["task_id"] != binding["core_task_id"]
            or row["agent_id"] != binding["agent_id"]
            or row["practice_protocol"] != practice.PROTOCOL
            or not row["learning_allowed"]
        ):
            raise PermissionError("query_practice_core_borrow_binding_mismatch")
        delivery = borrows.application_delivery(row["id"])
        return {"borrow": dict(row), "artifacts": delivery["artifacts"]}

    def reconcile(self, operation_id: str) -> dict | None:
        """Read the previous adjudication result if its operation has completed."""
        self._check()
        from ..experience import operations

        status = operations.inspect(operation_id)
        return status.get("result") if status.get("state") == "completed" else None

    def preflight(self, operation_id: str) -> None:
        """Verify that this operation has an authorized model role transport before adjudication."""
        self._check()
        from ..models import llm

        llm.require_role_transport(operation_id)

    def adjudicate(self, binding: dict, evidence: dict, operation_id: str) -> dict:
        """Submit the captured application to the bound practice operation and return its result."""
        from ..storage import database as db
        from ..experience import operations, practice
        from ..models import llm
        from ..hosts.autonomy import CoreBackend

        self.preflight(operation_id)
        source = self.describe(binding)
        borrow = source["borrow"]
        if borrow["closed_at"] is None:
            raise PermissionError("query_practice_existing_borrow_must_be_closed")
        latest = db.query_practice_records().last_closed(binding["core_task_id"], practice.PROTOCOL)
        if not latest or latest[0] != binding["borrow_id"]:
            raise PermissionError("query_practice_verifier_borrow_mismatch")
        report = evidence["report"]
        delivered = next((a for a in source["artifacts"] if a["id"] == report["artifact_id"]), None)
        if delivered is None:
            raise PermissionError("query_practice_material_not_in_core_delivery")
        practice.validate_report(report, delivered)
        other = db.query_practice_records().other_pending(binding["borrow_id"], report["artifact_id"])
        if other:
            raise PermissionError("query_practice_unrelated_pending_report")
        oid, admitted, prior = operations.begin("query_practice", operation_id, {"binding": binding, "evidence_sha256": digest(evidence)})
        if not admitted:
            if prior is None:
                raise RuntimeError("query_practice_replay_missing")
            return prior
        # The host evidence operation is immutable and independently bound to
        # task/agent/borrow. A worker journal argument is never used as proof.
        sealed = CoreBackend().seal_evidence(
            {"task_id": binding["core_task_id"], "agent_id": binding["agent_id"], "borrow_id": binding["borrow_id"]}, evidence["journal"]
        )
        if sealed.get("operation_state") != "completed":
            raise RuntimeError("query_practice_capture_not_sealed")
        with db.atomic():
            practice.record_reports(borrow, [report], learn=True)
        completed = []

        def checkpoint(answer: dict) -> None:
            receipt = operations.complete(
                oid,
                {
                    **answer,
                    "evidence_sha256": digest(evidence),
                    "execution_id": binding["execution_id"],
                    "query_id": binding["query_id"],
                    "authorizes_action": False,
                },
            )
            completed.append(receipt)

        with llm.call_scope(
            task_id=binding["core_task_id"],
            execution_id=binding["execution_id"],
            operation_id=oid,
            borrow_id=binding["borrow_id"],
            phase="query_practice_verify",
        ):
            result = practice.verify_task(binding["core_task_id"], result="", journal="", learn=True, checkpoint=checkpoint, promote=False)
        if completed:
            return completed[0]
        # Unknown/unresolved references can produce a completed adjudication
        # receipt with no credited effect. Replaying it never calls the model.
        with db.atomic():
            return operations.complete(
                oid,
                {
                    **(result or {"status": "pending"}),
                    "evidence_sha256": digest(evidence),
                    "execution_id": binding["execution_id"],
                    "query_id": binding["query_id"],
                    "authorizes_action": False,
                },
            )


class QueryPracticeBridge:
    def __init__(
        self,
        query_service: _PracticeJournal,
        learning_root: str | Path,
        capture_key: str | Path,
        *,
        core_adapter: _PracticeAdapter | None = None,
        learning_enabled: bool = False,
        material_import_config: dict | None = None,
    ) -> None:
        self.service = query_service
        self.root = _external_root(learning_root)
        if self.root == self.service.root or self.root.is_relative_to(self.service.root):
            raise PermissionError("query_practice_requires_separate_learning_root")
        self.key_path = Path(capture_key).resolve()
        if not self.key_path.is_relative_to(self.root) or not self.key_path.is_file():
            raise PermissionError("query_practice_requires_learning_root_capture_key")
        if len(self.key_path.read_bytes()) < 32:
            raise ValueError("query_practice_capture_key_too_short")
        self.learning_enabled = learning_enabled is True
        self.adapter = core_adapter or ExistingPracticeAdapter(self.root)
        # Owner-provided immutable import, never supplied by a worker report.
        self.material_import_config = deepcopy(material_import_config)
        self.root.mkdir(parents=True, exist_ok=True)
        self.lock = threading.RLock()
        self.db = host_journals.open_query_practice_journal(self.root / "query-practice")

    def close(self) -> None:
        """Close the practice bridge's database connection."""
        self.db.close()

    def _enabled(self) -> None:
        if not self.learning_enabled:
            raise PermissionError("query_practice_learning_not_enabled")

    def _response_and_delivery(self, sid: str, task: str, query_id: str) -> tuple[dict, float]:
        # Historical lookup is owner-side only: it is never returned as guidance.
        with self.service.lock:
            response = self.service._response(sid, task, query_id)
            witnesses = self.service.db.execute(
                "SELECT body,created FROM events WHERE session_id=? AND task_key=? AND kind='query_host_v2'", (sid, task)
            ).fetchall()
        matched = [(json.loads(r["body"]), r["created"]) for r in witnesses]
        times = [
            at
            for body, at in matched
            if body.get("query_id") == query_id and body.get("level") == "model_request_observed" and body.get("response_sha256") == response["response_sha256"]
        ]
        if not times:
            raise PermissionError("query_practice_authenticated_delivery_required")
        return response, min(times)

    def _reviewed_source_mapping(self, response: dict, item: dict, original: dict) -> dict:
        """Bind a metadata-only query projection to its exact real core borrow.

        The query protocol increments the delivery version when owner review
        adds retrieval metadata. This is not a new core practice version. Both
        identities remain explicit; changed executable content/contract/links
        cannot borrow the source's practice history or reputation.
        """
        from ..experience import practice
        from ..core.card_contract import beacon_of
        from era.experience.memory_readiness import strict_json
        from era.experience.memory_publication import current_memory, _load_import

        config = self.material_import_config
        if not isinstance(config, dict) or config.get("namespace") != self.service.namespace:
            raise PermissionError("query_practice_pinned_import_required")
        selected = current_memory(config)
        _load_import(config, selected["path"], selected["sha256"], selected["revision"])
        directory = Path(selected["path"]).parent
        raw_source, raw_review = [(directory / name).read_bytes() for name in ("source.json", "review.json")]
        source, review = [strict_json(raw.decode("utf-8-sig")) for raw in (raw_source, raw_review)]
        catalog = strict_json(Path(selected["path"]).read_text("utf-8-sig"))
        source_hash = hashlib.sha256(raw_source).hexdigest()
        if (
            not isinstance(source, dict)
            or not isinstance(review, dict)
            or not isinstance(catalog, dict)
            or not isinstance(catalog.get("source"), dict)
            or not isinstance(source.get("cards"), list)
            or not isinstance(catalog.get("cards"), list)
            or any(not isinstance(card, dict) or "id" not in card or "version" not in card for cards in (source["cards"], catalog["cards"]) for card in cards)
            or digest(catalog) != response.get("catalog_sha256")
            or catalog["source"].get("sha256") != source_hash
            or review.get("source_sha256") != source_hash
            or catalog.get("review_manifest_sha256") != digest(review)
        ):
            raise PermissionError("query_practice_import_response_mismatch")
        pin = item.get("source")
        exported = next((a for a in source["cards"] if a["id"] == item["id"]), None)
        admitted = next((a for a in catalog["cards"] if a["id"] == item["id"]), None)
        if (
            not exported
            or not admitted
            or pin != {"id": exported["id"], "version": exported["version"], "sha256": digest(exported)}
            or admitted["version"] != item["version"]
            or item.get("source_sha256") != digest(admitted)
            or original["id"] != exported["id"]
            or original["version"] != exported["version"]
        ):
            raise PermissionError("query_practice_source_identity_mismatch")
        # Compact delivery omits kind/beacon; its immutable admitted-card hash
        # pins them. Verify the complete admitted card against the core receipt.
        for name in ("body", "title", "kind", "preconditions"):
            if exported.get(name) != original.get(name) or admitted.get(name) != original.get(name):
                raise PermissionError("query_practice_source_semantics_changed")
        if any(item.get(name) != admitted.get(name) for name in ("body", "title", "preconditions")):
            raise PermissionError("query_practice_delivered_projection_changed")
        if beacon_of(exported) != original.get("beacon") or beacon_of(admitted) != original.get("beacon"):
            raise PermissionError("query_practice_source_semantics_changed")
        # Unrepresented link semantics are not guessed from a similar body.
        for name in ("pre_json", "runtime_requires", "dependencies", "conflicts", "relations", "accepted_relations"):
            reference = original.get(name, [])
            if exported.get(name, []) != reference or admitted.get(name, []) != reference:
                raise PermissionError("query_practice_source_links_changed")
        if original.get("content_sha256") != practice.content_hash(original):
            raise PermissionError("query_practice_exact_core_delivery_required")
        return {
            "policy": "reviewed-metadata-projection-exact-source-v1",
            "delivery_identity": {"id": item["id"], "version": item["version"], "material_sha256": digest(item), "admitted_card_sha256": digest(admitted)},
            "source_identity": {
                "id": original["id"],
                "version": original["version"],
                "content_sha256": original["content_sha256"],
                "export_card_sha256": digest(exported),
            },
            "materials_file_sha256": selected["sha256"],
            "source_file_sha256": source_hash,
            "review_file_sha256": hashlib.sha256(raw_review).hexdigest(),
            "review_manifest_sha256": digest(review),
        }

    def bind_execution(self, *, session_id: str, task_key: str, execution_id: str, query_id: str, core_task_id: str, agent_id: str, borrow_id: str) -> dict:
        """Owner-only registration; all source deliveries must already exist."""
        self._enabled()
        values = {
            "session_id": session_id,
            "task_key": task_key,
            "execution_id": execution_id,
            "query_id": query_id,
            "core_task_id": core_task_id,
            "agent_id": agent_id,
            "borrow_id": borrow_id,
        }
        for key, value in values.items():
            _label(value, key)
        response, delivery_at = self._response_and_delivery(session_id, task_key, query_id)
        source = self.adapter.describe(values)
        from ..experience import practice

        core = {a["id"]: a for a in source["artifacts"]}
        materials = {}
        for item in response["materials"]:
            original = core.get(item["id"])
            if (
                not original
                or hashlib.sha256(original["body"].encode()).hexdigest() != hashlib.sha256(item["body"].encode()).hexdigest()
                or original.get("content_sha256") != practice.content_hash(original)
            ):
                raise PermissionError("query_practice_exact_core_delivery_required")
            mapping = None
            if original["version"] != item["version"]:
                mapping = self._reviewed_source_mapping(response, item, original)
            else:
                # Legacy/unprojected deliveries must expose the complete exact
                # semantic contract. A matching body alone cannot stand in for
                # title, kind, prerequisites, beacon or execution links.
                if any(name not in item or item[name] != original.get(name) for name in ("body", "title", "kind", "preconditions", "beacon")):
                    raise PermissionError("query_practice_source_semantics_changed")
                if any(
                    item.get(name, []) != original.get(name, [])
                    for name in ("pre_json", "runtime_requires", "dependencies", "conflicts", "relations", "accepted_relations")
                ):
                    raise PermissionError("query_practice_source_links_changed")
            materials[item["id"]] = {
                "id": item["id"],
                "version": item["version"],
                "body_sha256": hashlib.sha256(item["body"].encode()).hexdigest(),
                "material_sha256": digest(item),
                "content_sha256": original["content_sha256"],
                **({"source_mapping": mapping} if mapping else {}),
            }
        body = {
            **values,
            "namespace": self.service.namespace,
            "response_sha256": response["response_sha256"],
            "materials": materials,
            "delivery_at": delivery_at,
            "valid_until": response["valid_until"],
            "deadline": response["deadline"],
        }
        bid = "query-practice-binding:" + digest([self.service.namespace, session_id, task_key, execution_id, query_id])
        with self.lock, self.db:
            old = self.db.execute("SELECT body_hash FROM bindings WHERE id=?", (bid,)).fetchone()
            if old and old[0] != digest(body):
                raise ValueError("query_practice_binding_conflict")
            self.db.execute("INSERT OR IGNORE INTO bindings VALUES(?,?,?)", (bid, canonical(body), digest(body)))
        return {"binding_id": bid, "response_sha256": response["response_sha256"], "materials": materials, "authorizes_action": False}

    def capture_application(self, binding_id: str, material_id: str, report: dict, journal: str, capture_id: str) -> dict:
        """Trusted host hook at application time, never a retrospective backdate.

        The host must supply independently captured execution evidence. The
        current task/context/source validity is checked and pinned here, before
        later invalidation/closure. Signing a new body alone cannot recreate it.
        """
        self._enabled()
        _label(capture_id, "capture_id")
        with self.lock:
            row = self.db.execute("SELECT body,body_hash FROM bindings WHERE id=?", (binding_id,)).fetchone()
        if not row:
            raise PermissionError("query_practice_binding_not_registered")
        binding = json.loads(row["body"])
        if digest(binding) != row["body_hash"]:
            raise ValueError("query_practice_binding_integrity_failure")
        material = binding["materials"].get(material_id)
        if material is None:
            raise PermissionError("query_practice_material_not_bound")
        with self.lock:
            prior = self.db.execute("SELECT body,body_hash FROM capture_proofs WHERE id=?", (capture_id,)).fetchone()
        if prior:
            previous = json.loads(prior["body"])
            if (
                digest(previous) != prior["body_hash"]
                or previous["binding_id"] != binding_id
                or previous["material"] != material
                or previous["report"] != report
                or previous["journal"] != journal
            ):
                raise ValueError("query_practice_capture_replay_conflict")
            return sign_application_capture(self.key_path, previous)
        if not hasattr(self.service.query_backend, "validate_response"):
            raise PermissionError("query_practice_source_validation_required")
        from ..experience import practice

        practice.validate_reports([report], self.adapter.describe(binding)["artifacts"], captured=journal)
        with self.service._query_transaction():
            response = self.service._fresh_response(binding["session_id"], binding["task_key"], binding["query_id"])
            if response["response_sha256"] != binding["response_sha256"]:
                raise PermissionError("query_practice_response_changed")
            now = time.time()
            if now >= response["valid_until"]:
                raise PermissionError("query_practice_application_outside_original_validity")
            body = {
                "schema": SCHEMA,
                "capture_id": capture_id,
                "binding_id": binding_id,
                **{k: binding[k] for k in ("namespace", "session_id", "task_key", "execution_id", "query_id", "response_sha256")},
                "material": material,
                "applied_at": now,
                "captured_at": now,
                "report": report,
                "journal": journal,
            }
            if cleaned(body) != body or len(canonical(body).encode()) > 1024 * 1024:
                raise ValueError("query_practice_capture_contract_invalid")
            with self.lock, self.db:
                old = self.db.execute("SELECT body FROM capture_proofs WHERE id=?", (capture_id,)).fetchone()
                if old:
                    previous = json.loads(old["body"])
                    # A retry returns the original capture, never a later timestamp.
                    expected = {**body, "applied_at": previous["applied_at"], "captured_at": previous["captured_at"]}
                    if expected != previous:
                        raise ValueError("query_practice_capture_replay_conflict")
                    body = previous
                else:
                    self.db.execute("INSERT INTO capture_proofs VALUES(?,?,?)", (capture_id, canonical(body), digest(body)))
            return sign_application_capture(self.key_path, body)

    def submit_signed_application(self, signed: dict) -> dict:
        """Validate the host-signed application, then reconcile or adjudicate its bound operation."""
        self._enabled()
        if not isinstance(signed, dict) or set(signed) != {"body", "signature"} or not isinstance(signed["body"], dict):
            raise ValueError("query_practice_invalid_signed_capture")
        body = signed["body"]
        raw = canonical(body)
        expected = hmac.new(self.key_path.read_bytes(), raw.encode(), hashlib.sha256).hexdigest()
        if not isinstance(signed["signature"], str) or not hmac.compare_digest(expected, signed["signature"]):
            raise PermissionError("query_practice_signature_invalid")
        required = {
            "schema",
            "capture_id",
            "binding_id",
            "namespace",
            "session_id",
            "task_key",
            "execution_id",
            "query_id",
            "response_sha256",
            "material",
            "applied_at",
            "captured_at",
            "report",
            "journal",
        }
        if set(body) != required or body["schema"] != SCHEMA or cleaned(body) != body or len(raw.encode()) > 1024 * 1024:
            raise ValueError("query_practice_capture_contract_invalid")
        _label(body["capture_id"], "capture_id")
        with self.lock:
            row = self.db.execute("SELECT body,body_hash FROM bindings WHERE id=?", (body["binding_id"],)).fetchone()
        if not row:
            raise PermissionError("query_practice_binding_not_registered")
        binding = json.loads(row["body"])
        if digest(binding) != row["body_hash"]:
            raise ValueError("query_practice_binding_integrity_failure")
        for key in ("namespace", "session_id", "task_key", "execution_id", "query_id", "response_sha256"):
            if body[key] != binding[key]:
                raise PermissionError("query_practice_capture_binding_mismatch")
        material = body["material"]
        if not isinstance(material, dict) or material != binding["materials"].get(material.get("id")):
            raise PermissionError("query_practice_material_version_hash_mismatch")
        for key in ("applied_at", "captured_at"):
            if type(body[key]) not in (int, float) or not math.isfinite(body[key]):
                raise ValueError("query_practice_capture_time_invalid")
        if not binding["delivery_at"] <= body["applied_at"] < min(binding["deadline"], binding["valid_until"]):
            raise PermissionError("query_practice_application_outside_original_validity")
        if not body["applied_at"] <= body["captured_at"] <= time.time() + 5:
            raise ValueError("query_practice_capture_time_invalid")
        if not isinstance(body["journal"], str) or not body["journal"].strip():
            raise ValueError("query_practice_trusted_journal_required")
        report = body["report"]
        source_identity = material.get("source_mapping", {}).get("source_identity", material)
        if (
            not isinstance(report, dict)
            or report.get("artifact_id") != material["id"]
            or report.get("version") != source_identity["version"]
            or report.get("content_sha256") != source_identity["content_sha256"]
        ):
            raise PermissionError("query_practice_report_binding_mismatch")
        with self.lock:
            proof = self.db.execute("SELECT body,body_hash FROM capture_proofs WHERE id=?", (body["capture_id"],)).fetchone()
        if not proof or proof["body_hash"] != digest(body) or proof["body"] != raw:
            raise PermissionError("query_practice_application_time_proof_required")
        effect_key = digest([binding[k] for k in ("namespace", "session_id", "task_key", "execution_id")] + [material["id"], material["version"]])
        operation_id = "query-practice:" + effect_key
        with self.lock:
            self.db.execute("BEGIN IMMEDIATE")
            try:
                prior = self.db.execute("SELECT * FROM applications WHERE id=? OR effect_key=?", (body["capture_id"], effect_key)).fetchone()
                if prior:
                    if prior["body_hash"] != digest(body):
                        raise ValueError("query_practice_application_replay_conflict")
                    if prior["state"] == "completed":
                        self.db.commit()
                        return json.loads(prior["result"])
                else:
                    source = self.adapter.describe(binding)
                    borrow = source.get("borrow", {})
                    if "closed_at" in borrow and borrow["closed_at"] is None:
                        raise PermissionError("query_practice_existing_borrow_must_be_closed")
                    from ..experience import practice

                    artifact = next(a for a in source["artifacts"] if a["id"] == material["id"])
                    practice.validate_report(report, artifact)
                    if hasattr(self.adapter, "preflight"):
                        # Reject missing/misbound accounted transport before
                        # recording a new inflight application or core effects.
                        self.adapter.preflight(operation_id)
                    guard = self.db.execute("SELECT capture_id,state FROM borrow_adjudications WHERE borrow_id=?", (binding["borrow_id"],)).fetchone()
                    if guard and guard["state"] != "completed":
                        raise PermissionError("query_practice_borrow_adjudication_pending")
                    self.db.execute(
                        "INSERT INTO borrow_adjudications VALUES(?,?,'inflight') "
                        "ON CONFLICT(borrow_id) DO UPDATE SET capture_id=excluded.capture_id,state='inflight'",
                        (binding["borrow_id"], body["capture_id"]),
                    )
                    self.db.execute(
                        "INSERT INTO applications VALUES(?,?,?,?,?,?,'{}')", (body["capture_id"], effect_key, body["binding_id"], raw, digest(body), "inflight")
                    )
                self.db.commit()
            except BaseException:
                self.db.rollback()
                raise
        if prior:
            answer = self.adapter.reconcile(operation_id)
            if answer is None:
                return {"status": "recovery_required", "external_outcome": "UNKNOWN", "automatic_retry_permitted": False, "authorizes_action": False}
        else:
            answer = self.adapter.adjudicate(binding, body, operation_id)
        if answer.get("operation_state") != "completed":
            return {"status": "recovery_required", "external_outcome": "UNKNOWN", "automatic_retry_permitted": False, "authorizes_action": False}
        answer = cleaned(
            {
                **answer,
                "capture_id": body["capture_id"],
                "authorizes_action": False,
                **({"source_mapping": material["source_mapping"]} if "source_mapping" in material else {}),
            }
        )
        with self.lock, self.db:
            self.db.execute("UPDATE applications SET state='completed',result=? WHERE id=?", (canonical(answer), body["capture_id"]))
            self.db.execute("UPDATE borrow_adjudications SET state='completed' WHERE borrow_id=? AND capture_id=?", (binding["borrow_id"], body["capture_id"]))
        return answer
