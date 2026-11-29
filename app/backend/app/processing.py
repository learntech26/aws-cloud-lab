"""Document pipeline step, run by the worker (or inline when no queue is configured)."""
import logging
from datetime import datetime, timezone

from . import cache, cloud, extraction
from .db import session_scope
from .models import Document, Obligation

log = logging.getLogger(__name__)


def process_document(body: dict) -> None:
    doc_id = body["document_id"]
    with session_scope() as db:
        doc = db.get(Document, doc_id)
        if doc is None:
            log.warning("document not found, skipping", extra={"document_id": doc_id})
            return
        if doc.status in ("done", "needs_review"):
            return  # idempotent: SQS is at-least-once
        doc.status = "processing"
        owner, key, ctype = doc.owner_id, doc.storage_key, doc.content_type

    try:
        data = cloud.storage().get(key)
        text = cloud.extract_text(data, ctype)
        result, needs_review = extraction.extract(text)
    except Exception as exc:
        with session_scope() as db:
            doc = db.get(Document, doc_id)
            doc.status, doc.error = "failed", str(exc)[:2000]
        raise

    with session_scope() as db:
        doc = db.get(Document, doc_id)
        doc.doc_type = result.doc_type
        doc.provider_name = result.provider_name
        doc.summary = result.summary
        doc.confidence = result.confidence
        doc.extraction = result.model_dump(mode="json")
        doc.status = "needs_review" if needs_review else "done"
        doc.processed_at = datetime.now(timezone.utc)
        for o in result.obligations:
            db.add(Obligation(owner_id=owner, document_id=doc_id, title=o.title, kind=o.kind,
                              due_date=o.due_date, amount=o.amount, currency=o.currency,
                              action=o.action, remind_days_before=o.remind_days_before))
    cache.delete(f"summary:{owner}")
    cloud.record_activity(owner, "document_processed",
                          {"document_id": doc_id, "obligations": len(result.obligations),
                           "needs_review": needs_review})
    log.info("document processed", extra={"document_id": doc_id, "obligations": len(result.obligations)})
