#!/usr/bin/env python3
"""네이버 예약 미용실 취소자리 감시 → 휴대폰 푸시 알림 (ntfy)

- 이번 주(오늘 ~ 일요일)의 모든 시간대를 확인합니다.
- 새로 빈자리가 생기면 ntfy 앱으로 알림을 보냅니다. (예약은 직접)
- 네이버 비공식 API를 쓰므로 네이버 측 변경 시 동작이 멈출 수 있습니다.

실행:
  python naver_salon_watch.py          # 5분마다 계속 확인 (PC에서 켜두기)
  python naver_salon_watch.py --once   # 1회만 확인
  python naver_salon_watch.py --for 28 # 28분 동안 3분마다 확인 (GitHub Actions용)
  python naver_salon_watch.py --test   # 알림 테스트
"""

import datetime as dt
import json
import os
import sys
import time
import urllib.request
from zoneinfo import ZoneInfo

# ── 설정 ────────────────────────────────────────────────────────────
BUSINESS_TYPE_ID = 13
BUSINESS_ID = "1262783"
BIZ_ITEM_ID = "6335525"

# ntfy 주제 이름: 남이 추측하기 어려운 이름으로 바꾸세요. 앱에서 같은 이름을 구독합니다.
NTFY_TOPIC = os.environ.get("NTFY_TOPIC") or "cssa-8472"

NOTIFY_GONE = True       # 빈자리가 예약돼서 없어질 때도 알림 (끄려면 False)
LOOP_EVERY_MIN = 3        # GitHub Actions에서 확인 간격(분)
INTERVAL_MIN = 5          # 반복 모드 확인 간격(분). 너무 짧게 하면 차단될 수 있어요.
STATE_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "state.json")
# ────────────────────────────────────────────────────────────────────

KST = ZoneInfo("Asia/Seoul")
GRAPHQL = "https://m.booking.naver.com/graphql?opName=hourlySchedule"
PAGE = f"https://m.booking.naver.com/booking/{BUSINESS_TYPE_ID}/bizes/{BUSINESS_ID}/items/{BIZ_ITEM_ID}"
HEADERS = {
    "Content-Type": "application/json",
    "Referer": PAGE,
    "User-Agent": ("Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X) AppleWebKit/605.1.15 "
                   "(KHTML, like Gecko) Version/17.0 Mobile/15E148 Safari/604.1"),
}
QUERY = """query hourlySchedule($scheduleParams: ScheduleParams) {
  schedule(input: $scheduleParams) {
    bizItemSchedule {
      hourly {
        unitStartTime unitStock unitBookingCount
        stock bookingCount occupiedBookingCount
        isSaleDay isBusinessDay isUnitSaleDay isUnitBusinessDay isHoliday
      }
    }
  }
}"""


def this_week(now):
    """오늘부터 다음 주 일요일까지의 날짜 목록 (이번 주만: 13 → 6)."""
    today = now.date()
    sunday = today + dt.timedelta(days=13 - today.weekday())
    return [today + dt.timedelta(days=i) for i in range((sunday - today).days + 1)]


def fetch_hourly(day):
    body = {
        "operationName": "hourlySchedule",
        "query": QUERY,
        "variables": {"scheduleParams": {
            "businessId": BUSINESS_ID, "businessTypeId": BUSINESS_TYPE_ID, "bizItemId": BIZ_ITEM_ID,
            "startDateTime": f"{day}T00:00:00", "endDateTime": f"{day}T23:59:59",
        }},
    }
    req = urllib.request.Request(GRAPHQL, data=json.dumps(body).encode(), headers=HEADERS)
    with urllib.request.urlopen(req, timeout=20) as r:
        data = json.load(r)
    if data.get("errors"):
        raise RuntimeError(str(data["errors"])[:300])
    return data["data"]["schedule"]["bizItemSchedule"]["hourly"] or []


def remaining(s):
    """네이버 예약 화면과 같은 기준으로 남은 자리 수를 계산."""
    if not (s.get("isSaleDay") and s.get("isBusinessDay")
            and s.get("isUnitBusinessDay") and s.get("isUnitSaleDay")):
        return 0
    if s.get("isHoliday"):
        return 0
    unit_left = (s.get("unitStock") or 0) - (s.get("unitBookingCount") or 0)
    if s.get("stock") is None:
        return unit_left
    day_left = s["stock"] - (s.get("bookingCount") or 0) - (s.get("occupiedBookingCount") or 0)
    return min(day_left, unit_left)


