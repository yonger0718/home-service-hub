"""File uploads for a broker that broker sync feeds are refused.

The file importers and broker sync do not know each other's fingerprints: the same trade read from a file and
posted from the source's feed becomes two ledger rows. So a broker has one way in. A file is refused when its
broker

- has an automatic connection (whatever the connection's status: an expired login is repaired with ``relink``,
  not bridged with a file), or
- has rows that broker sync posted into the ledger, also when the connection is no longer the automatic one.

``BROKER_FILE_UPLOAD_ALLOWED`` (see ``settings.file_upload_allowed_brokers``) lifts the refusal for the brokers it
names. It is read from the service's environment only; no request can set it.

The check alone would leave a gap: a file passes it, a connection of its broker becomes automatic, sync and
posting run, and only then the file's rows are committed, unseen by the posting checks. ``locks.broker_way_in_lock``
closes it: an import holds the broker's lock shared from before the check until its last commit, and a connection
becomes automatic only under the exclusive lock.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass

from sqlalchemy.orm import Session

from ...models.broker_sync import BrokerConnection, BrokerSourceTransaction
from .settings import file_upload_allowed_brokers

AUTOMATIC = "automatic"
POSTED = "posted"


@dataclass(frozen=True)
class Refusal:
    broker: str
    connection_id: int
    cause: str  # AUTOMATIC or POSTED

    @property
    def message(self) -> str:
        if self.cause == AUTOMATIC:
            why = f"comes in through broker sync (connection {self.connection_id})"
        else:
            why = f"has ledger rows that broker sync posted (connection {self.connection_id})"
        return (
            f"{self.broker} {why}; a file upload would book the same trades a second time. "
            "No ledger entries were written."
        )


def name(broker: object) -> str:
    """A broker (enum or text) as the upper-case ledger name; empty when there is none."""
    return _name(broker)


def _name(broker: object) -> str:
    return str(getattr(broker, "value", broker) or "").strip().upper()


def refusals(
    db: Session, brokers: Iterable[object], *, environ: Mapping[str, str] | None = None
) -> list[Refusal]:
    """One refusal per broker in ``brokers`` that broker sync feeds, in name order."""
    wanted = {_name(broker) for broker in brokers} - {""} - file_upload_allowed_brokers(environ)
    if not wanted:
        return []
    found: dict[str, Refusal] = {}
    automatic = (
        db.query(BrokerConnection.broker, BrokerConnection.id)
        .filter(BrokerConnection.automatic.is_(True))
        .order_by(BrokerConnection.id)
        .all()
    )
    for broker, connection_id in automatic:
        if _name(broker) in wanted:
            found.setdefault(_name(broker), Refusal(_name(broker), connection_id, AUTOMATIC))
    posted = (
        db.query(BrokerConnection.broker, BrokerConnection.id)
        .join(BrokerSourceTransaction, BrokerSourceTransaction.connection_id == BrokerConnection.id)
        .filter(BrokerSourceTransaction.state == "posted")
        .distinct()
        .order_by(BrokerConnection.id)
        .all()
    )
    for broker, connection_id in posted:
        if _name(broker) in wanted:
            found.setdefault(_name(broker), Refusal(_name(broker), connection_id, POSTED))
    return [found[broker] for broker in sorted(found)]
