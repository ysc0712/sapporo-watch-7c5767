from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, timedelta

from .config import FareProfile, Settings


@dataclass(frozen=True, order=True)
class ItineraryKey:
    source: str
    origin: str
    destination: str
    departure: date
    returning: date
    fare_profile_id: str

    @property
    def id(self) -> str:
        return "|".join((
            self.source, self.origin, self.destination, self.departure.isoformat(),
            self.returning.isoformat(), self.fare_profile_id,
        ))

    @classmethod
    def from_id(cls, value: str) -> ItineraryKey:
        source, origin, destination, departure, returning, profile = value.split("|")
        return cls(source, origin, destination, date.fromisoformat(departure),
                   date.fromisoformat(returning), profile)


@dataclass(frozen=True, order=True)
class Itinerary:
    departure: date
    returning: date
    origin_city: str
    origin_airports: tuple[str, ...]
    destination_airports: tuple[str, ...]

    def key(self, source: str, profile: FareProfile) -> ItineraryKey:
        return ItineraryKey(
            source, f"{self.origin_city}:{','.join(sorted(self.origin_airports))}",
            ",".join(sorted(self.destination_airports)), self.departure, self.returning,
            profile.id,
        )


def itineraries(settings: Settings, now: datetime | None = None) -> list[Itinerary]:
    first = settings.start_date
    if now is not None:
        if now.tzinfo is None:
            raise ValueError("기준 시각에는 시간대가 필요합니다.")
        today = now.astimezone(settings.zone).date()
        first = max(first, today + timedelta(days=not settings.include_same_day))
    stay = timedelta(days=settings.nights)
    last = settings.end_date - stay
    return [
        Itinerary(first + timedelta(days=offset), first + timedelta(days=offset) + stay,
                  settings.origin_city, settings.origin_airports, settings.destination_airports)
        for offset in range((last - first).days + 1)
    ]
