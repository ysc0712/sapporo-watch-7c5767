"""Check displayed direct round-trip fares. Run: python check_naver.py 2026-12-18"""
import argparse
from datetime import date, datetime, timedelta, timezone
import re
from playwright.sync_api import sync_playwright, Error


def displayed_price(card):
    if re.findall(r'\d\d:\d\d\s*(ICN|GMP|CTS)', card) not in (
        [origin, 'CTS', 'CTS', dest] for origin in ('ICN', 'GMP') for dest in ('ICN', 'GMP')
    ):
        return None
    if card.count('직항') != 2 or '경유' in card:
        return None
    match = re.search(r'성인/모든 결제수단\s*왕복\s*([\d,]+)\s*원', card)
    return int(match[1].replace(',', '')) if match else None


class AccessStop(ValueError):
    pass


def search_url(day):
    returning = day + timedelta(days=3)
    url = (f'https://flight.naver.com/flights/international/SEL-CTS-{day:%Y%m%d}'
           f'/CTS-SEL-{returning:%Y%m%d}?adult=1&fareType=Y')
    return url


def search(page, day, *, log=True):
    url = search_url(day)
    returning = day + timedelta(days=3)
    if log:
        print(url, flush=True)
    response = page.goto(url, wait_until='domcontentloaded', timeout=60000)
    if response and response.status in (401, 403, 429):
        raise AccessStop('접근 제한 또는 요청 한도에 도달했습니다.')
    if not response or not response.ok:
        raise ValueError('검색 페이지를 열 수 없습니다.')
    cards = page.locator('[class*="combination_inner__"]:visible')
    blocked = page.get_by_text(re.compile('자동입력 방지|비정상적인 접근|로봇이 아닙니다|접근이 제한'))
    cards.or_(blocked).first.wait_for(timeout=60000)
    if blocked.first.is_visible():
        raise AccessStop('접근 확인 화면이 표시됐습니다.')
    page.get_by_role('button', name='삿포로 CTS 치토세공항').wait_for()
    for expected in (day, returning):
        pattern = rf'^0?{expected.month}\.0?{expected.day}\.'
        page.get_by_role('button', name=re.compile(pattern)).wait_for()
    page.get_by_text('조건에 맞는 항공편 검색중', exact=True).first.wait_for(state='hidden', timeout=60000)
    if page.url.split('?')[0] != url.split('?')[0]:
        raise ValueError('조회 경로가 변경되었습니다.')
    page.get_by_role('button', name=re.compile(r'^성인\s*1명$')).wait_for()
    page.get_by_role('button', name='일반석', exact=True).wait_for()
    prices = [displayed_price(card) for card in cards.all_inner_texts()]
    eligible = [p for p in prices if p and p > 0]
    return min(eligible, default=None)


def main():
    parser = argparse.ArgumentParser(description='서울 → 삿포로 직항 왕복 조회')
    parser.add_argument('departure', nargs='?', type=date.fromisoformat)
    day = parser.parse_args().departure
    interactive = day is None
    while day is None:
        today = datetime.now(timezone(timedelta(hours=9))).date()
        default = max(date(2026, 12, 18), today + timedelta(days=1))
        raw = input(f'출발일 YYYY-MM-DD (Enter = {default})  ').strip()
        try:
            day = date.fromisoformat(raw) if raw else default
            if day < today:
                day = None
                print('오늘 이후 날짜를 입력하세요.')
        except ValueError:
            print('날짜를 확인하세요.')
    print(f'서울 ↔ 삿포로  {day} ~ {day + timedelta(days=3)}  성인 1명 일반석')
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=False)
        page = browser.new_page(locale='ko-KR')
        try:
            price = search(page, day)
            if price:
                print(f'화면에 표시된 직항 일반 왕복 운임 중 최저가 {price:,}원부터')
            else:
                print('표시된 결과에서 조건에 맞는 가격을 찾지 못했습니다.')
        except (Error, ValueError) as exc:
            print('자동 판독 실패. 브라우저에서 검색 조건과 결과를 확인하세요.', str(exc).splitlines()[0])
            if not interactive:
                raise SystemExit(1)
        if interactive:
            input('브라우저를 닫으려면 Enter를 누르세요. ')


if __name__ == '__main__':
    main()
