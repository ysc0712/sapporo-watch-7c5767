from __future__ import annotations

from dataclasses import asdict, dataclass, replace
from datetime import date, datetime, timedelta, timezone
import re
from typing import Any, Literal
from urllib.parse import parse_qs, unquote, urlsplit
from zoneinfo import ZoneInfo

from .calendar import Itinerary, ItineraryKey
from .config import Settings

UTC = timezone.utc
PriceKind = Literal["live", "indicative", "demo"]
Baggage = Literal["included", "excluded", "unknown"]
AlertState = Literal["pending", "sent", "failed", "unknown"]
SAFE_URL = re.compile(r"https://[A-Za-z0-9./_~%?&=:+,@!-]+", re.ASCII)
SENSITIVE_QUERY = re.compile(r"token|secret|password|api.?key|credential|signature|authorization", re.I)


def parse_time(value: str) -> datetime:
    result = datetime.fromisoformat(value)
    if result.tzinfo is None or result.utcoffset() is None:
        raise ValueError("타임스탬프에는 시간대가 필요합니다.")
    return result.astimezone(UTC)


def timestamp(value: datetime) -> str:
    return value.astimezone(UTC).isoformat().replace("+00:00", "Z")


def safe_https(url: str | None) -> bool:
    if (
        not url or len(url) > 1200 or not SAFE_URL.fullmatch(url)
        or re.search(r"%(?![0-9A-Fa-f]{2})", url)
        or re.search(r"[\x00-\x20\x7f\\\"'<>\[\]{}#]", unquote(url))
    ):
        return False
    try:
        parts = urlsplit(url)
        return bool(
            parts.hostname and "." in parts.hostname and parts.netloc == parts.hostname
            and re.fullmatch(r"[a-z0-9-]+(?:\.[a-z0-9-]+)+", parts.hostname)
            and not any(SENSITIVE_QUERY.search(key) for key in parse_qs(parts.query))
        )
    except ValueError:
        return False


@dataclass(frozen=True)
class LinkPolicy:
    hosts: tuple[str, ...] = ()
    departure_key: str = "departure"
    return_key: str = "return"
    query_keys: tuple[str, ...] = ("departure", "return")
    path_template: str | None = None
    compact_dates: bool = False

    def accepts(self, url: str | None, key: ItineraryKey) -> bool:
        if not safe_https(url):
            return False
        parts = urlsplit(url)
        if parts.hostname not in self.hosts:
            return False
        try:
            params = parse_qs(parts.query, strict_parsing=True, keep_blank_values=True,
                              max_num_fields=32)
        except ValueError:
            return False
        if not set(params).issubset(self.query_keys) or any(len(values) != 1 for values in params.values()):
            return False
        departure = key.departure.isoformat()
        returning = key.returning.isoformat()
        if self.compact_dates:
            departure, returning = departure.replace("-", ""), returning.replace("-", "")
        if self.path_template:
            return parts.path == self.path_template.format_map({"departure": departure, "return": returning})
        return params.get(self.departure_key) == [departure] and params.get(self.return_key) == [returning]


@dataclass(frozen=True)
class Leg:
    origin: str
    destination: str
    date: date
    stops: int
    flight_ids: tuple[str, ...] = ()
    departure_at: datetime | None = None
    arrival_at: datetime | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            **asdict(self), "date": self.date.isoformat(),
            "departure_at": timestamp(self.departure_at) if self.departure_at else None,
            "arrival_at": timestamp(self.arrival_at) if self.arrival_at else None,
        }

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> Leg:
        return cls(
            **{**raw, "date": date.fromisoformat(raw["date"]),
               "flight_ids": tuple(raw["flight_ids"]),
               "departure_at": parse_time(raw["departure_at"]) if raw["departure_at"] else None,
               "arrival_at": parse_time(raw["arrival_at"]) if raw["arrival_at"] else None},
        )


