"""Static guard: forbidden Plaid endpoint paths must never appear in adapter or service code."""

from pathlib import Path

FORBIDDEN_STRINGS = (
    "/identity/",
    "/auth/",
    "/transactions/get",
    "/transactions/sync",
    "/item/remove",
    "/asset_report",
    "/sandbox/",
)

ALLOWED_SUBSTRINGS = ("/investments/transactions/get",)


def _python_files(root: Path) -> list[Path]:
    return sorted(p for p in root.rglob("*.py") if "__pycache__" not in p.parts)


def test_no_forbidden_plaid_endpoints_in_shared_lib_or_service():
    repo_root = Path(__file__).resolve().parents[4]
    trees = [
        repo_root / "services/shared-python-lib/shared_lib/plaid_link",
        repo_root / "services/stock-portfolio-service/app",
    ]

    for tree in trees:
        assert tree.is_dir(), f"expected source tree to exist: {tree}"

    violations: list[str] = []
    for tree in trees:
        for path in _python_files(tree):
            text = path.read_text(encoding="utf-8")
            scrubbed = text
            for allowed in ALLOWED_SUBSTRINGS:
                scrubbed = scrubbed.replace(allowed, "")
            for forbidden in FORBIDDEN_STRINGS:
                if forbidden in scrubbed:
                    violations.append(f"{path.relative_to(repo_root)} contains {forbidden!r}")

    assert not violations, "Forbidden Plaid endpoint strings found:\n" + "\n".join(violations)
