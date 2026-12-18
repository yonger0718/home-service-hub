"""E-invoice import and matcher run (spec §6, §7), owner actions, mutes and preferences (§7.5, §8). Behind
`require_feature()`; the worker's `ingest` scope posts the parsed CSV and triggers `/match`; every owner route
needs `write`, the rollout runbook dismiss `admin`. Static paths are declared before the `/{invoice_id}` routes."""
from collections.abc import Iterator
from contextlib import contextmanager

from fastapi import APIRouter, Depends, Path, Query, Response
from sqlalchemy.orm import Session

from ..auth import require, require_feature
from ..database import get_db
from ..schemas.einvoices import (
    EinvoiceDismissedOut, EinvoiceDismissIn, EinvoiceImportIn, EinvoiceImportOut, EinvoiceLinkIn, EinvoiceMatchOut, EinvoiceMuteOut,
    EinvoicePickerOut, EinvoicePreferencesIn, EinvoicePreferencesOut, EinvoiceReplaceIn, EinvoiceReplaceOut,
    EinvoiceRestoreIn, EinvoiceStateOut, EinvoiceTargetOut, RunbookDismissIn, RunbookDismissOut,
)
from ..services import einvoice_matcher, einvoice_read, einvoice_service, settings_service
from .errors import service_errors

router = APIRouter(prefix="/einvoices", tags=["E-invoices"], dependencies=[Depends(require_feature())])

INGEST = [Depends(require("ingest"))]
READ = [Depends(require("read"))]
WRITE = [Depends(require("write"))]
ADMIN = [Depends(require("admin"))]


@contextmanager
def _writes() -> Iterator[None]:
    """`service_errors()` plus a deadlock / serialization failure as the 409 `retry`; the commit goes inside."""
    with service_errors(), einvoice_service.lock_conflicts_as_retry():
        yield


@router.post("/import", response_model=EinvoiceImportOut, dependencies=INGEST)
def ingest(body: EinvoiceImportIn, db: Session = Depends(get_db)):
    with _writes():
        einvoice_service.lock(db)
        counts = einvoice_service.import_invoices(db, body)
        match_out = einvoice_matcher.run_matcher(db)  # same transaction as the import
        db.commit()
    return {**counts, "match": match_out}


@router.post("/match", response_model=EinvoiceMatchOut, dependencies=INGEST)
def match(db: Session = Depends(get_db)):
    with _writes():
        out = einvoice_matcher.run_matcher(db)
        db.commit()
    return out


def _preferences(db: Session, settings: dict) -> dict:
    return {"enabled": settings["enabled"], "remind_unmatched": settings["remind_unmatched"],
            "date_window_days": settings["date_window_days"], "mute_prompt_after": settings["mute_prompt_after"],
            **einvoice_service.preference_status(db), "version": settings["version"]}


@router.get("/mutes", response_model=list[EinvoiceMuteOut], dependencies=WRITE)
def list_mutes(db: Session = Depends(get_db)):
    return einvoice_service.list_mutes(db)


@router.post("/mutes/{tax_id}", status_code=204, dependencies=WRITE)
def create_mute(tax_id: str = Path(max_length=16, pattern=r"^[0-9A-Za-z]+$"), db: Session = Depends(get_db)):
    """Idempotent; the 復原 of a mute removal (settings 恢復提醒)."""
    with _writes():
        einvoice_service.create_mute(db, tax_id)
        db.commit()
    return Response(status_code=204)


@router.delete("/mutes/{tax_id}", status_code=204, dependencies=WRITE)
def delete_mute(tax_id: str, db: Session = Depends(get_db)):
    with _writes():
        einvoice_service.delete_mute(db, tax_id)
        db.commit()
    return Response(status_code=204)


@router.get("/preferences", response_model=EinvoicePreferencesOut, dependencies=WRITE)
def get_preferences(db: Session = Depends(get_db)):
    return _preferences(db, settings_service.read_einvoice_settings(db))


