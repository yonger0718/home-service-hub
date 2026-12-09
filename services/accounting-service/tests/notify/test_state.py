from datetime import date, datetime, timedelta, timezone
import json
from decimal import Decimal

from notify.state import LastSend, SourceState, State, StatementState, load_state, save_state


def _state():
    return State(
        statements={7: StatementState(date(2026, 11, 3)), -9: StatementState(date(2026, 11, 2))},
        sources={76: SourceState(Decimal("3900"))},
        skips_seen={41},
        last_daily_run=datetime(2026, 11, 3, 7, 0, tzinfo=timezone.utc),
        last_weekly_run=None,
        last_send=LastSend(date(2026, 11, 3), frozenset({"new:7"})),
    )


def test_state_roundtrip_and_corrupt(tmp_path, capsys):
    p = tmp_path / "s" / "state.json"
    st = _state()
    save_state(p, st)
    assert load_state(p) == st
    assert oct(p.stat().st_mode)[-3:] == "600" and oct(p.parent.stat().st_mode)[-3:] == "700"
    p.write_text("{")
    assert load_state(p) == State.empty()
    assert capsys.readouterr().err.count("\n") == 1


def test_missing_is_empty(tmp_path, capsys):
    assert load_state(tmp_path / "nope.json") == State.empty()
    assert capsys.readouterr().err == ""


def test_none_fields_roundtrip(tmp_path):
    p = tmp_path / "state.json"
    st = State.empty()
    st.statements[1] = StatementState(None)
    st.sources[2] = SourceState(None)
    save_state(p, st)
    assert load_state(p) == st


def test_wrong_shape_is_empty(tmp_path):
    p = tmp_path / "state.json"
    p.write_text('{"statements": {"x": {"first_notified": "bad"}}}')
    assert load_state(p) == State.empty()


def test_non_utf8_state_is_empty(tmp_path, capsys):
    p = tmp_path / "state.json"
    p.write_bytes(b"\xff\xfe")
    assert load_state(p) == State.empty()
    assert capsys.readouterr().err.count("\n") == 1


TZ8 = timezone(timedelta(hours=8))


def test_net_worth_roundtrip(tmp_path):
    path = tmp_path / "s.json"
    st = State.empty()
    st.last_weekly_net_worth = Decimal("1234000.50")
    save_state(path, st)
    assert load_state(path).last_weekly_net_worth == Decimal("1234000.50")


def test_state_file_without_net_worth_key_loads(tmp_path, capsys):
    path = tmp_path / "s.json"
    original = State.empty()
    original.last_daily_run = datetime(2026, 11, 20, 7, 0, tzinfo=TZ8)
    save_state(path, original)
    data = json.loads(path.read_text())
    del data["last_weekly_net_worth"]
    path.write_text(json.dumps(data))
    loaded = load_state(path)
    assert loaded.last_weekly_net_worth is None and loaded.last_daily_run == original.last_daily_run
    assert capsys.readouterr().err == ""


def test_state_file_with_a_null_net_worth_loads(tmp_path, capsys):
    path = tmp_path / "s.json"
    st = State.empty()
    st.last_daily_run = datetime(2026, 11, 20, 7, 0, tzinfo=TZ8)
    st.last_send = LastSend(date(2026, 11, 20), frozenset({"k"}))
    save_state(path, st)
    assert json.loads(path.read_text())["last_weekly_net_worth"] is None
    loaded = load_state(path)
    assert (loaded.last_weekly_net_worth, loaded.last_daily_run, loaded.last_send) == (
        None, st.last_daily_run, st.last_send)
    assert capsys.readouterr().err == ""
