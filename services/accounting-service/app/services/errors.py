"""Service-layer errors shared by every write service; routers map them to HTTP (app.routers.errors)."""


class ValidationError(Exception):
    """A request is well-formed but violates a ledger rule; HTTP 422 naming `field`."""

    def __init__(self, field: str, message: str):
        super().__init__(f"{field}: {message}")
        self.field = field
        self.message = message


class CodedValidationError(ValidationError):
    """A 422 whose message starts with a stable code: `<code>` or `<code>: <detail>` (reconciliation actions)."""

    def __init__(self, field: str, code: str, detail: str | None = None):
        super().__init__(field, code if detail is None else f"{code}: {detail}")
        self.code = code


class ConflictError(Exception):
    """The write conflicts with existing rows (in use, reward entry, ...); HTTP 409."""


class NotFoundError(Exception):
    """The target row does not exist; HTTP 404."""


# Codes of the split rework (§1.6). A 409 message is "<code>" or "<code>: <detail>"; the SPA matches the prefix.
MEMBER_NOT_FOUND = "member_not_found"  # the 404 of an id that is not a member of the group
MEMBER_LOCKED = "member_locked"
MEMBERS_UNCONFIRMED = "members_unconfirmed"  # JSON detail: omitted members and their fee / discount children
ALREADY_GROUPED = "already_grouped"
ENTRY_LOCKED = "entry_locked"
KIND_NOT_SPLITTABLE = "kind_not_splittable"
GROUP_SCHEDULED = "group_scheduled"
RETRY = "retry"
# Codes of merge / release (POST /splits/merge, POST /splits/{group_id}/release), all 409.
NOT_MERGEABLE = "not_mergeable"  # "<reason>: <detail>": child, transfer, scheduled, kind, currency, date_span
NOT_RELEASABLE = "not_releasable"  # "<reason>: <detail>": child, transfer, kind
STATEMENT_MATCHED = "statement_matched"  # JSON detail: the owner's / policy's matches and how each is released
MATCHES_UNCONFIRMED = "matches_unconfirmed"  # JSON detail: the automatic matches `?release_matches=true` releases
SETTLEMENT_MATCHED = "settlement_matched"  # JSON detail: matches on settlement / dividend lines the feed books
INVOICE_LINKED = "invoice_linked"  # JSON detail: the group, the e-invoice and how it is unlinked


class CodedConflictError(ConflictError):
    """A 409 whose message starts with a stable code: `<code>` or `<code>: <detail>`."""

    def __init__(self, code: str, detail: str | None = None):
        super().__init__(code if detail is None else f"{code}: {detail}")
        self.code = code


def violates(exc, name: str) -> bool:
    """Whether a database `IntegrityError` is the unique violation (SQLSTATE 23505) of the constraint or unique
    index `name`, as the driver names it. The message is never searched (it quotes row values, which may hold the
    name): a violation the driver does not name is not a match and propagates."""
    orig = exc.orig
    return (getattr(orig, "pgcode", None) == "23505"
            and getattr(getattr(orig, "diag", None), "constraint_name", None) == name)