@router.patch("/preferences", response_model=EinvoicePreferencesOut, dependencies=WRITE)
def patch_preferences(body: EinvoicePreferencesIn, db: Session = Depends(get_db)):
    with service_errors():
        settings = settings_service.merge_einvoice_preferences(db, body.model_dump(include=body.model_fields_set))
    db.commit()
    return _preferences(db, settings)


@router.post("/runbook-dismiss", response_model=RunbookDismissOut, dependencies=ADMIN)  # rollout step (R1)
def runbook_dismiss(body: RunbookDismissIn, db: Session = Depends(get_db)):
    with _writes():
        out = einvoice_service.runbook_dismiss(db, body.invoices)
        db.commit()
    return out


@router.get("/dismissed", response_model=list[EinvoiceDismissedOut], dependencies=READ)
def dismissed(db: Session = Depends(get_db)):
    return einvoice_read.dismissed_invoices(db)


@router.get("/picker", response_model=EinvoicePickerOut, dependencies=READ)
def picker(entry_id: int = Query(), replace: bool = Query(False), db: Session = Depends(get_db)):
    with service_errors():
        return einvoice_read.picker(db, entry_id, replace=replace)


@router.get("/{invoice_id}/targets", response_model=list[EinvoiceTargetOut], dependencies=READ)
def targets(invoice_id: int, days: int = Query(14, ge=1, le=60), db: Session = Depends(get_db)):
    with service_errors():
        return einvoice_read.invoice_targets(db, invoice_id, days=days)


@router.post("/{invoice_id}/link", response_model=EinvoiceStateOut, dependencies=WRITE)
def link(invoice_id: int, body: EinvoiceLinkIn, db: Session = Depends(get_db)):
    with _writes():
        out = einvoice_service.link(db, invoice_id, entry_id=body.entry_id, group_id=body.group_id,
                                     if_unlinked=body.if_unlinked)
        db.commit()
    return out


@router.post("/{invoice_id}/unlink", response_model=EinvoiceStateOut, dependencies=WRITE)
def unlink(invoice_id: int, db: Session = Depends(get_db)):
    with _writes():
        out = einvoice_service.unlink(db, invoice_id)
        db.commit()
    return out


@router.post("/{invoice_id}/replace", response_model=EinvoiceReplaceOut, dependencies=WRITE)
def replace(invoice_id: int, body: EinvoiceReplaceIn, db: Session = Depends(get_db)):
    with _writes():
        out = einvoice_service.replace(db, invoice_id, with_invoice_id=body.with_invoice_id,
                                       expect_entry_id=body.entry_id, expect_group_id=body.group_id)
        db.commit()
    return out


@router.post("/{invoice_id}/dismiss", response_model=EinvoiceStateOut, dependencies=WRITE)
def dismiss(invoice_id: int, body: EinvoiceDismissIn | None = None, db: Session = Depends(get_db)):
    with _writes():
        out = einvoice_service.dismiss(db, invoice_id, mute_seller=body.mute_seller if body else False,
                                       if_unmatched=body.if_unmatched if body else False)
        db.commit()
    return out


@router.post("/{invoice_id}/undismiss", response_model=EinvoiceStateOut, dependencies=WRITE)
def undismiss(invoice_id: int, db: Session = Depends(get_db)):
    with _writes():
        out = einvoice_service.undismiss(db, invoice_id)
        db.commit()
    return out


@router.post("/{invoice_id}/restore", response_model=EinvoiceStateOut, dependencies=WRITE)
def restore(invoice_id: int, body: EinvoiceRestoreIn | None = None, db: Session = Depends(get_db)):
    with _writes():
        out = einvoice_service.restore(
            db, invoice_id,
            expect_entry_id=body.expect_entry_id if body else None,
            expect_group_id=body.expect_group_id if body else None,
            expect_dismissed=body.expect_dismissed if body else False,
        )
        db.commit()
    return out
