"""`policy_service.cap_exempt_actions` / `cap_exempt` derive from the registered actions' `budget_exempt` flag at call
time (issue #245)."""
from __future__ import annotations

from app.services import policy_service
from app.services import reconciliation_actions as registry


def test_cap_exempt_actions_exact_set() -> None:
    assert policy_service.cap_exempt_actions() == frozenset({"book_settlement", "book_dividend"})


def test_cap_exempt_actions_matches_registered_budget_exempt_flag() -> None:
    exempt = policy_service.cap_exempt_actions()
    assert exempt
    for name in exempt:
        assert name in registry.ACTIONS
        assert type(registry.ACTIONS[name]).budget_exempt is True
    for name, action in registry.ACTIONS.items():
        if name not in exempt:
            assert getattr(type(action), "budget_exempt", False) is False


def test_cap_exempt_reads_budget_exempt_at_call_time(monkeypatch) -> None:
    assert policy_service.cap_exempt("book_settlement") is True
    monkeypatch.setattr(registry.ACTIONS["book_settlement"], "budget_exempt", False)
    assert policy_service.cap_exempt("book_settlement") is False
    assert "book_settlement" not in policy_service.cap_exempt_actions()
