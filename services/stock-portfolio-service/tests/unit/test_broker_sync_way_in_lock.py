"""One way into the ledger per broker: file imports share the lock, the switch to broker sync needs it alone."""

from contextlib import ExitStack

from app.services.broker_sync.connections import preflight, verify
from app.services.broker_sync.locks import _broker_key, broker_way_in_lock
from tests.unit.test_broker_sync_connections import (
    ACCESS_TOKEN, FakeTransport, _default_handler, _make_cipher, _make_source,
)


def _take(stack, db, broker, *, exclusive) -> bool:
    return stack.enter_context(broker_way_in_lock(db, broker, exclusive=exclusive))


def test_imports_share_the_lock_and_the_switch_waits_for_all_of_them(db_session):
    with ExitStack() as first, ExitStack() as second:
        assert _take(first, db_session, "SCHWAB", exclusive=False)
        assert _take(second, db_session, "schwab ", exclusive=False)
        with broker_way_in_lock(db_session, "SCHWAB", exclusive=True) as switched:
            assert switched is False
        first.close()
        with broker_way_in_lock(db_session, "SCHWAB", exclusive=True) as switched:
            assert switched is False
    with broker_way_in_lock(db_session, "SCHWAB", exclusive=True) as switched:
        assert switched is True


def test_no_import_gets_in_while_the_switch_is_being_made(db_session):
    with broker_way_in_lock(db_session, "SCHWAB", exclusive=True) as switching:
        assert switching is True
        with broker_way_in_lock(db_session, "SCHWAB", exclusive=False) as importing:
            assert importing is False
        with broker_way_in_lock(db_session, "SCHWAB", exclusive=True) as again:
            assert again is False
    with broker_way_in_lock(db_session, "SCHWAB", exclusive=False) as importing:
        assert importing is True


def test_brokers_do_not_share_a_lock(db_session):
    with broker_way_in_lock(db_session, "SCHWAB", exclusive=True) as one:
        with broker_way_in_lock(db_session, "IB", exclusive=True) as other:
            assert (one, other) == (True, True)


def test_the_lock_is_given_back_when_the_block_raises(db_session):
    for exclusive in (False, True):
        try:
            with broker_way_in_lock(db_session, "SCHWAB", exclusive=exclusive):
                raise RuntimeError("x")
        except RuntimeError:
            pass
    with broker_way_in_lock(db_session, "SCHWAB", exclusive=True) as taken:
        assert taken is True


def test_the_key_is_a_signed_32_bit_number_and_ignores_case_and_spaces():
    for broker in ("SCHWAB", "IB", "FIRSTRADE", "TW_CATHAY", "TW_MANUAL", "FOREIGN_MANUAL", "TW_SINOPAC"):
        assert -(2**31) <= _broker_key(broker) < 2**31
    assert _broker_key(" schwab ") == _broker_key("SCHWAB")
    assert len({_broker_key(b) for b in ("SCHWAB", "IB", "FIRSTRADE", "TW_CATHAY", "TW_MANUAL")}) == 5


def _unverified(db, cipher, broker="SCHWAB"):
    conn = preflight(db, cipher, broker=broker, environment="production")
    conn.access_token_enc = cipher.encrypt(ACCESS_TOKEN)
    conn.status = "unverified"
    db.commit()
    return conn


def test_verify_does_not_make_a_connection_automatic_while_a_file_of_its_broker_is_being_imported(db_session):
    cipher = _make_cipher()
    source = _make_source(FakeTransport(_default_handler()), env="production")
    conn = _unverified(db_session, cipher)

    with broker_way_in_lock(db_session, "SCHWAB", exclusive=False) as importing:
        assert importing is True
        during = verify(db_session, source, cipher, conn)
    after = verify(db_session, source, cipher, conn)

    assert (during.status, during.automatic) == ("active", False)
    assert "being imported" in during.automatic_reason and "run verify again" in during.automatic_reason
    assert (after.status, after.automatic, after.automatic_reason) == ("active", True, None)


def test_an_import_of_another_broker_does_not_hold_verify_back(db_session):
    cipher = _make_cipher()
    source = _make_source(FakeTransport(_default_handler()), env="production")
    conn = _unverified(db_session, cipher)

    with broker_way_in_lock(db_session, "IB", exclusive=False):
        result = verify(db_session, source, cipher, conn)

    assert result.automatic is True


def test_verify_gives_the_lock_back(db_session):
    cipher = _make_cipher()
    source = _make_source(FakeTransport(_default_handler()), env="production")
    conn = _unverified(db_session, cipher)

    assert verify(db_session, source, cipher, conn).automatic is True

    with broker_way_in_lock(db_session, "SCHWAB", exclusive=True) as free:
        assert free is True
