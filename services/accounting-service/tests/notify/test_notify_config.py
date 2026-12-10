from decimal import Decimal
from pathlib import Path

import pytest

from notify.config import ConfigError, load_config, read_token

REPO = Path(__file__).resolve().parents[4]
EXAMPLE_FILE = REPO / "services/accounting-service/deploy/notify/homehub-notify.example.toml"
MINIMAL = (
    'api_base = "http://x"\n'
    'token_file = "~/tok"\n'
    'hub_base_url = "https://hub.example.invalid"\n'
    'discord_target = "discord:1"\n'
)


def test_load_config_example():
    cfg = load_config(EXAMPLE_FILE)
    assert cfg.lead_business_days == 2 and cfg.discord_target.startswith("discord:")
    assert cfg.lead_overrides == {}


def test_defaults_and_tilde(tmp_path):
    p = tmp_path / "c.toml"
    p.write_text(MINIMAL)
    cfg = load_config(p)
    assert "~" not in str(cfg.token_file) and "~" not in str(cfg.state_file)
    assert cfg.weekly_open_case_limit == 10 and cfg.expected_statement_grace_days == 7
    assert str(cfg.min_buffer) == "0"


def test_lead_overrides_keys_are_ints(tmp_path):
    p = tmp_path / "c.toml"
    p.write_text(MINIMAL + '\n[lead_overrides]\n"123" = 4\n')
    assert load_config(p).lead_overrides == {123: 4}


def test_min_buffer_string_to_decimal(tmp_path):
    p = tmp_path / "c.toml"
    p.write_text('min_buffer = "150.50"\n' + MINIMAL)
    assert str(load_config(p).min_buffer) == "150.50"


def test_missing_required_key(tmp_path):
    p = tmp_path / "c.toml"
    p.write_text('api_base = "http://x"\n')
    with pytest.raises(ConfigError) as e:
        load_config(p)
    assert "token_file" in str(e.value) or "discord_target" in str(e.value)


def test_invalid_toml_is_config_error(tmp_path):
    p = tmp_path / "c.toml"
    p.write_text("= =")
    with pytest.raises(ConfigError):
        load_config(p)


def test_read_token(tmp_path):
    p = tmp_path / "t"
    p.write_text("  secret-value\n")
    assert read_token(p) == "secret-value"
    p.write_text(" \n")
    with pytest.raises(ConfigError) as e:
        read_token(p)
    assert str(e.value) == "token"
    with pytest.raises(ConfigError) as e:
        read_token(tmp_path / "missing")
    assert "secret" not in str(e.value)


def test_read_token_non_utf8(tmp_path):
    p = tmp_path / "t"
    p.write_bytes(b"\xff\xfesecret")
    with pytest.raises(ConfigError) as e:
        read_token(p)
    assert str(e.value) == "token"


def test_cathay_defaults(tmp_path):
    p = tmp_path / "c.toml"
    p.write_text(MINIMAL)
    cfg = load_config(p)
    assert cfg.portfolio_base is None and cfg.portfolio_token_file is None
    assert (cfg.cathay_run_time.hour, cfg.cathay_run_time.minute) == (6, 40)
    assert cfg.cathay_run_grace_minutes == 15


def test_cathay_values(tmp_path):
    p = tmp_path / "c.toml"
    p.write_text(
        'portfolio_base = "http://127.0.0.1:8001/"\ncathay_run_time = "07:05"\n'
        "cathay_run_grace_minutes = 20\n" + MINIMAL
    )
    cfg = load_config(p)
    assert cfg.portfolio_base == "http://127.0.0.1:8001"
    assert (cfg.cathay_run_time.hour, cfg.cathay_run_time.minute) == (7, 5)
    assert cfg.cathay_run_grace_minutes == 20


def test_sinopac_futures_defaults_and_values(tmp_path):
    p = tmp_path / "c.toml"
    p.write_text(MINIMAL)
    cfg = load_config(p)
    assert (cfg.sinopac_futures_run_time.hour, cfg.sinopac_futures_run_time.minute) == (6, 45)
    assert cfg.sinopac_futures_run_grace_minutes == 15
    p.write_text('sinopac_futures_run_time = "07:10"\nsinopac_futures_run_grace_minutes = 5\n' + MINIMAL)
    cfg = load_config(p)
    assert (cfg.sinopac_futures_run_time.hour, cfg.sinopac_futures_run_time.minute) == (7, 10)
    assert cfg.sinopac_futures_run_grace_minutes == 5
    assert (cfg.cathay_run_time.hour, cfg.cathay_run_time.minute) == (6, 40)  # independent of the 國泰 keys


def test_portfolio_token_file_expands_tilde(tmp_path):
    p = tmp_path / "c.toml"
    p.write_text('portfolio_token_file = "~/.config/portfolio-token"\n' + MINIMAL)
    assert load_config(p).portfolio_token_file == Path("~/.config/portfolio-token").expanduser()


