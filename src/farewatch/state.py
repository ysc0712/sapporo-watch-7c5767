from __future__ import annotations

from base64 import b64decode, b64encode
from binascii import Error as Base64Error
from contextlib import contextmanager
from dataclasses import asdict, dataclass, field
from datetime import date, datetime, timedelta
import json
import os
from pathlib import Path
import subprocess
import tempfile
from typing import Callable, Iterator
import zlib
from zoneinfo import ZoneInfo

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from .models import Alert, DailyHistory, Quote, Run, parse_time

STATE_VERSION = 1
MAGIC = b"SAPPORO-FW1\n"


class StateError(RuntimeError):
    """사용자에게 표시해도 되는 상태 저장 오류."""


def encryption_key(raw: str | None) -> bytes:
    try:
        decoded = b64decode(raw or "", validate=True)
    except (TypeError, Base64Error):
        decoded = b""
    if len(decoded) != 32:
        raise StateError("STATE_ENCRYPTION_KEY에는 Base64로 인코딩한 32바이트 키가 필요합니다.")
    return decoded


def atomic_write(path: Path, data: bytes, *, private: bool = True) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    pending: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(dir=path.parent, prefix=".writing-", delete=False) as file:
            pending = Path(file.name)
            file.write(data)
            file.flush()
            os.fsync(file.fileno())
        if not private:
            pending.chmod(0o644)
        pending.replace(path)
        if os.name == "posix":
            fd = os.open(path.parent, os.O_DIRECTORY)
            try:
                os.fsync(fd)
            finally:
                os.close(fd)
    finally:
        if pending is not None:
            pending.unlink(missing_ok=True)


@dataclass
class State:
    mode: str
    latest: dict[str, Quote] = field(default_factory=dict)
    history: dict[str, dict[str, DailyHistory]] = field(default_factory=dict)
    runs: dict[str, Run] = field(default_factory=dict)
    retries: dict[str, str] = field(default_factory=dict)
    halted: dict[str, str] = field(default_factory=dict)
    cursor: dict[str, str] = field(default_factory=dict)
    quota: dict[str, int] = field(default_factory=dict)
    provider_daily: dict[str, int] = field(default_factory=dict)
    provider_spacing: dict[str, str] = field(default_factory=dict)
    ui_checks: dict[str, dict[str, bool]] = field(default_factory=dict)
    ui_verified: dict[str, str] = field(default_factory=dict)
    last_success: dict[str, str] = field(default_factory=dict)
    alerts: dict[str, Alert] = field(default_factory=dict)
    qualifying: dict[str, bool] = field(default_factory=dict)
    csv_seen: dict[str, str] = field(default_factory=dict)
    kakao: dict[str, str] = field(default_factory=dict)
    watch_rows: dict[str, dict] = field(default_factory=dict)
    kakao_daily: dict[str, int] = field(default_factory=dict)

    def to_bytes(self) -> bytes:
        raw = {
            **self.__dict__,
            "schema_version": STATE_VERSION,
            "latest": {key: quote.to_dict() for key, quote in self.latest.items()},
            "history": {
                key: {day: {**asdict(row), "day": day} for day, row in dates.items()}
                for key, dates in self.history.items()
            },
            "alerts": {key: asdict(alert) for key, alert in self.alerts.items()},
            "runs": {key: asdict(run) for key, run in self.runs.items()},
        }
        return json.dumps(raw, ensure_ascii=False, allow_nan=False, sort_keys=True,
                          separators=(",", ":")).encode("utf-8")

    @classmethod
    def from_bytes(cls, data: bytes, mode: str) -> State:
        raw = json.loads(data)
        if raw.pop("schema_version") != STATE_VERSION or raw["mode"] != mode:
            raise StateError("상태 파일의 버전 또는 실행 구분이 일치하지 않습니다.")
        return cls(**{
            **raw,
            "latest": {key: Quote.from_dict(row) for key, row in raw["latest"].items()},
            "history": {
                key: {
                    day: DailyHistory(**{**row, "day": date.fromisoformat(day),
                                         "provenance": tuple(row["provenance"])})
                    for day, row in days.items()
                }
                for key, days in raw["history"].items()
            },
            "alerts": {key: Alert(**row) for key, row in raw["alerts"].items()},
            "runs": {key: Run(**row) for key, row in raw["runs"].items()},
        })

    def add_daily(self, key: str, day: date, price: int, provenance: str, count: int = 1) -> None:
        days = self.history.setdefault(key, {})
        old = days.get(day.isoformat())
        if old:
            # 제공자가 반환하는 일별 집계는 반복 조회해도 한 번만 센다.
            if provenance == "approved_history" and provenance in old.provenance:
                count = 0
            price = min(price, old.minimum)
            count += old.count
        sources = set(old.provenance if old else ()) | {provenance}
        days[day.isoformat()] = DailyHistory(key, day, price, count, tuple(sorted(sources)))

    def record(self, quote: Quote, zone: ZoneInfo, *, csv_id: str | None = None) -> None:
        if quote.kind != ("demo" if self.mode == "demo" else "live"):
            return
        key = quote.key.id
        day = quote.observed_at.astimezone(zone).date()
        old = self.latest.get(key)
        if csv_id:
            if csv_id in self.csv_seen:
                return
            self.csv_seen[csv_id] = day.isoformat()
        if not old or quote.observed_at > old.observed_at or (
            quote.observed_at == old.observed_at and quote.total_krw < old.total_krw
        ):
            self.latest[key] = quote
        self.add_daily(key, day, quote.total_krw, quote.provenance,
                       int(bool(csv_id) or not old or old.observed_at < quote.observed_at
                           or day.isoformat() not in self.history.get(key, {})))

    def prune(self, today: date) -> None:
        history_cutoff = (today - timedelta(days=14)).isoformat()
        retention = today - timedelta(days=14)
        for key, days in list(self.history.items()):
            kept = {day: row for day, row in days.items() if day >= history_cutoff}
            if kept:
                self.history[key] = kept
            else:
                del self.history[key]
        self.latest = {key: row for key, row in self.latest.items() if row.key.departure >= retention}
        self.qualifying = {key: flag for key, flag in self.qualifying.items() if key in self.latest}
        self.csv_seen = {key: day for key, day in self.csv_seen.items() if day >= history_cutoff}
        self.alerts = {
            key: alert for key, alert in self.alerts.items()
            if parse_time(alert.attempt_at or alert.queued_at).date() >= today - timedelta(days=32)
        }
        self.kakao_daily = {day: calls for day, calls in self.kakao_daily.items() if day >= history_cutoff}
        self.provider_daily = {
            key: count for key, count in self.provider_daily.items() if key.split("|")[1] >= history_cutoff
        }
        for scope, checks in list(self.ui_checks.items()):
            kept = {key: linked for key, linked in checks.items() if key.split("|")[3] >= history_cutoff}
            if kept:
                self.ui_checks[scope] = kept
            else:
                del self.ui_checks[scope]
        self.ui_verified = {key: time for key, time in self.ui_verified.items() if key in self.ui_checks}
        month_cutoff = (today.replace(day=1) - timedelta(days=60)).strftime("%Y-%m")
        self.quota = {
            key: count for key, count in self.quota.items() if key.split("|")[1] >= month_cutoff
        }


