from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
from hashlib import sha256
from http.client import HTTPException
from http.server import BaseHTTPRequestHandler, HTTPServer
import json
import os
import secrets
import time
from typing import Callable
from urllib.error import HTTPError, URLError
from urllib.parse import parse_qs, urlencode, urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener
import webbrowser

from datetime import timezone
from email.utils import parsedate_to_datetime
from types import SimpleNamespace as State
UTC=timezone.utc
def safe_https(url):
    return url == 'https://flight.naver.com/'

def parse_time(value: str) -> datetime:
    result = datetime.fromisoformat(value)
    if result.tzinfo is None or result.utcoffset() is None:
        raise ValueError("타임스탬프에는 시간대가 필요합니다.")
    return result.astimezone(UTC)


def timestamp(value: datetime) -> str:
    return value.astimezone(UTC).isoformat().replace("+00:00", "Z")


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


AUTH_URL = "https://kauth.kakao.com/oauth/authorize"
TOKEN_URL = "https://kauth.kakao.com/oauth/token"
MEMO_URL = "https://kapi.kakao.com/v2/api/talk/memo/default/send"
REDIRECT_URI = "http://localhost:8765/oauth/callback"
DAILY_SEND_CAP = 10


class KakaoError(RuntimeError):
    """토큰이나 응답 본문을 포함하지 않는 카카오 오류."""


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


@dataclass(frozen=True)
class Reply:
    status: int
    data: dict
    retry_after: str | None = None


def post(url: str, fields: dict[str, str], bearer: str | None = None) -> Reply | None:
    headers = {"Content-Type": "application/x-www-form-urlencoded;charset=utf-8"}
    if bearer:
        headers["Authorization"] = f"Bearer {bearer}"
    request = Request(url, data=urlencode(fields).encode(), headers=headers, method="POST")
    try:
        try:
            response = build_opener(NoRedirect()).open(request, timeout=10)
        except HTTPError as error:
            response = error
        with response:
            status, retry = response.code, response.headers.get("Retry-After")
            body = response.read(65537)
    except (URLError, OSError, HTTPException, ValueError):
        return None
    try:
        data = json.loads(body) if len(body) <= 65536 else {}
    except (UnicodeError, ValueError):
        data = {}
    return Reply(status, data if isinstance(data, dict) else {}, retry)


@dataclass(frozen=True)
class Delivery:
    state: str
    code: int | None
    reason: str | None = None
    retry_seconds: int | None = None


