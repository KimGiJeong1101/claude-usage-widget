"""사용량 기록을 PC에 저장하고, 그 기록으로 소진 예측과 하루별 사용량을 계산한다.

갱신할 때마다(기본 60초) 한도별 퍼센트를 SQLite 파일 한 개에 쌓는다. 파일은
설정 파일과 같은 사용자 데이터 폴더에 둔다. SQLite는 파이썬 표준 라이브러리
(sqlite3)라 따로 설치할 것이 없다.

호출마다 연결을 새로 열고 닫는다. 갱신 스레드와 팝업(화면) 스레드가 동시에
부를 수 있는데, sqlite3 연결 객체는 만든 스레드에서만 쓸 수 있어서 공유하지
않는 편이 단순하다. 1분에 한 번 정도라 여는 비용은 문제가 되지 않는다.

시각은 이 프로젝트의 다른 곳(fetcher)과 같이 시간대 정보 없는 로컬 시각이다.
"""

import sqlite3
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import List, Optional, Tuple

from usage_widget.fetcher import UsageData

# 하루별 막대가 7일을 보여 주므로, 첫날의 시작 기준값을 구할 하루를 더해 8일을 둔다.
RETENTION = timedelta(days=8)
# 예측은 최근 이 시간 안의 기록으로 "지금 속도"를 잰다. 너무 길면 한참 전에
# 몰아 쓴 것이 섞이고, 너무 짧으면 퍼센트가 정수라 속도가 들쭉날쭉하다.
FORECAST_LOOKBACK = timedelta(minutes=60)
# 기록이 이보다 짧은 구간뿐이면 속도를 믿을 수 없어서 예측하지 않는다.
FORECAST_MIN_SPAN = timedelta(minutes=10)
# API가 주는 리셋 시각은 요청마다 조금씩 흔들린다(main.py의 _limit_alert_levels
# 설명 참고). 이 차이 안이면 같은 한도 구간으로 본다.
_SAME_WINDOW_TOLERANCE = timedelta(minutes=5)

_SCHEMA = """
CREATE TABLE IF NOT EXISTS samples (
    ts TEXT NOT NULL,
    kind TEXT NOT NULL,
    model TEXT,
    percent INTEGER NOT NULL,
    resets_at TEXT
);
CREATE INDEX IF NOT EXISTS samples_kind_ts ON samples (kind, ts);
"""


@dataclass
class Forecast:
    """지금 속도로 계속 쓰면 reach_at에 한도(100%)에 닿는다는 예측.
    blocked는 그 뒤 리셋까지 못 쓰는 시간이다(리셋 시각을 모르면 None)."""

    reach_at: datetime
    resets_at: Optional[datetime]
    blocked: Optional[timedelta]


def _parse(value: Optional[str]) -> Optional[datetime]:
    return datetime.fromisoformat(value) if value else None


class UsageHistory:
    def __init__(self, path: Path):
        self._path = Path(path)

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self._path)
        conn.executescript(_SCHEMA)
        return conn

    def record(self, usage: UsageData) -> None:
        """한도마다 한 줄씩 저장하고, 보관 기간이 지난 기록은 지운다."""
        ts = usage.fetched_at
        rows = [
            (ts.isoformat(), limit.kind, limit.model, limit.percent,
             limit.resets_at.isoformat() if limit.resets_at else None)
            for limit in usage.limits
        ]
        conn = self._connect()
        try:
            with conn:
                conn.executemany("INSERT INTO samples VALUES (?, ?, ?, ?, ?)", rows)
                conn.execute("DELETE FROM samples WHERE ts < ?", ((ts - RETENTION).isoformat(),))
        finally:
            conn.close()

    def _samples(self, kind: str, model: Optional[str], since: datetime) -> List[Tuple[datetime, int, Optional[datetime]]]:
        # 읽기만 하는 쪽(팝업)이 기록 파일을 새로 만들지 않게 한다. 아직 한 번도
        # 저장하지 않았으면 기록이 없는 것과 같다.
        if not self._path.exists():
            return []
        conn = self._connect()
        try:
            cur = conn.execute(
                "SELECT ts, percent, resets_at FROM samples WHERE kind = ? AND model IS ? AND ts >= ? ORDER BY ts",
                (kind, model, since.isoformat()),
            )
            return [(datetime.fromisoformat(ts), percent, _parse(resets)) for ts, percent, resets in cur]
        finally:
            conn.close()

    def forecast(self, kind: str = "session", model: Optional[str] = None,
                 now: Optional[datetime] = None) -> Optional[Forecast]:
        """최근 기록의 속도로 한도 도달 시각을 예측한다. 예측할 수 없으면 None:
        기록이 부족할 때, 사용량이 늘지 않았을 때, 이미 100%일 때,
        리셋 전에는 한도에 닿지 않을 때."""
        now = now or datetime.now()
        samples = self._samples(kind, model, now - FORECAST_LOOKBACK)
        if not samples:
            return None
        last_ts, last_pct, last_resets = samples[-1]
        # 리셋을 사이에 둔 기록이 섞이면 속도가 음수나 엉뚱한 값이 되므로,
        # 마지막 기록과 같은 한도 구간의 기록만 쓴다.
        window = [s for s in samples if _same_window(s[2], last_resets)]
        first_ts, first_pct, _ = window[0]
        span = last_ts - first_ts
        if span < FORECAST_MIN_SPAN or last_pct >= 100:
            return None
        rate = (last_pct - first_pct) / span.total_seconds()  # 초당 퍼센트
        if rate <= 0:
            return None
        reach_at = last_ts + timedelta(seconds=(100 - last_pct) / rate)
        if last_resets is not None and reach_at >= last_resets:
            return None
        blocked = last_resets - reach_at if last_resets is not None else None
        return Forecast(reach_at=reach_at, resets_at=last_resets, blocked=blocked)

    def daily_usage(self, kind: str = "weekly_all", model: Optional[str] = None, days: int = 7,
                    now: Optional[datetime] = None) -> List[Tuple[date, Optional[int]]]:
        """최근 days일(오늘 포함) 동안 날마다 몇 %p를 썼는지. 그날 기록이 하나도
        없으면 0이 아니라 None이다(앱이 꺼져 있어서 모르는 날).

        이웃한 두 기록의 차이를 뒤쪽 기록의 날짜에 더한다. 그래서 앱이 밤새
        꺼져 있었다면 그동안 쓴 양은 다음 날 첫 기록에 몰린다. 차이가 음수면
        그 사이에 리셋된 것이라, 리셋 뒤 0%부터 다시 쓴 양(뒤쪽 퍼센트)을 더한다."""
        now = now or datetime.now()
        first_day = now.date() - timedelta(days=days - 1)
        # 첫날 첫 기록의 차이를 구하려고 하루 전 기록부터 읽는다.
        since = datetime.combine(first_day - timedelta(days=1), datetime.min.time())
        samples = self._samples(kind, model, since)
        totals = {first_day + timedelta(days=i): None for i in range(days)}
        previous = None
        for ts, percent, _ in samples:
            day = ts.date()
            if day in totals:
                if totals[day] is None:
                    totals[day] = 0
                if previous is not None:
                    delta = percent - previous
                    totals[day] += delta if delta >= 0 else percent
            previous = percent
        return list(totals.items())


def _same_window(a: Optional[datetime], b: Optional[datetime]) -> bool:
    if a is None or b is None:
        return a is b
    return abs(a - b) <= _SAME_WINDOW_TOLERANCE
