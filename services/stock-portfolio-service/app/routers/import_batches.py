"""Firstrade import batches: post a file, read its preview, reject it, confirm it; the folder job's run report and
mail days.

Posting and rejecting need the ``write`` scope like every other write; confirming also needs ``confirm``. An undo
has no route: it is a command of ``app.cli.import_batches``.
"""

from __future__ import annotations

import re
from datetime import date
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, File, Path, Query, Response, UploadFile
from fastapi.responses import JSONResponse
from pydantic import BaseModel, BeforeValidator, ConfigDict, Field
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


FileCount = Annotated[int, Field(strict=True, ge=0, le=10_000)]


class FolderRunBody(BaseModel):
    """A run of the folder job: result and counts. There is no field for a file."""

    model_config = ConfigDict(extra="forbid")

    result: Literal["ok", "failed"]
    # The job's fixed codes and nothing else: the field must not become a way to store free text.
    error_kind: str | None = Field(
        default=None,
        pattern=(
            r"^(drive_listing|drive_download|state_file|state_write|mail_days_file|mail_days_listing"
            r"|portfolio_unreachable|portfolio_body|internal_error|portfolio_http_[0-9]{3})$"
        ),
    )
    files_seen: FileCount
    files_posted: FileCount
    files_known: FileCount
    files_skipped: FileCount
    files_failed: FileCount


@router.post("/folder-runs", status_code=201, response_model=None)
def report_folder_run(body: FolderRunBody, db: Session = Depends(get_db)) -> dict | JSONResponse:
    try:
        run = service.record_folder_run(
            db, result=body.result, error_kind=body.error_kind,
            counts=body.model_dump(include=set(service.FOLDER_RUN_COUNTS)),
        )
    except service.BatchRefused as exc:
        return _refusal(exc)
    return service.folder_run_out(run)


def _iso_day(value: object) -> date:
    """A calendar day as ``YYYY-MM-DD`` and nothing else (no number, no time of day)."""
    if not isinstance(value, str) or not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", value):
        raise ValueError("a day is written YYYY-MM-DD")
    return date.fromisoformat(value)


class MailDaysBody(BaseModel):
    """The days of the broker's trade mails, and nothing else about them."""

    model_config = ConfigDict(extra="forbid")

    days: list[Annotated[date, BeforeValidator(_iso_day)]] = Field(max_length=400)


@router.put("/mail-days", response_model=None)
def put_mail_days(body: MailDaysBody, db: Session = Depends(get_db)) -> dict | JSONResponse:
    try:
        return service.store_mail_days(db, body.days)
    except service.BatchRefused as exc:
        return _refusal(exc)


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
