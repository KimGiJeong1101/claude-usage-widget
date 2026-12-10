"""사용량 기록 저장, 소진 예측, 하루별 사용량 계산을 확인한다.

예측과 그래프는 화면에 "몇 시쯤 한도 도달", "화요일에 몇 %p"처럼 사실처럼
보여지는 값이라, 기록이 부족하거나 리셋이 끼었을 때 엉뚱한 값을 내지 않는지가
중요하다. 실제 사용자 폴더 대신 pytest의 임시 폴더에 기록 파일을 만든다.
"""

from datetime import datetime, timedelta

import pytest

from usage_widget import main
from usage_widget.fetcher import LimitInfo, UsageData
from usage_widget.usage_history import UsageHistory

T0 = datetime(2026, 12, 10, 12, 0)
RESET = datetime(2026, 12, 10, 16, 0)


def _usage(at, session, weekly=10, session_reset=RESET):
    return UsageData(
        session_percent=session,
        week_percent=weekly,
        limits=[
            LimitInfo("session", session, session_reset),
            LimitInfo("weekly_all", weekly, datetime(2026, 12, 14, 7, 0)),
        ],
        fetched_at=at,
    )


@pytest.fixture
def history(tmp_path):
    return UsageHistory(tmp_path / "history.sqlite3")


def test_forecast_from_steady_rate(history):
    # 30분 동안 20% -> 35%: 2분에 1%. 남은 65%는 130분 뒤인 14:40에 닿는다.
    for minute, pct in [(0, 20), (10, 25), (20, 30), (30, 35)]:
        history.record(_usage(T0 + timedelta(minutes=minute), pct))
    fc = history.forecast(now=T0 + timedelta(minutes=30))
    assert fc is not None
    assert fc.reach_at == datetime(2026, 12, 10, 14, 40)
    assert fc.blocked == timedelta(minutes=80)


def test_no_forecast_when_reset_comes_first(history):
    # 1시간에 10%씩이면 16:00 리셋 전에 100%에 닿지 않는다.
    history.record(_usage(T0, 20))
    history.record(_usage(T0 + timedelta(minutes=30), 25))
    assert history.forecast(now=T0 + timedelta(minutes=30)) is None


def test_no_forecast_with_too_little_history(history):
    history.record(_usage(T0, 20))
    history.record(_usage(T0 + timedelta(minutes=5), 40))
    assert history.forecast(now=T0 + timedelta(minutes=5)) is None, "5분짜리 기록으로 예측했다"


def test_no_forecast_when_usage_flat_or_full(history):
    history.record(_usage(T0, 30))
    history.record(_usage(T0 + timedelta(minutes=20), 30))
    assert history.forecast(now=T0 + timedelta(minutes=20)) is None, "사용량이 그대로인데 예측했다"
    history.record(_usage(T0 + timedelta(minutes=40), 100))
    assert history.forecast(now=T0 + timedelta(minutes=40)) is None, "이미 100%인데 예측했다"


def test_forecast_ignores_samples_before_reset(history):
    # 리셋 전 90%와 리셋 뒤 기록이 섞이면 속도가 음수가 된다. 리셋 뒤 기록만 써야 한다.
    old_reset = T0 + timedelta(minutes=5)
    history.record(_usage(T0, 90, session_reset=old_reset))
    for minute, pct in [(10, 0), (20, 10), (30, 20)]:
        history.record(_usage(T0 + timedelta(minutes=minute), pct, session_reset=T0 + timedelta(hours=5)))
    fc = history.forecast(now=T0 + timedelta(minutes=30))
    assert fc is not None
    # 20분에 20% -> 1분에 1%, 남은 80%는 80분 뒤
    assert fc.reach_at == T0 + timedelta(minutes=110)


def test_forecast_tolerates_jittery_reset_time(history):
    # API의 리셋 시각은 요청마다 조금씩 흔들린다. 같은 구간으로 봐야 한다.
    for minute, pct in [(0, 20), (30, 35)]:
        history.record(_usage(T0 + timedelta(minutes=minute), pct, session_reset=RESET + timedelta(seconds=minute)))
    assert history.forecast(now=T0 + timedelta(minutes=30)) is not None


def test_daily_usage_sums_increases_and_handles_reset(history):
    day1 = datetime(2026, 12, 8, 9, 0)
    history.record(_usage(day1, 0, weekly=10))
    history.record(_usage(day1 + timedelta(hours=3), 0, weekly=25))  # 12월 8일 +15
    history.record(_usage(day1 + timedelta(days=1), 0, weekly=30))   # 12월 9일 +5
    history.record(_usage(day1 + timedelta(days=2), 0, weekly=95))   # 12월 10일 +65
    history.record(_usage(day1 + timedelta(days=2, hours=2), 0, weekly=4))  # 리셋 뒤 4% 사용
    daily = dict(history.daily_usage(days=7, now=datetime(2026, 12, 10, 18, 0)))
    assert daily[datetime(2026, 12, 8).date()] == 15
    assert daily[datetime(2026, 12, 9).date()] == 5
    assert daily[datetime(2026, 12, 10).date()] == 69
    assert daily[datetime(2026, 12, 7).date()] is None, "기록 없는 날을 0으로 꾸몄다"
    assert len(daily) == 7


def test_old_records_are_pruned(history):
    history.record(_usage(T0 - timedelta(days=9), 50))
    history.record(_usage(T0, 20))
    daily = dict(history.daily_usage(days=7, now=T0))
    assert all(v is None for d, v in daily.items() if d != T0.date())
    # 지워졌는지 직접 확인
    assert history._samples("session", None, T0 - timedelta(days=30)) == [(T0, 20, RESET)]


def test_scoped_limits_are_kept_apart(history):
    usage = UsageData(0, 0, limits=[
        LimitInfo("weekly_scoped", 40, None, model="Fable"),
        LimitInfo("weekly_scoped", 70, None, model="Other"),
    ], fetched_at=T0)
    history.record(usage)
    assert [p for _, p, _ in history._samples("weekly_scoped", "Fable", T0 - timedelta(days=1))] == [40]


def test_record_failure_does_not_break_refresh(monkeypatch, tmp_path):
    # 기록 파일 자리에 폴더가 있으면 SQLite가 열지 못한다. 예외가 밖으로
    # 새지 않고 _history_error에 남아야 한다.
    bad = tmp_path / "is_a_dir"
    bad.mkdir()
    monkeypatch.setattr(main, "usage_history_path", lambda: bad)
    monkeypatch.setattr(main, "_history_error", None)
    main._record_history(_usage(T0, 10))
    assert main._history_error

    good = tmp_path / "ok.sqlite3"
    monkeypatch.setattr(main, "usage_history_path", lambda: good)
    main._record_history(_usage(T0, 10))
    assert main._history_error is None, "저장이 다시 되면 오류 표시가 지워져야 한다"
