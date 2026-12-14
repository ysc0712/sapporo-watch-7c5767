from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date
from hashlib import sha256
import json
from pathlib import Path
import re
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import yaml


class ConfigError(ValueError):
    """사용자에게 표시해도 되는 설정 오류."""


@dataclass(frozen=True)
class FareProfile:
    adults: int = 1
    cabin: str = "economy"
    currency: str = "KRW"
    nonstop_only: bool = True
    eligibility: str = "general_public_no_special_card"
    require_checked_baggage: bool = False

    @property
    def id(self) -> str:
        fields = (
            self.adults, self.cabin, self.currency, self.nonstop_only,
            self.eligibility, self.require_checked_baggage,
        )
        return sha256(json.dumps(fields, separators=(",", ":")).encode()).hexdigest()


@dataclass(frozen=True)
class Settings:
    timezone: str = "Asia/Seoul"
    start_date: date = date(2026, 12, 1)
    end_date: date = date(2027, 1, 31)
    nights: int = 3
    origin_city: str = "SEL"
    origin_airports: tuple[str, ...] = ("ICN", "GMP")
    destination_airports: tuple[str, ...] = ("CTS",)
    airport_timezones: dict[str, str] = field(default_factory=lambda: {
        "ICN": "Asia/Seoul", "GMP": "Asia/Seoul", "CTS": "Asia/Tokyo",
    })
    profile: FareProfile = field(default_factory=FareProfile)
    include_same_day: bool = False
    threshold_pct: int = 15
    history_days: int = 7
    scan_interval_minutes: int = 60
    max_quote_age_minutes: int = 120
    max_alerts_per_run: int = 10
    alert_cooldown_hours: int = 24
    repeat_drop_pct: int = 5
    max_monthly_provider_requests: int = 0
    max_provider_requests_per_run: int = 60
    confirmation_quota_pct: int = 20
    provider: str = "fixture"
    csv_source: str = "manual"
    csv_link_hosts: tuple[str, ...] = ()
    csv_link_query_keys: tuple[str, ...] = ("departure", "return")
    naver_contract_ref: str = ""
    naver_contract_file: str = "naver-ui.contract.yaml"
    bootstrap_history: bool = False
    kakao_link_hosts: tuple[str, ...] = ()

    @property
    def zone(self) -> ZoneInfo:
        return ZoneInfo(self.timezone)


def load_settings(path: Path) -> Settings:
    try:
        raw = yaml.safe_load(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, yaml.YAMLError):
        raise ConfigError("설정 YAML을 읽을 수 없습니다.") from None
    if not isinstance(raw, dict):
        raise ConfigError("설정은 YAML 키와 값으로 구성해야 합니다.")

    defaults = Settings()
    profile_fields = {
        "adults": "adults", "cabin": "cabin", "currency": "currency",
        "nonstop_only": "nonstop_only", "fare_profile": "eligibility",
        "require_checked_baggage": "require_checked_baggage",
    }
    settings: dict[str, Any] = {}
    profile: dict[str, Any] = {}
    for key, value in raw.items():
        if key in profile_fields:
            attribute = profile_fields[key]
            if type(value) is not type(getattr(defaults.profile, attribute)):
                raise ConfigError("운임 설정의 값 형식을 확인하세요.")
            profile[attribute] = value
        elif key in Settings.__dataclass_fields__ and key != "profile":
            default = getattr(defaults, key)
            if type(default) is date and type(value) in (str, date):
                try:
                    value = value if type(value) is date else date.fromisoformat(value)
                except ValueError:
                    raise ConfigError("날짜는 YYYY-MM-DD 형식이어야 합니다.") from None
            if type(default) is tuple and isinstance(value, list):
                value = tuple(value)
            if type(value) is not type(default):
                raise ConfigError("설정의 값 형식을 확인하세요.")
            settings[key] = value
        else:
            raise ConfigError("알 수 없는 설정 키가 있습니다.")
    result = Settings(**settings, profile=FareProfile(**profile))
    validate(result)
    return result


def validate(settings: Settings) -> None:
    profile = settings.profile
    days = (settings.end_date - settings.start_date).days
    if not 1 <= settings.nights <= days <= 366:
        raise ConfigError("여행 시작일, 종료일 또는 숙박 수를 확인하세요.")
    limits = {
        "threshold_pct": (1, 99), "scan_interval_minutes": (1, 1440),
        "max_quote_age_minutes": (1, 1440), "max_alerts_per_run": (1, 10),
        "alert_cooldown_hours": (1, 720), "repeat_drop_pct": (1, 99),
        "max_monthly_provider_requests": (0, 1_000_000),
        "max_provider_requests_per_run": (1, 120), "confirmation_quota_pct": (1, 90),
    }
    if settings.history_days != 7 or any(
        not low <= getattr(settings, key) <= high for key, (low, high) in limits.items()
    ):
        raise ConfigError("가격 기준, 실행 주기 또는 요청 상한이 허용 범위를 벗어났습니다.")
    if settings.provider not in {"fixture", "csv", "naver"}:
        raise ConfigError("공급자 설정을 확인하세요.")
    if settings.timezone != "Asia/Seoul" or profile.currency != "KRW":
        raise ConfigError("관측 시간대는 Asia/Seoul, 통화는 KRW로 설정하세요.")
    if profile.eligibility != "general_public_no_special_card":
        raise ConfigError("지원하는 요금은 일반 공개 결제 조건입니다.")
    if not 1 <= profile.adults <= 9 or profile.cabin not in {
        "economy", "premium_economy", "business", "first",
    }:
        raise ConfigError("승객 수 또는 좌석 등급을 확인하세요.")
    airports = settings.origin_airports + settings.destination_airports
    if (
        not settings.origin_airports or not settings.destination_airports
        or not all(isinstance(code, str) and re.fullmatch(r"[A-Z]{3}", code)
                   for code in (*airports, settings.origin_city))
        or len(set(airports)) != len(airports)
    ):
        raise ConfigError("도시와 공항의 IATA 코드 또는 공항 중복을 확인하세요.")
    try:
        for airport in airports:
            ZoneInfo(settings.airport_timezones[airport])
    except (KeyError, TypeError, ZoneInfoNotFoundError):
        raise ConfigError("선택한 공항의 IANA 시간대를 설정하세요.") from None
    if not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,31}", settings.csv_source):
        raise ConfigError("CSV 출처 ID는 소문자 영문, 숫자, 하이픈을 사용하세요.")
    for host in (*settings.csv_link_hosts, *settings.kakao_link_hosts):
        if not isinstance(host, str) or not re.fullmatch(
            r"[a-z0-9-]+(?:\.[a-z0-9-]+)+", host
        ):
            raise ConfigError("링크 허용 목록에는 소문자 HTTPS 호스트 이름을 입력하세요.")
    if not {"departure", "return"}.issubset(settings.csv_link_query_keys) or not all(
        isinstance(key, str) and re.fullmatch(r"[A-Za-z0-9_-]+", key)
        for key in settings.csv_link_query_keys
    ):
        raise ConfigError("CSV URL 쿼리 키에는 departure와 return이 필요합니다.")