class KakaoClient:
    def __init__(
        self, state: State, save: Callable[[State], None], clock: Callable[[], datetime],
        client_id: str, client_secret: str = "", request: Callable = post,
    ):
        self.state = state
        self.save = save
        self.clock = clock
        self.client_id = client_id
        self.client_secret = client_secret
        self.request = request

    @classmethod
    def from_env(cls, state: State, save: Callable[[State], None], clock: Callable[[], datetime]):
        return cls(state, save, clock, os.getenv("KAKAO_REST_API_KEY", ""),
                   os.getenv("KAKAO_CLIENT_SECRET", ""))

    def seed(self, value: str) -> None:
        if not value:
            return
        digest = sha256(value.encode()).hexdigest()
        if self.state.kakao.get("seed_digest") != digest:
            self.state.kakao = {"refresh_token": value, "seed_digest": digest, "status": "unverified"}
            self.save(self.state)

    def token_error(self, reason: str) -> None:
        self.state.kakao["status"] = reason
        self.save(self.state)
        messages = {
            "reauth_required": "카카오 동의를 다시 완료하고 새 갱신 토큰을 등록하세요.",
            "credentials_rejected": "카카오 앱의 REST API 키와 클라이언트 시크릿을 확인하세요.",
            "rate_limited": "카카오 요청 한도에 도달했습니다. 재시도 가능 시각을 확인하세요.",
            "temporary": "카카오 인증 응답을 확인할 수 없습니다.",
        }
        raise KakaoError(messages[reason])

    def token_request(self, fields: dict[str, str]) -> str:
        if not self.client_id:
            raise KakaoError("KAKAO_REST_API_KEY를 설정하세요.")
        if self.client_secret:
            fields = {**fields, "client_secret": self.client_secret}
        reply = self.request(TOKEN_URL, {**fields, "client_id": self.client_id})
        if reply is None:
            self.token_error("temporary")
        if reply.status == 429:
            self.defer(reply)
            self.token_error("rate_limited")
        if reply.status in (401, 403) or reply.data.get("error") in {
            "invalid_client", "unauthorized_client",
        }:
            self.token_error("credentials_rejected")
        if reply.data.get("error") in {"invalid_grant", "invalid_scope"}:
            self.token_error("reauth_required")
        token = reply.data.get("access_token")
        expires = reply.data.get("expires_in")
        rotated = reply.data.get("refresh_token")
        scope = reply.data.get("scope")
        if isinstance(scope, str) and "talk_message" not in scope.split():
            self.token_error("reauth_required")
        if (
            reply.status != 200 or not token_value(token) or type(expires) is not int
            or not 1 <= expires <= 86400 or (rotated is not None and not token_value(rotated))
        ):
            self.token_error("temporary")
        if not rotated and fields["grant_type"] == "authorization_code":
            self.token_error("temporary")
        now = self.clock()
        saved = self.state.kakao
        if rotated:
            lifetime = reply.data.get("refresh_token_expires_in")
            saved.pop("refresh_expires_at", None)
            if type(lifetime) is int and 1 <= lifetime <= 365 * 86400:
                saved["refresh_expires_at"] = timestamp(now + timedelta(seconds=lifetime))
            saved["refresh_token"] = rotated
        saved["access_token"] = token
        saved["access_expires_at"] = timestamp(now + timedelta(seconds=expires))
        saved["status"] = "ready"
        saved.pop("retry_at", None)
        self.save(self.state)
        return token

    def exchange_code(self, code: str, redirect: str) -> str:
        self.token_request({"grant_type": "authorization_code", "code": code, "redirect_uri": redirect})
        return self.state.kakao["refresh_token"]

    def defer(self, reply: Reply) -> int:
        seconds = retry_after_seconds(reply.retry_after, self.clock(), 3600)
        self.state.kakao["retry_at"] = timestamp(self.clock() + timedelta(seconds=seconds))
        return seconds

    def access(self, *, renew_refresh: bool = False) -> str:
        now, saved = self.clock(), self.state.kakao
        if saved.get("status") in {"reauth_required", "credentials_rejected"}:
            self.token_error(saved["status"])
        until = saved.get("retry_at")
        if until and parse_time(until) > now:
            raise KakaoError("카카오 요청 재시도 대기 중입니다.")
        expiry = saved.get("access_expires_at")
        if not renew_refresh and expiry and parse_time(expiry) > now + timedelta(minutes=5):
            return saved["access_token"]
        refresh = saved.get("refresh_token")
        refresh_expiry = saved.get("refresh_expires_at")
        if not token_value(refresh) or (refresh_expiry and parse_time(refresh_expiry) <= now):
            self.token_error("reauth_required")
        return self.token_request({"grant_type": "refresh_token", "refresh_token": refresh})

    def maintain(self) -> None:
        saved = self.state.kakao
        refresh_expiry = saved.get("refresh_expires_at")
        last = saved.get("renewal_checked_at")
        now = self.clock()
        if (
            saved.get("status") == "unverified"
            or (refresh_expiry and parse_time(refresh_expiry) < now + timedelta(days=28)
                and (not last or parse_time(last) + timedelta(days=1) <= now))
            or (not refresh_expiry and saved.get("refresh_token")
                and (not last or parse_time(last) + timedelta(days=7) <= now))
        ):
            self.access(renew_refresh=True)
            self.state.kakao["renewal_checked_at"] = timestamp(now)
            self.save(self.state)

    def status(self) -> dict[str, str | None]:
        saved = self.state.kakao
        return {key: saved.get(key) for key in (
            "status", "access_expires_at", "refresh_expires_at", "retry_at",
        )}

    def send(self, token: str, text: str, link: str, hosts: tuple[str, ...]) -> Delivery:
        if not allowed_link(link, hosts):
            raise KakaoError("카카오에 등록한 HTTPS 링크 도메인을 확인하세요.")
        template = {
            "object_type": "text", "text": text[:200],
            "link": {"web_url": link, "mobile_web_url": link}, "button_title": "네이버 항공권",
        }
        reply = self.request(MEMO_URL, {"template_object": json.dumps(template, ensure_ascii=False)}, token)
        if reply is None:
            return Delivery("unknown", None, "응답 미확인")
        result = reply.data.get("result_code")
        if reply.status == 200 and type(result) is int and result == 0:
            return Delivery("sent", reply.status)
        if reply.status == 429:
            return Delivery("pending", reply.status, "카카오 전송 한도", self.defer(reply))
        if reply.status == 401 or reply.data.get("code") in (-401, -402):
            self.state.kakao["status"] = "reauth_required"
            return Delivery("pending", reply.status, "카카오 재승인 필요", 3600)
        if 400 <= reply.status < 500 or (reply.status == 200 and type(result) is int):
            return Delivery("failed", reply.status, "카카오가 전송을 거부했습니다.")
        return Delivery("unknown", reply.status, "응답 미확인")


