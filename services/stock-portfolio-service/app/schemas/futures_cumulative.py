"""Response of ``GET /api/portfolio/futures/cumulative`` (spec 2026-11-28 Part 1); amounts are strings."""
from __future__ import annotations

from typing import Optional

from pydantic import BaseModel


class CumulativePointOut(BaseModel):
    date: str
    pnl: str


class FuturesCumulative(BaseModel):
    start: Optional[str]
    points: list[CumulativePointOut]
    latest: Optional[CumulativePointOut]
    ends_early: Optional[str]
