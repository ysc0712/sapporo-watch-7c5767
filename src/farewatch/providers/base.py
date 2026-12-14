from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from datetime import date, datetime
from email.utils import parsedate_to_datetime
from typing import Callable, TypeVar

from ..calendar import Itinerary, ItineraryKey
from ..config import FareProfile
from ..models import LinkPolicy, PriceKind

from ..models import Quote

T = TypeVar("T")


class ProviderFailure(RuntimeError):
    """외부 응답 본문이 없는 공급자 오류."""


class TransientFailure(ProviderFailure):
    """계약이 재요청을 허용하는 일시 오류."""


class ProviderStop(ProviderFailure):
    def __init__(self, reason: str, retry_after: int | None = None):
        super().__init__(reason)
        self.reason = reason
        self.retry_after = retry_after


class BudgetEmpty(ProviderFailure):
    """허용된 요청 수 또는 실행 시간이 소진됐다."""


def retry_after_seconds(header: str | None, now: datetime, default: int) -> int:
    try:
        if header and header.isdecimal() and len(header) <= 10:
            return max(default, int(header))
        if header:
            when = parsedate_to_datetime(header)
            return max(default, int((when - now).total_seconds()) + 1)
    except (ValueError, OverflowError, TypeError):
        pass
    return default


def check_http(
    status: int, now: datetime, *, challenge: bool = False, retry_after: str | None = None,
    min_backoff_seconds: int = 3600, transient_codes: tuple[int, ...] = (),
) -> None:
    if challenge:
        raise ProviderStop("challenge")
    if status in (401, 403):
        raise ProviderStop("access")
    if status == 429:
        raise ProviderStop("rate_limited", retry_after_seconds(retry_after, now, min_backoff_seconds))
    if status in transient_codes:
        raise TransientFailure("temporary")
    if not 200 <= status < 300:
        raise ProviderFailure("request_failed")


@dataclass(frozen=True)
class Capabilities:
    source: str
    label: str
    price_kind: PriceKind
    coverage: str
    authorized: bool = False
    production_verified: bool = False
    hard_zero: bool = False
    free_monthly_requests: int = 0
    quota_timezone: str = "Asia/Seoul"
    retention_allowed: bool = False
    publication_allowed: bool = False
    private_message_allowed: bool = False
    links: LinkPolicy = field(default_factory=LinkPolicy)
    max_calls_per_search: int = 1
    live_batch_size: int = 1
    max_calls_per_confirmation: int = 0
    max_calls_per_history: int = 0
    min_interval_seconds: float = 0
    retry_seconds: tuple[float, ...] = ()
    free_daily_requests: int | None = None
    approval_digest: str | None = None
    approval_expires_at: datetime | None = None

    def approval_active(self, now: datetime) -> bool:
        return self.approval_expires_at is None or now < self.approval_expires_at


@dataclass(frozen=True)
class HistoryObservation:
    key: ItineraryKey
    day: date
    total_krw: int
    count: int
    matching_daily_minimum: bool


class FareProvider(ABC):
    capabilities: Capabilities
    request_handler: Callable | None = None

    def request(self, perform: Callable[[], T]) -> T:
        """실 HTTP 요청은 인증·재요청을 포함해 모두 이 경계를 거친다."""
        if self.request_handler is None:
            raise BudgetEmpty("request_gate_closed")
        return self.request_handler(perform)

    @abstractmethod
    def search(self, itinerary: Itinerary, fare_profile: FareProfile) -> tuple[Quote, ...]:
        """한 날짜 쌍의 조건 일치 운임을 반환한다."""

    def search_calendar(
        self, itineraries: tuple[Itinerary, ...], fare_profile: FareProfile,
    ) -> tuple[Quote, ...]:
        """정확한 실시간 배치를 계약에서 확인했을 때만 스케줄러가 사용한다."""
        return ()

    def history(
        self, itinerary: Itinerary, fare_profile: FareProfile, days: tuple[date, ...],
    ) -> tuple[HistoryObservation, ...]:
        return ()

    def confirm(self, quote: Quote, fare_profile: FareProfile) -> Quote | None:
        return None
