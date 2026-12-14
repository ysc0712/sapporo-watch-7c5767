from dataclasses import dataclass
from datetime import date, timedelta
from typing import Mapping

from .models import DailyHistory

HISTORY_DAYS = 7


@dataclass(frozen=True)
class Baseline:
    valid_days: int
    sum_krw: int | None
    provider_history: bool

    @property
    def average(self) -> float | None:
        return round(self.sum_krw / HISTORY_DAYS, 2) if self.sum_krw is not None else None

    def qualifies(self, price: int, threshold: int) -> bool:
        return self.sum_krw is not None and (
            price * HISTORY_DAYS * 100 <= self.sum_krw * (100 - threshold)
        )

    def discount(self, price: int) -> float | None:
        if self.sum_krw is None:
            return None
        value = round((self.sum_krw - price * HISTORY_DAYS) * 100 / self.sum_krw, 1)
        return value or 0.0


def previous_days(today: date) -> tuple[date, ...]:
    return tuple(today - timedelta(days=offset) for offset in range(HISTORY_DAYS, 0, -1))


def baseline(days: Mapping[str, DailyHistory], today: date) -> Baseline:
    records = [
        days[day.isoformat()] for day in previous_days(today)
        if day.isoformat() in days and days[day.isoformat()].minimum > 0
    ]
    return Baseline(
        len(records),
        sum(day.minimum for day in records) if len(records) == HISTORY_DAYS else None,
        any("approved_history" in day.provenance for day in records),
    )