def token_value(value: object) -> bool:
    return (
        isinstance(value, str) and 1 <= len(value) <= 4096
        and all(33 <= ord(char) <= 126 for char in value)
    )


def allowed_link(link: str | None, hosts: tuple[str, ...]) -> bool:
    return safe_https(link) and urlsplit(link).hostname in hosts


def oauth_callback(query: str, expected: str) -> tuple[str | None, bool]:
    try:
        params = parse_qs(query, strict_parsing=True, max_num_fields=8)
    except ValueError:
        return None, False
    state = params.get("state", [])
    if len(state) != 1 or not state[0].isascii() or not secrets.compare_digest(state[0], expected):
        return None, False
    code = params.get("code", [])
    return (code[0], True) if len(code) == 1 and token_value(code[0]) and "error" not in params else (None, True)


def authorize(
    client: KakaoClient, redirect: str = REDIRECT_URI, *, open_browser: Callable = webbrowser.open,
    timeout_seconds: int = 180,
) -> str:
    if not client.client_id:
        raise KakaoError("KAKAO_REST_API_KEY를 설정하세요.")
    try:
        parts = urlsplit(redirect)
        port = parts.port
    except ValueError:
        raise KakaoError("로컬 리다이렉트 URI를 확인하세요.") from None
    if (
        parts.scheme != "http" or parts.hostname not in {"127.0.0.1", "localhost"}
        or not port or parts.netloc != f"{parts.hostname}:{port}" or not parts.path.startswith("/")
        or parts.query or parts.fragment
    ):
        raise KakaoError("등록한 localhost HTTP 리다이렉트 URI를 입력하세요.")

    nonce = secrets.token_urlsafe(32)
    results: list[str | None] = []

    class Callback(BaseHTTPRequestHandler):
        def setup(self) -> None:
            self.request.settimeout(5)
            super().setup()

        def log_message(self, *_args) -> None:
            return

        def do_GET(self) -> None:
            url = urlsplit(self.path)
            valid_host = self.headers.get("Host") == parts.netloc and url.path == parts.path
            code, matched = oauth_callback(url.query, nonce) if valid_host else (None, False)
            if matched:
                results.append(code)
            body = ("카카오 인증 코드 확인을 마쳤습니다. 이 창을 닫으세요." if code else
                    "카카오 인증 응답을 확인할 수 없습니다.").encode()
            self.send_response(200 if code else 400)
            self.send_header("Content-Type", "text/plain; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("Referrer-Policy", "no-referrer")
            self.end_headers()
            self.wfile.write(body)

    auth = AUTH_URL + "?" + urlencode({
        "response_type": "code", "client_id": client.client_id, "scope": "talk_message",
        "redirect_uri": redirect, "state": nonce,
    })
    try:
        with HTTPServer(("127.0.0.1", port), Callback) as server:
            server.timeout = 1
            if not open_browser(auth):
                raise KakaoError("카카오 로그인은 웹 브라우저가 있는 로컬 컴퓨터에서 실행하세요.")
            deadline = time.monotonic() + timeout_seconds
            while not results and time.monotonic() < deadline:
                server.handle_request()
    except OSError:
        raise KakaoError("로컬 카카오 인증 포트에 연결할 수 없습니다.") from None
    if not results or not results[0]:
        raise KakaoError("카카오 로그인이 취소되었거나 제한 시간 내에 완료되지 않았습니다.")
    return client.exchange_code(results[0], redirect)