def open_slots(now):
    """이번 주 예약 가능한 시간 목록 ('YYYY-MM-DD HH:MM'). 조회 실패 날짜도 반환."""
    found, failed = set(), []
    for day in this_week(now):
        try:
            rows = fetch_hourly(day.isoformat())
        except Exception as e:
            print(f"[{day}] 조회 실패: {e}")
            failed.append(day.isoformat())
            continue
        for s in rows:
            ts = s.get("unitStartTime") or ""
            if not ts.startswith(day.isoformat()):
                continue
            start = dt.datetime.strptime(ts[:16], "%Y-%m-%d %H:%M").replace(tzinfo=KST)
            if start <= now:          # 이미 지난 시간은 제외
                continue
            if remaining(s) >= 1:
                found.add(ts[:16])
        time.sleep(1)                 # 네이버에 부담 주지 않도록 간격
    return found, failed


def push(title, msg, date=None, priority=4):
    url = PAGE + (f"?startDate={date}&theme=place" if date else "")
    body = {"topic": NTFY_TOPIC, "title": title, "message": msg,
            "click": url, "priority": priority, "tags": []}
    req = urllib.request.Request(
        "https://ntfy.sh", data=json.dumps(body, ensure_ascii=False).encode("utf-8"),
        headers={"Content-Type": "application/json"})
    urllib.request.urlopen(req, timeout=15)


def load_state():
    try:
        with open(STATE_FILE, encoding="utf-8") as f:
            return set(json.load(f))
    except (FileNotFoundError, ValueError):
        return set()


def save_state(slots):
    with open(STATE_FILE, "w", encoding="utf-8") as f:
        json.dump(sorted(slots), f, ensure_ascii=False, indent=1)


def weekday_ko(s):
    return "월화수목금토일"[dt.date.fromisoformat(s[:10]).weekday()]


def check_once():
    now = dt.datetime.now(KST)
    found, failed = open_slots(now)
    prev = load_state()
    # 조회 실패한 날짜는 이전 상태를 유지 (실패를 '자리 없음'으로 오해하지 않도록)
    kept = {s for s in prev if s[:10] in failed}
    current = found | kept
    new = sorted(found - prev)
    # 예약돼서 사라진 자리 (시간이 지나서 없어진 것·감시 범위 밖은 제외)
    now_s = f"{now:%Y-%m-%d %H:%M}"
    days = {d.isoformat() for d in this_week(now)}
    gone = sorted(s for s in prev - current if s > now_s and s[:10] in days)

    print(f"{now:%m-%d %H:%M} 빈자리 {len(found)}개 / 새로 생김 {len(new)}개 / "
          f"마감 {len(gone)}개 / 실패 {len(failed)}일")
    if new:
        lines = [f"{s[5:10]}({weekday_ko(s)}) {s[11:]}" for s in new]
        push(f"✂️ 미용실 빈자리 {len(new)}개!", "\n".join(lines), date=new[0][:10])
    if NOTIFY_GONE and gone:
        lines = [f"{s[5:10]}({weekday_ko(s)}) {s[11:]}" for s in gone]
        push(f"🔒 예약 마감 {len(gone)}개", "\n".join(lines), date=gone[0][:10], priority=3)
    save_state(current)


def main():
    if "--test" in sys.argv:
        push("테스트 알림", "알림이 잘 오면 설정 완료!")
        print("테스트 알림을 보냈어요.")
        return
    if "--once" in sys.argv:
        check_once()
        return
    if "--for" in sys.argv:
        # GitHub Actions용: 정해진 시간(분) 동안 머물며 LOOP_EVERY_MIN마다 확인
        minutes = int(sys.argv[sys.argv.index("--for") + 1])
        end = time.time() + minutes * 60
        while True:
            try:
                check_once()
            except Exception as e:
                print("오류:", e)
            if time.time() + LOOP_EVERY_MIN * 60 > end:
                break
            time.sleep(LOOP_EVERY_MIN * 60)
        return
    print(f"{INTERVAL_MIN}분마다 확인합니다. 멈추려면 Ctrl+C")
    while True:
        try:
            check_once()
        except Exception as e:
            print("오류:", e)
        time.sleep(INTERVAL_MIN * 60)


if __name__ == "__main__":
    main()
