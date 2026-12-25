"""Firstrade import batches: post a file, read its preview, reject it, confirm it.

Posting and rejecting need the ``write`` scope like every other write; confirming also needs ``confirm``. An undo
has no route: it is a command of ``app.cli.import_batches``.
"""

from __future__ import annotations

from typing import Annotated, Literal

from fastapi import APIRouter, Depends, File, Path, Query, Response, UploadFile
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.orm import Session

from shared_lib.token_auth import require_scope

from ..database import get_db
from ..models.import_batch import BrokerImportBatch
from ..services import import_batch_service as service
from .imports import _read_upload

router = APIRouter(prefix="/api/portfolio/imports/batches", tags=["Portfolio Imports"])

BatchId = Annotated[int, Path(ge=1, le=2**31 - 1)]  # what the column can hold

_FIELDS = (
    "id", "broker", "state", "file_name", "file_sha256", "file_size", "held_from", "coverage_start", "coverage_end",
    *(f"rows_{outcome}" for outcome in service.OUTCOMES), "preview_digest", "warnings", "created_at", "previewed_at",
    "confirmed_at", "rejected_at", "undone_at",
)


def _day_or_plain(value: object) -> object:
    return value.isoformat() if hasattr(value, "isoformat") else value


def _head(batch: BrokerImportBatch) -> dict:
    return {name: _day_or_plain(getattr(batch, name)) for name in _FIELDS}


def _body(batch: BrokerImportBatch) -> dict:
    return {**_head(batch), "rows": batch.preview_rows}


def _refusal(exc: service.BatchRefused) -> JSONResponse:
    content = {"code": exc.status, "message": str(exc), "detail": exc.code}
    if exc.batch is not None:
        content["batch"] = _body(exc.batch)
    return JSONResponse(content, status_code=exc.status)


@router.post("", response_model=None)
def post_batch(
    response: Response, file: UploadFile = File(...), db: Session = Depends(get_db)
) -> dict | JSONResponse:
    try:
        batch, created = service.post_file(db, _read_upload(file), file.filename)
    except service.BatchRefused as exc:
        return _refusal(exc)
    response.status_code = 201 if created else 200
    return _body(batch)


@router.get("")
def list_batches(
    state: Literal["waiting", "confirmed", "rejected", "undone"] | None = Query(default=None),
    limit: int = Query(default=50, ge=1, le=200),
    db: Session = Depends(get_db),
) -> list[dict]:
    return [_head(batch) for batch in service.list_batches(db, state=state, limit=limit)]


@router.get("/summary")
def batches_summary(db: Session = Depends(get_db)) -> dict:
    return service.summary(db)


@router.get("/{batch_id}", response_model=None)
def read_batch(batch_id: BatchId, db: Session = Depends(get_db)) -> dict | JSONResponse:
    try:
        return _body(service.get_batch(db, batch_id))
    except service.BatchRefused as exc:
        return _refusal(exc)


@router.post("/{batch_id}/reject", response_model=None)
def reject_batch(batch_id: BatchId, db: Session = Depends(get_db)) -> dict | JSONResponse:
    try:
        return _body(service.reject(db, batch_id))
    except service.BatchRefused as exc:
        return _refusal(exc)


class ConfirmBody(BaseModel):
    """What the owner saw: the file and the preview, by their digests."""

    model_config = ConfigDict(extra="forbid")

    file_sha256: str = Field(min_length=1, max_length=64)
    preview_digest: str = Field(min_length=1, max_length=64)


@router.post(
    "/{batch_id}/confirm", response_model=None, dependencies=[Depends(require_scope("confirm", "PORTFOLIO"))]
)
def confirm_batch(batch_id: BatchId, body: ConfirmBody, db: Session = Depends(get_db)) -> dict | JSONResponse:
    try:
        done = service.confirm(
            db, batch_id, file_sha256=body.file_sha256, preview_digest=body.preview_digest
        )
    except service.BatchRefused as exc:
        return _refusal(exc)
    missing = done.follow_up.closes_missing
    return {
        **_body(done.batch),
        "rows_written": done.rows_written,
        "follow_up": {
            "recalc_from": _day_or_plain(done.follow_up.recalc_from),
            "closes_missing": (
                None if missing is None else [{"symbol": symbol, "day": day.isoformat()} for symbol, day in missing]
            ),
        },
    }
