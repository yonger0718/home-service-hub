from fastapi import APIRouter, Depends, Request, Response
from sqlalchemy.orm import Session

from ..auth import method_scope, require_admin_to_confirm
from ..database import get_db
from ..schemas.writes import SplitIn, SplitOut
from ..services import entry_write_service, split_service
from .errors import service_errors

router = APIRouter(prefix="/splits", tags=["Splits"], dependencies=[Depends(method_scope())])


@router.post("", response_model=SplitOut, status_code=201)
def post_split(payload: SplitIn, db: Session = Depends(get_db)):
    with service_errors():
        payload, inferred = split_service.with_default_split_reward_rules(db, payload)
        with entry_write_service.default_rules_confirmed(db, inferred):
            result = split_service.create_split_result(db, payload)
        skipped = entry_write_service.skipped_split_defaults(db, inferred)
    db.commit()
    return {**result.out(), "default_rules_skipped": skipped}


@router.put("/{group_id}", response_model=SplitOut)
def put_split(group_id: int, payload: SplitIn, request: Request, drop_children: bool = False,
              db: Session = Depends(get_db)):
    """A rewritten member's stored fee / discount child the payload does not carry is dropped only with
    `?drop_children=true` (409 `children_unconfirmed`, #396; the parameter needs the admin scope); a member left
    out of the payload goes with its children as before."""
    require_admin_to_confirm(request, drop_children)
    with service_errors():
        payload, inferred = split_service.with_default_split_reward_rules(db, payload)
        with entry_write_service.default_rules_confirmed(db, inferred):
            result = split_service.update_split(db, group_id, payload, drop_children=drop_children)
        skipped = entry_write_service.skipped_split_defaults(db, inferred)
    db.commit()
    return {**result.out(), "default_rules_skipped": skipped}


@router.delete("/{group_id}", status_code=204)
def remove_split(group_id: int, db: Session = Depends(get_db)):
    with service_errors():
        split_service.delete_split(db, group_id)
    db.commit()
    return Response(status_code=204)