class StateStore:
    def __init__(
        self, path: Path, mode: str, key: bytes | None = None,
        checkpoint: Callable[[], None] | None = None,
    ):
        if mode in {"live", "kakao"} and key is None:
            raise StateError("운영 및 카카오 상태에는 암호화 키가 필요합니다.")
        self.path = path
        self.mode = mode
        self.key = key
        self.checkpoint = checkpoint

    def load(self) -> State:
        if not self.path.exists():
            return State(self.mode)
        try:
            data = self.path.read_bytes()
            if self.key is not None:
                if not data.startswith(MAGIC):
                    raise StateError("암호화 상태 파일 형식을 확인하세요.")
                encrypted = b64decode(data[len(MAGIC):], validate=True)
                compressed = AESGCM(self.key).decrypt(encrypted[:12], encrypted[12:], MAGIC + self.mode.encode())
                data = zlib.decompress(compressed)
            return State.from_bytes(data, self.mode)
        except (OSError, AttributeError, KeyError, TypeError, ValueError, InvalidTag, zlib.error):
            raise StateError("상태 파일을 읽거나 복호화할 수 없습니다.") from None

    def save(self, state: State) -> None:
        if state.mode != self.mode:
            raise StateError("상태 실행 구분이 일치하지 않습니다.")
        data = state.to_bytes()
        if self.key is not None:
            nonce = os.urandom(12)
            data = MAGIC + b64encode(nonce + AESGCM(self.key).encrypt(
                nonce, zlib.compress(data), MAGIC + self.mode.encode(),
            ))
        try:
            atomic_write(self.path, data)
        except OSError:
            raise StateError("상태 파일을 저장할 수 없습니다.") from None
        if self.checkpoint:
            self.checkpoint()

    @contextmanager
    def locked(self) -> Iterator[State]:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        target = self.path.with_name(f"{self.path.name}.lock")
        with target.open("a+b") as lock:
            lock.seek(0, os.SEEK_END)
            if not lock.tell():
                lock.write(b"\0")
                lock.flush()
            lock.seek(0)
            try:
                if os.name == "nt":
                    import msvcrt
                    msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
                else:
                    import fcntl
                    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except OSError:
                raise StateError("같은 상태 파일을 사용하는 작업이 실행 중입니다.") from None
            yield self.load()


class GitCheckpoint:
    """단일 상태 파일만 일반 fast-forward push로 체크포인트에 저장한다."""

    def __init__(self, root: Path, branch: str):
        self.root = root
        self.ref = f"refs/heads/{branch}"
        self.path = "state/watch.enc"
        self.git("check-ref-format", self.ref)

    def git(self, *args: str) -> None:
        try:
            result = subprocess.run(
                ["git", *args], cwd=self.root, capture_output=True, timeout=45,
                env={**os.environ, "GIT_TERMINAL_PROMPT": "0"}, check=False,
            )
        except (OSError, subprocess.TimeoutExpired):
            raise StateError("Git 체크포인트 연결을 확인할 수 없습니다.") from None
        if result.returncode:
            raise StateError("Git 체크포인트가 실패했습니다. 원격 상태와 권한을 확인하세요.")

    def __call__(self) -> None:
        self.git("add", "--", self.path)
        self.git("-c", "user.name=github-actions[bot]",
                 "-c", "user.email=41898282+github-actions[bot]@users.noreply.github.com",
                 "-c", "commit.gpgsign=false", "commit", "--only",
                 "-m", "운영 상태 체크포인트", "--", self.path)
        self.git("push", "origin", f"HEAD:{self.ref}")