@dataclass(frozen=True)
class Quote:
    key: ItineraryKey
    observed_at: datetime
    total_krw: int
    outbound: Leg
    inbound: Leg
    carrier: str
    baggage: Baggage
    fare_conditions: str
    adults: int
    cabin: str
    currency: str
    general_public: bool
    round_trip_total: bool
    bookable: bool
    kind: PriceKind
    provenance: str
    run_id: str
    link: str | None = None
    link_kind: Literal["search", "offer"] = "search"
    offer_expires_at: datetime | None = None
    search_link: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            **self.__dict__, "key": self.key.id, "observed_at": timestamp(self.observed_at),
            "outbound": self.outbound.to_dict(), "inbound": self.inbound.to_dict(),
            "offer_expires_at": timestamp(self.offer_expires_at) if self.offer_expires_at else None,
        }

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> Quote:
        return cls(**{
            **raw, "key": ItineraryKey.from_id(raw["key"]),
            "observed_at": parse_time(raw["observed_at"]),
            "outbound": Leg.from_dict(raw["outbound"]), "inbound": Leg.from_dict(raw["inbound"]),
            "offer_expires_at": parse_time(raw["offer_expires_at"]) if raw["offer_expires_at"] else None,
        })

    def display_link(self, now: datetime) -> tuple[str | None, str | None]:
        if self.link_kind == "offer":
            if self.search_link:
                return self.search_link, "search"
            if self.link and self.offer_expires_at and now < self.offer_expires_at:
                return self.link, "offer"
            return None, None
        return (self.link, "search") if self.link else (None, None)


def calendar_match(quote: Quote, trip: Itinerary, settings: Settings) -> bool:
    outbound, inbound = quote.outbound, quote.inbound
    if (
        outbound.date != trip.departure or inbound.date != trip.returning
        or outbound.origin not in trip.origin_airports
        or outbound.destination not in trip.destination_airports
        or inbound.origin not in trip.destination_airports
        or inbound.destination not in trip.origin_airports
    ):
        return False
    for leg in (outbound, inbound):
        if leg.stops < 0 or (settings.profile.nonstop_only and leg.stops):
            return False
        if leg.departure_at:
            zone = ZoneInfo(settings.airport_timezones[leg.origin])
            if leg.departure_at.astimezone(zone).date() != leg.date:
                return False
        if leg.departure_at and leg.arrival_at and leg.arrival_at <= leg.departure_at:
            return False
    return not (
        outbound.arrival_at and inbound.departure_at and outbound.arrival_at >= inbound.departure_at
    )


def not_departed(quote: Quote, now: datetime, settings: Settings) -> bool:
    if quote.outbound.departure_at is not None:
        return quote.outbound.departure_at > now
    zone = ZoneInfo(settings.airport_timezones[quote.outbound.origin])
    return quote.outbound.date > now.astimezone(zone).date()


def checked_quote(
    quote: Quote, trip: Itinerary, source: str, kind: PriceKind, settings: Settings,
    links: LinkPolicy, observed_by: datetime, *, check_at: datetime | None = None,
) -> Quote | None:
    profile = settings.profile
    if (
        quote.kind != kind or quote.key != trip.key(source, profile)
        or type(quote.total_krw) is not int or not 1 <= quote.total_krw <= 999_999_999
        or quote.observed_at.tzinfo is None or quote.observed_at > observed_by
        or quote.adults != profile.adults or quote.cabin != profile.cabin
        or quote.currency != profile.currency
        or not (quote.general_public and quote.round_trip_total and quote.bookable)
        or quote.baggage not in {"included", "excluded", "unknown"}
        or (profile.require_checked_baggage and quote.baggage != "included")
        or not calendar_match(quote, trip, settings)
        or not not_departed(quote, check_at or quote.observed_at, settings)
    ):
        return None
    if check_at and check_at - quote.observed_at > timedelta(minutes=settings.max_quote_age_minutes):
        return None
    return replace(
        quote, link=quote.link if links.accepts(quote.link, quote.key) else None,
        search_link=quote.search_link if links.accepts(quote.search_link, quote.key) else None,
    )


@dataclass(frozen=True)
class DailyHistory:
    key: str
    day: date
    minimum: int
    count: int
    provenance: tuple[str, ...]


@dataclass
class Run:
    id: str
    started_at: str
    expected: int
    ended_at: str | None = None
    attempted: int = 0
    successful: int = 0
    failures: int = 0
    remaining: int = 0
    provider_requests: int = 0
    confirmation_requests: int = 0
    source_status: str = "ok"
    cadence_minutes: int | None = None
    retry_at: str | None = None


@dataclass
class Alert:
    id: str
    key: str
    queued_at: str
    price: int
    baseline_sum: int
    state: AlertState = "pending"
    attempts: int = 0
    attempt_at: str | None = None
    retry_at: str | None = None
    response_code: int | None = None
    reason: str | None = None
    trigger: str = "initial"
