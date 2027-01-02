"""Every PostgreSQL engine from shared_lib carries the Taipei session time zone (#653)."""
import pytest
from sqlalchemy import event

from shared_lib.database import create_taipei_engine, session_connect_args

PG_URL = "postgresql://user:pw@127.0.0.1:5432/example"
OPTION = "-c TimeZone=Asia/Taipei"


class _Stop(Exception):
    pass


def _driver_options(url, **kwargs):
    """The `options` the DBAPI connect call would receive (captured before any network connection)."""
    engine = create_taipei_engine(url, **kwargs)
    seen = {}

    @event.listens_for(engine, "do_connect")
    def _capture(dialect, conn_rec, cargs, cparams):
        seen.update(cparams)
        raise _Stop

    try:
        with pytest.raises(_Stop):
            engine.connect()
    finally:
        engine.dispose()
    return seen.get("options")


def test_postgres_connect_args_gain_the_taipei_option():
    assert session_connect_args(PG_URL) == {"options": OPTION}


def test_existing_options_and_arguments_are_kept():
    args = session_connect_args(PG_URL, {"keepalives": 1, "options": "-c lock_timeout=30s"})
    assert args == {"keepalives": 1, "options": f"-c lock_timeout=30s {OPTION}"}
    assert session_connect_args(PG_URL, args) == args  # applying twice adds nothing


def test_caller_dict_is_not_mutated():
    given = {"keepalives": 1}
    session_connect_args(PG_URL, given)
    assert given == {"keepalives": 1}


def test_url_options_survive_at_the_driver():
    url = PG_URL + "?options=-c%20lock_timeout%3D30s"
    assert _driver_options(url) == f"-c lock_timeout=30s {OPTION}"


def test_explicit_connect_args_options_win_over_the_url_as_before():
    url = PG_URL + "?options=-c%20lock_timeout%3D30s"
    assert _driver_options(url, connect_args={"options": "-c statement_timeout=60s"}) == (
        f"-c statement_timeout=60s {OPTION}")


@pytest.mark.parametrize("earlier", [
    f"{OPTION} -c TimeZone=UTC",
    "-c timezone=UTC",
    "--TimeZone=UTC",
])
def test_the_taipei_option_is_always_last(earlier):
    # libpq applies the settings in order: the last TimeZone wins.
    options = session_connect_args(PG_URL, {"options": earlier})["options"]
    assert options == f"{earlier} {OPTION}"
    assert _driver_options(PG_URL + "?options=" + earlier.replace(" ", "%20").replace("=", "%3D")) == options


def test_other_dialects_are_left_alone():
    assert session_connect_args("sqlite://", {"check_same_thread": False}) == {"check_same_thread": False}
    create_taipei_engine("sqlite://").dispose()  # sqlite would reject an `options` argument
