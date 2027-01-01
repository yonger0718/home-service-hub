"""The database session must preserve Taipei calendar dates, including server defaults."""
from zoneinfo import ZoneInfo

from sqlalchemy import func, select, text


def test_session_calendar_date_and_server_defaults_are_taipei(db_session):
    # Do not SET TimeZone here: a differently configured database must fail this test.
    assert db_session.scalar(text("SHOW TimeZone")) == "Asia/Taipei"
    day, instant = db_session.execute(select(func.current_date(), func.now())).one()
    assert day == instant.astimezone(ZoneInfo("Asia/Taipei")).date()

    # A fixed 00:30 Taipei instant also catches UTC sessions outside the vulnerable hours.
    boundary_day = db_session.scalar(text("SELECT TIMESTAMPTZ '2027-03-31 16:30:00+00'::date"))
    assert boundary_day.isoformat() == "2027-04-01"

    # Exercise the same CURRENT_DATE / now() expressions used by server defaults.
    db_session.execute(text("""
        CREATE TEMP TABLE taipei_calendar_defaults (
            day date DEFAULT CURRENT_DATE,
            created_at timestamptz DEFAULT now()
        ) ON COMMIT DROP
    """))
    default_day, created_at = db_session.execute(text(
        "INSERT INTO taipei_calendar_defaults DEFAULT VALUES RETURNING day, created_at"
    )).one()
    assert default_day == day
    assert default_day == created_at.astimezone(ZoneInfo("Asia/Taipei")).date()
