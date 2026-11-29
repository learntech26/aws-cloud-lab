import uuid
from datetime import date, timedelta

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, UploadFile
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from . import cache, cloud
from .auth import current_user
from .config import settings
from .db import get_db
from .models import Document, Obligation
from .processing import process_document

router = APIRouter(prefix="/api")

ALLOWED_TYPES = {"application/pdf", "image/png", "image/jpeg", "text/plain"}


def _doc(d: Document) -> dict:
    return {"id": d.id, "filename": d.filename, "contentType": d.content_type, "sizeBytes": d.size_bytes,
            "status": d.status, "docType": d.doc_type, "provider": d.provider_name, "summary": d.summary,
            "confidence": float(d.confidence) if d.confidence is not None else None,
            "error": d.error, "createdAt": d.created_at, "processedAt": d.processed_at}


def _obl(o: Obligation) -> dict:
    return {"id": o.id, "documentId": o.document_id, "title": o.title, "kind": o.kind,
            "dueDate": o.due_date, "daysLeft": (o.due_date - date.today()).days,
            "amount": float(o.amount) if o.amount is not None else None, "currency": o.currency,
            "action": o.action, "remindDaysBefore": o.remind_days_before, "status": o.status}


# ---------------- documents ----------------
@router.post("/documents", status_code=201)
async def upload_document(file: UploadFile, background: BackgroundTasks,
                          user: str = Depends(current_user), db: Session = Depends(get_db)):
    ctype = (file.content_type or "").split(";")[0]
    if ctype not in ALLOWED_TYPES:
        raise HTTPException(415, f"unsupported type {ctype}; use PDF, PNG, JPEG or text")
    data = await file.read(settings.max_upload_mb * 1024 * 1024 + 1)
    if len(data) > settings.max_upload_mb * 1024 * 1024:
        raise HTTPException(413, f"file larger than {settings.max_upload_mb} MB")
    if not data:
        raise HTTPException(400, "empty file")

    doc_id = str(uuid.uuid4())
    doc = Document(id=doc_id, owner_id=user, filename=(file.filename or "upload")[:255], content_type=ctype,
                   size_bytes=len(data), storage_key=f"users/{user}/documents/{doc_id}")
    cloud.storage().put(doc.storage_key, data, ctype)
    db.add(doc)
    db.commit()

    if not cloud.queue().send({"document_id": doc.id}):
        background.add_task(process_document, {"document_id": doc.id})  # no queue configured
    cache.delete(f"summary:{user}")
    return _doc(doc)


@router.get("/documents")
def list_documents(user: str = Depends(current_user), db: Session = Depends(get_db)):
    rows = db.scalars(select(Document).where(Document.owner_id == user)
                      .order_by(Document.created_at.desc()).limit(200))
    return [_doc(d) for d in rows]


@router.get("/documents/{doc_id}")
def get_document(doc_id: str, user: str = Depends(current_user), db: Session = Depends(get_db)):
    d = db.get(Document, doc_id)
    if not d or d.owner_id != user:
        raise HTTPException(404, "not found")
    return {**_doc(d), "obligations": [_obl(o) for o in d.obligations]}


@router.delete("/documents/{doc_id}", status_code=204)
def delete_document(doc_id: str, user: str = Depends(current_user), db: Session = Depends(get_db)):
    d = db.get(Document, doc_id)
    if not d or d.owner_id != user:
        raise HTTPException(404, "not found")
    cloud.storage().delete(d.storage_key)
    db.delete(d)
    db.commit()
    cache.delete(f"summary:{user}")


# ---------------- obligations ----------------
class ObligationIn(BaseModel):
    title: str = Field(min_length=1, max_length=300)
    kind: str = Field(default="other", pattern="^(renewal|cancellation_deadline|payment|expiry|warranty_end|other)$")
    due_date: date
    amount: float | None = Field(default=None, ge=0)
    currency: str | None = Field(default="CAD", max_length=3)
    action: str | None = Field(default=None, max_length=2000)
    remind_days_before: int = Field(default=7, ge=0, le=180)


class ObligationPatch(BaseModel):
    status: str | None = Field(default=None, pattern="^(open|done)$")
    due_date: date | None = None
    remind_days_before: int | None = Field(default=None, ge=0, le=180)


@router.get("/obligations")
def list_obligations(within_days: int = 365, include_done: bool = False,
                     user: str = Depends(current_user), db: Session = Depends(get_db)):
    q = select(Obligation).where(Obligation.owner_id == user,
                                 Obligation.due_date <= date.today() + timedelta(days=within_days))
    if not include_done:
        q = q.where(Obligation.status == "open")
    return [_obl(o) for o in db.scalars(q.order_by(Obligation.due_date).limit(500))]


@router.post("/obligations", status_code=201)
def create_obligation(body: ObligationIn, user: str = Depends(current_user), db: Session = Depends(get_db)):
    o = Obligation(owner_id=user, **body.model_dump())
    db.add(o)
    db.commit()
    cache.delete(f"summary:{user}")
    return _obl(o)


@router.patch("/obligations/{obl_id}")
def update_obligation(obl_id: str, body: ObligationPatch, user: str = Depends(current_user),
                      db: Session = Depends(get_db)):
    o = db.get(Obligation, obl_id)
    if not o or o.owner_id != user:
        raise HTTPException(404, "not found")
    for k, v in body.model_dump(exclude_none=True).items():
        setattr(o, k, v)
    db.commit()
    cache.delete(f"summary:{user}")
    return _obl(o)


# ---------------- summary (cached in Redis) ----------------
@router.get("/summary")
def summary(user: str = Depends(current_user), db: Session = Depends(get_db)):
    key = f"summary:{user}"
    cached = cache.get_json(key)
    if cached:
        return {**cached, "cached": True}
    today = date.today()
    open_items = list(db.scalars(select(Obligation).where(Obligation.owner_id == user,
                                                          Obligation.status == "open")))
    next_30 = [o for o in open_items if 0 <= (o.due_date - today).days <= 30]
    overdue = [o for o in open_items if o.due_date < today]
    cost_90 = sum(float(o.amount or 0) for o in open_items if 0 <= (o.due_date - today).days <= 90)
    docs = db.scalars(select(Document.status).where(Document.owner_id == user)).all()
    result = {"openObligations": len(open_items), "dueNext30Days": len(next_30), "overdue": len(overdue),
              "costNext90Days": round(cost_90, 2), "documents": len(docs),
              "needsReview": sum(1 for s in docs if s == "needs_review")}
    cache.set_json(key, result, ttl_seconds=60)
    return {**result, "cached": False}
