"""Every PostgreSQL engine from shared_lib carries the Taipei session time zone (#653)."""
from shared_lib.database import create_taipei_engine, session_connect_args

PG_URL = "postgresql://user:pw@127.0.0.1:5432/example"
OPTION = "-c TimeZone=Asia/Taipei"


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


def test_other_dialects_are_left_alone():
    assert session_connect_args("sqlite://", {"check_same_thread": False}) == {"check_same_thread": False}
    create_taipei_engine("sqlite://").dispose()  # sqlite would reject an `options` argument
