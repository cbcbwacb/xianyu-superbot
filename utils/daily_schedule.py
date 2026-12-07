"""Daily random schedules use persisted times in Asia/Shanghai."""

import random
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo


SCHEDULE_TIMEZONE = ZoneInfo('Asia/Shanghai')


def schedule_now():
    return datetime.now(SCHEDULE_TIMEZONE).replace(tzinfo=None)


def schedule_window(run_hour, random_delay_max):
    hour, delay = int(run_hour), int(random_delay_max or 0)
    if not 0 <= hour <= 23:
        raise ValueError('开始时间必须在 0-23 时之间')
    if delay < 0 or hour * 60 + delay > 1439:
        raise ValueError('随机时间范围必须在同一天内，最晚为 23:59')
    return hour * 60, hour * 60 + delay


def next_daily_run(run_hour, random_delay_max=10, include_today=True,
                   *, now=None, last_run_at=None):
    start, end = schedule_window(run_hour, random_delay_max)
    now = now or schedule_now()
    if now.tzinfo is not None:
        now = now.astimezone(SCHEDULE_TIMEZONE).replace(tzinfo=None)
    day = now.replace(hour=0, minute=0, second=0, microsecond=0)
    ran_today = str(last_run_at or '')[:10] == now.date().isoformat()
    # Select only a future minute. Saving late in the window still schedules today.
    first_future_minute = int((now - day).total_seconds() // 60) + 1
    earliest = max(start, first_future_minute)
    if not include_today or ran_today or earliest > end:
        day += timedelta(days=1)
        earliest = start
    return (day + timedelta(minutes=random.randint(earliest, end))).strftime('%Y-%m-%d %H:%M:%S')