@pytest.mark.parametrize(
    "line,key",
    [
        ('portfolio_base = ""', "portfolio_base"),
        ("portfolio_base = 5", "portfolio_base"),
        ('portfolio_token_file = ""', "portfolio_token_file"),
        ("portfolio_token_file = 5", "portfolio_token_file"),
        ('cathay_run_time = "6:40"', "cathay_run_time"),
        ('cathay_run_time = "25:00"', "cathay_run_time"),
        ("cathay_run_time = 640", "cathay_run_time"),
        ('cathay_run_time = " 6:40"', "cathay_run_time"),
        ('cathay_run_time = "+6:40"', "cathay_run_time"),
        ('cathay_run_time = "06: 5"', "cathay_run_time"),
        ("cathay_run_grace_minutes = -1", "cathay_run_grace_minutes"),
        ("cathay_run_grace_minutes = 1440", "cathay_run_grace_minutes"),
        ('cathay_run_grace_minutes = "15"', "cathay_run_grace_minutes"),
        ("cathay_run_grace_minutes = true", "cathay_run_grace_minutes"),
        ('sinopac_futures_run_time = "6:45"', "sinopac_futures_run_time"),
        ('sinopac_futures_run_time = "24:00"', "sinopac_futures_run_time"),
        ("sinopac_futures_run_time = 645", "sinopac_futures_run_time"),
        ("sinopac_futures_run_grace_minutes = -1", "sinopac_futures_run_grace_minutes"),
        ("sinopac_futures_run_grace_minutes = 1440", "sinopac_futures_run_grace_minutes"),
        ('sinopac_futures_run_grace_minutes = "15"', "sinopac_futures_run_grace_minutes"),
    ],
)
def test_cathay_invalid(tmp_path, line, key):
    p = tmp_path / "c.toml"
    p.write_text(line + "\n" + MINIMAL)
    with pytest.raises(ConfigError) as e:
        load_config(p)
    assert str(e.value) == key


# --- #286: hub_base_url is printed in every message ---

def _hub(tmp_path, value: str):
    p = tmp_path / "c.toml"
    p.write_text(MINIMAL.replace('"https://hub.example.invalid"', value))
    return load_config(p)


@pytest.mark.parametrize("bad", [
    '"hub.example.invalid"', '"ftp://hub.example.invalid"', '"https://user@hub.example.invalid"',
    '"https://user:pw@hub.example.invalid"', '"https://hub.example.invalid/a b"', '"https://hub.example.invalid/<x>"',
    '"https://hub.example.invalid/*x*"', '"https:///path"', '"https://hub.example.invalid/?q=1"',
    '"https://hub.example.invalid/#frag"', '"https://hub.example.invalid:port"', '"https://[::1"',
    '"https://hub.example.invalid/`x`"', '"https://hub.example.invalid/@everyone"',
    '"https://."', '"https://a..b"', '"https://-x-"', '"https://hub.example.invalid:"', '"http://[::1]:18080"',
])
def test_hub_base_url_must_be_a_printable_http_url(tmp_path, bad):
    with pytest.raises(ConfigError) as e:
        _hub(tmp_path, bad)
    assert str(e.value) == "hub_base_url"


@pytest.mark.parametrize("ok, stored", [
    ('"https://hub.example.invalid"', "https://hub.example.invalid"),
    ('" https://hub.example.invalid/hub/ "', "https://hub.example.invalid/hub"),
    ('"http://127.0.0.1:18080"', "http://127.0.0.1:18080"),
    ('"https://host.tailnet-name.ts.net"', "https://host.tailnet-name.ts.net"),
])
def test_hub_base_url_accepts_plain_urls(tmp_path, ok, stored):
    assert _hub(tmp_path, ok).hub_base_url == stored


def test_weekly_finance_defaults(tmp_path):
    p = tmp_path / "c.toml"
    p.write_text(MINIMAL)
    cfg = load_config(p)
    assert cfg.weekly_finance is True
    assert cfg.weekly_anomaly_min == Decimal("500") and cfg.weekly_budget_lead == 0.10


def test_weekly_finance_values(tmp_path):
    p = tmp_path / "c.toml"
    p.write_text('weekly_finance = false\nweekly_anomaly_min = "1200"\nweekly_budget_lead = 0.25\n' + MINIMAL)
    cfg = load_config(p)
    assert cfg.weekly_finance is False
    assert cfg.weekly_anomaly_min == Decimal("1200") and cfg.weekly_budget_lead == 0.25


def test_weekly_anomaly_min_integer_and_budget_lead_int(tmp_path):
    p = tmp_path / "c.toml"
    p.write_text("weekly_anomaly_min = 800\nweekly_budget_lead = 1\n" + MINIMAL)
    cfg = load_config(p)
    assert cfg.weekly_anomaly_min == Decimal("800") and cfg.weekly_budget_lead == 1


@pytest.mark.parametrize("line,key", [
    ('weekly_finance = "yes"', "weekly_finance"),
    ('weekly_anomaly_min = "-1"', "weekly_anomaly_min"),
    ('weekly_anomaly_min = "abc"', "weekly_anomaly_min"),
    ('weekly_anomaly_min = "NaN"', "weekly_anomaly_min"),
    ("weekly_anomaly_min = true", "weekly_anomaly_min"),
    ("weekly_budget_lead = 1.5", "weekly_budget_lead"),
    ("weekly_budget_lead = -0.1", "weekly_budget_lead"),
    ("weekly_budget_lead = true", "weekly_budget_lead"),
    ('weekly_budget_lead = "0.1"', "weekly_budget_lead"),
])
def test_weekly_finance_bad_values_name_the_key(tmp_path, line, key):
    p = tmp_path / "c.toml"
    p.write_text(line + "\n" + MINIMAL)
    with pytest.raises(ConfigError, match=key):
        load_config(p)
