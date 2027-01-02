from uuid import UUID

from fastapi import APIRouter, Depends, Request
from sqlalchemy.orm import Session

from ..auth import method_scope, require_admin_to_confirm
from ..database import get_db
from ..schemas.writes import TransferIn, TransferOut
from ..services import entry_write_service, reward_engine, transfer_service
from .errors import service_errors

router = APIRouter(prefix="/transfers", tags=["Transfers"], dependencies=[Depends(method_scope())])


def _out(db: Session, group_id: UUID) -> dict:
    with service_errors():
        out_leg, in_leg = transfer_service.transfer_legs(db, group_id)
    return {"transfer_group_id": group_id, "out_entry_id": out_leg.id, "in_entry_id": in_leg.id}


@router.post("", response_model=TransferOut, status_code=201)
def post_transfer(payload: TransferIn, db: Session = Depends(get_db)):
    with service_errors():
        group_id = transfer_service.create_transfer(db, payload)
    db.commit()
    return _out(db, group_id)


@router.put("/{group_id}", response_model=TransferOut)
def put_transfer(group_id: UUID, payload: TransferIn, request: Request, drop_children: bool = False,
                 confirm_first_reward: bool = False, first_reward_token: str | None = None,
                 db: Session = Depends(get_db)):
    """A leg's stored fee / discount child the payload does not carry is dropped only with `?drop_children=true`
    (409 `children_unconfirmed`, #396); the parameter needs the admin scope.

    `?confirm_first_reward=true` (#585; admin scope): confirms creating the first engine accrual for a linked rule
    on a MOZE-era transfer leg (409 `first_reward_unconfirmed`); send the preview's `first_reward_token` too.

    Optional fields omitted from the body (`entry_time`, `posted_date`, `category_id`, `name`, `merchant`,
    `description`, `project_id`, `reward_rule_ids` and `tags`) keep their stored value; `null` (and `[]` for lists)
    clears. `out_amount` stays required and `in_amount` keeps its current meaning. A kept value that no longer fits
    the update answers 422 naming that field and nothing is written."""
    require_admin_to_confirm(request, drop_children)
    require_admin_to_confirm(request, confirm_first_reward)
    with service_errors(), reward_engine.first_reward_confirmation(
        db, path=request.url.path, payload=payload.model_dump(mode="json", exclude_unset=True),
        confirmed=confirm_first_reward, first_reward_token=first_reward_token,
        drop_children=drop_children,
    ):
        transfer_service.update_transfer(db, group_id, payload, drop_children=drop_children,
                                         confirm_first_reward=confirm_first_reward,
                                         keep=entry_write_service.omitted_keepable(payload))
    db.commit()
    return _out(db, group_id)
