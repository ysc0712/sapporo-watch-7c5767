"""Personal tracker for displayed round-trip offers. No checkout or booking."""
import argparse
from datetime import date, datetime, timedelta, timezone
import os
from pathlib import Path
import time

from playwright.sync_api import Error, sync_playwright
from check_naver import AccessStop, search, search_url
from farewatch.baseline import baseline
from farewatch.notifications.kakao import KakaoClient, KakaoError, DAILY_SEND_CAP
from farewatch.state import StateStore, GitCheckpoint, encryption_key

KST = timezone(timedelta(hours=9))
HOSTS = ('flight.naver.com',)


def now():
    return datetime.now(KST)


def departures(today):
    first = max(today + timedelta(days=1), date(2026, 12, 1))
    last = date(2027, 1, 28)
    return [first + timedelta(days=i) for i in range((last - first).days + 1)]


def observe(state, day, price, stamp):
    key = day.isoformat()
    row = state.watch_rows.setdefault(key, {})
    state.add_daily(key, stamp.date(), price, 'naver_display')
    base = baseline(state.history[key], stamp.date())
    row.update(price=price, checked=stamp.isoformat())
    if base.sum_krw is None:
        return None
    if not base.qualifies(price, 15):
        row['recovered'] = True
        return None
    if row.get('delivery') == 'unknown':
        return None
    if row.get('sent'):
        cooldown = stamp - datetime.fromisoformat(row['sent']) >= timedelta(hours=24)
        if price * 100 > row['sent_price'] * 95 and not (cooldown and row.get('recovered')):
            return None
    return (f"삿포로 직항 왕복 {day:%m/%d}~{day+timedelta(days=3):%m/%d}\n"
            f"1인 표시가 {price:,}원 · 직전 7일 평균 {base.average:,.0f}원\n"
            f"{base.discount(price)}% 하락 · {stamp:%m/%d %H:%M} KST\n네이버 검색에서 최종 가격 확인")


def notify(state, day, message, client, checkpoint):
    today = now().date().isoformat()
    if state.kakao_daily.get(today, 0) >= DAILY_SEND_CAP:
        return
    token = client.access()
    row = state.watch_rows[day.isoformat()]
    state.kakao_daily[today] = state.kakao_daily.get(today, 0) + 1
    row['delivery'] = 'unknown'
    checkpoint(state)
    result = client.send(token, message, search_url(day), HOSTS)
    row['delivery'] = result.state
    if result.state == 'sent':
        row.update(sent=now().isoformat(), sent_price=row['price'], recovered=False)
    checkpoint(state)
    if result.state != 'sent':
        raise KakaoError('카카오 전송 상태 ' + result.state)


def sweep(state, save, checkpoint, lookup, client=None, *, wait=time.sleep):
    if state.halted.get('display'):
        raise SystemExit('접근 제한으로 일시 정지 중입니다.')
    days = departures(now().date())
    if not days:
        print('시즌 종료')
        return
    cursor = state.cursor.get('display', '')
    days.sort(key=lambda d: d.isoformat() < cursor)
    deadline = time.monotonic() + 2400
    hits = []
    errors = 0
    failed = False
    if client:
        try:
            client.maintain()
        except KakaoError:
            print('카카오 인증 갱신 실패. 가격 수집만 진행합니다.')
            failed = True
            client = None
    for index, day in enumerate(days):
        if time.monotonic() > deadline:
            break
        if index:
            wait(10)
        if day <= now().date():
            continue
        state.cursor['display'] = days[(index + 1) % len(days)].isoformat()
        try:
            price = lookup(day)
        except AccessStop:
            state.halted['display'] = 'access'
            checkpoint(state)
            raise SystemExit('접근 제한 감지. 자동 조회를 정지했습니다.')
        except (Error, ValueError):
            errors += 1
            print('검색 실패', index + 1, flush=True)
            if errors >= 3:
                failed = True
                break
            continue
        errors = 0
        if price:
            stamp = now()
            message = observe(state, day, price, stamp)
            hits.append((price, day))
            if client and message:
                try:
                    notify(state, day, message, client, checkpoint)
                except KakaoError:
                    print('카카오 인증 또는 전송 상태를 확인하세요.')
                    client = None
                    failed = True
        save(state)
        if (index + 1) % 10 == 0:
            checkpoint(state)
        print(f'{index+1}/{len(days)} · 유효 운임 {len(hits)}건', flush=True)
    checkpoint(state)
    if not os.getenv('GITHUB_ACTIONS'):
        for price, day in sorted(hits)[:3]:
            print(day, f'{price:,}원', search_url(day))
    if failed or not hits:
        raise SystemExit('일부 작업 실패 또는 유효 가격 0건. 실행 기록을 확인하세요.')


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--cloud', action='store_true')
    parser.add_argument('--resume', action='store_true')
    args = parser.parse_args()
    if not departures(now().date()):
        print('시즌 종료')
        return
    if args.cloud:
        key = encryption_key(os.environ['STATE_ENCRYPTION_KEY'])
        git = GitCheckpoint(Path.cwd(), os.environ['GITHUB_REF_NAME'])
        git.path = 'state/display.enc'
        store = StateStore(Path(git.path), 'live', key)
    else:
        store = StateStore(Path('.state/display.json'), 'display')
        git = None

    def checkpoint(state):
        store.save(state)
        if git:
            git()

    with store.locked() as state:
        if args.resume:
            state.halted.pop('display', None)
            checkpoint(state)
        client = None
        if args.cloud:
            client = KakaoClient.from_env(state, checkpoint, now)
            client.seed(os.environ['KAKAO_REFRESH_TOKEN'])
        with sync_playwright() as p:
            browser = p.chromium.launch(headless=True)
            page = browser.new_page(locale='ko-KR', timezone_id='Asia/Seoul')
            page.set_default_timeout(10000)
            sweep(state, store.save, checkpoint, lambda day: search(page, day, log=False), client)


if __name__ == '__main__':
    main()
