"""Static compatibility of concrete product adapters with the owner interfaces."""

from era.models.model_protocol import ModelTransport
from era.models.model_transport import CodexModelTransport, HTTPModelTransport
from era.storage.query_receipts import QueryReceipts, QueryReceiptStore
from era.models.model_configuration import ModelSettings
from era.hosts.report_receipts import EventRef, NativePublication, PublicationReceipt, report_receipt
from era.retrieval.query_types import PreparedQuery, QueryContext, WorkerResponse


def adapters(http: HTTPModelTransport, codex: CodexModelTransport, storage: QueryReceipts) -> tuple[ModelTransport, ModelTransport, QueryReceiptStore]:
    return http, codex, storage


def published(event: EventRef, data: NativePublication) -> PublicationReceipt:
    """Check that the admission projection remains typed at its caller."""
    return report_receipt(event, data, requested=True, outcome="success")


def service_model(settings: ModelSettings) -> str:
    """Validate the nested role fields used by an embedding application."""
    return settings["role_models"]["fa"]["model"]


def query_fields(context: QueryContext, prepared: PreparedQuery, response: WorkerResponse) -> tuple[int, str, float]:
    """Embedding SDK readers can inspect nested request identity, task limits and response expiry."""
    return context["limits"]["max_queries"], prepared["request"]["request_id"], response["valid_until"]


# Deliberately invalid uses. mypy reports an unused ignore if a contract becomes too loose to reject them.
class IncompleteProvider:
    def close(self) -> None:
        pass


def provide(value: ModelTransport) -> None:
    pass


def invalid_contract_uses(receipt: PublicationReceipt, context: QueryContext, prepared: PreparedQuery, response: WorkerResponse) -> object:
    provide(IncompleteProvider())  # type: ignore[arg-type]
    context["limits"]["max_queries"] = "unbounded"  # type: ignore[typeddict-item]
    prepared["request"]["context_revision"] = []  # type: ignore[typeddict-item]
    response["valid_until"] = "tomorrow"  # type: ignore[typeddict-item]
    return receipt["missing_result_field"]  # type: ignore[typeddict-item]
