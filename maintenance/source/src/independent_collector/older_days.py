"""MTX days before the reviewed calendars. No calendar is used: the broker's own trades decide
which weekday was open. Every weekday is asked once, newest first, until the supply ends."""
from datetime import date, datetime, timedelta
from .common import TPE, Calendar, digest

FIRST_FIXED_HOURS = '2017-05-16'  # day 08:45-13:45 and night 15:00-05:00 apply from this trading date
DOCUMENTED_FIRST = '2020-03-22'   # the broker's stated first day of futures ticks, only for the progress estimate
EMPTY = 'empty_response_not_holiday_or_no_trade_proof'
CLOSED = 'no_trades_market_closed'
NIGHT_ONLY_MISSING = '[0,["session_coverage_partial"]]'  # no row outside the hours and nothing else to review
SUPPLY_END = 15  # empty weekdays in a row. The longest market holiday since 2020 is eight.


def is_older(cfg, product, day):
    return bool(product == 'MTX' and cfg.get('historical_mtx_floor_date') and day < cfg['backfill_start_date'])


def weekdays(newest, oldest):
    d, last = date.fromisoformat(newest), date.fromisoformat(oldest)
    while d >= last:
        if d.weekday() < 5:yield d.isoformat()
        d -= timedelta(days=1)


def walk(cfg):
    before = date.fromisoformat(cfg['backfill_start_date']) - timedelta(days=1)
    return weekdays(before.isoformat(), cfg['historical_mtx_floor_date'])


def kind(row):
    """What one finished answer says about its weekday: open, night_only, closed, failed or unconfirmed."""
    if row.get('publication_state') == 'COMMITTED':return 'open' if row['day'] + '/day' in (row.get('session_rows') or '') else 'night_only'
    if row['state'] == 'FAILED':return 'closed' if row.get('reason') == CLOSED else 'failed'
    return 'unconfirmed'


def asked_days(requests):
    return {r['day']: r for r in requests if r.get('product') == 'MTX' and r['state'] != 'NOT_DISPATCHED'}


def progress(cfg, requests):
    """Counts of the older range and the next weekday to ask, None once the supply has ended."""
    if not cfg.get('historical_mtx_enabled') or not cfg.get('historical_mtx_floor_date'):return None
    asked = asked_days(requests); found = []; empty = 0; following = None
    for d in walk(cfg):
        if d not in asked:following = d; break
        k = kind(asked[d]); found.append((d, k)); empty = empty + 1 if k == 'closed' else 0
        if empty == SUPPLY_END:break
    kinds = dict(found); opened = [d for d, k in found if k == 'open']; partial = 0
    for (d, k), (_, previous) in zip(found, found[1:] + [(None, 'unconfirmed')]):
        # The first open day after a holiday has no night of its own. That is not a gap.
        r = asked[d]; normal = previous in ('closed', 'night_only') and d + '/night' not in (r.get('session_rows') or '') and r.get('review_detail') == NIGHT_ONLY_MISSING
        partial += k in ('open', 'night_only') and r.get('validation_status') == 'PARTIAL' and not normal
    begin = walk(cfg); expected = sum(d >= DOCUMENTED_FIRST for d in begin)
    return {'saved_days': len(opened), 'partial_days': partial, 'failed_days': sum(k in ('failed', 'unconfirmed') for k in kinds.values()),
            'closed_days': sum(k in ('closed', 'night_only') for k in kinds.values()) - (empty if following is None else 0),
            'checked_weekdays': len(found), 'expected_weekdays': expected, 'next_day': following, 'finished': following is None,
            'oldest_saved': opened[-1] if opened else None, 'documented_first': DOCUMENTED_FIRST}


def next_open(requests, day):
    """The next open date after `day`, only when every weekday between was answered as closed."""
    asked = asked_days(requests); d = date.fromisoformat(day)
    for _ in range(SUPPLY_END):
        d += timedelta(days=1)
        if d.weekday() > 4:continue
        r = asked.get(d.isoformat())
        k = kind(r) if r else 'unconfirmed'
        if k == 'open':return d.isoformat()
        if k not in ('closed', 'night_only'):return None
    return None


def session(day, name, opens):
    start = datetime.fromisoformat(opens + ('T08:45:00' if name == 'day' else 'T15:00:00')).replace(tzinfo=TPE)
    end = start + timedelta(hours=5 if name == 'day' else 14)
    return dict(trading_date=day, kind=name, start=start.isoformat(), end=end.isoformat(), session_id=day + '-' + name)


def day_calendar(day, ts=(), requests=()):
    """Fixed hours for one asked weekday. Its night began on the date the trades show, normally the weekday before. And, when the market was closed that day, the night that ended on it."""
    sessions = [session(day, 'day', day)]; closed = None
    night = next(weekdays((date.fromisoformat(day) - timedelta(days=1)).isoformat(), '1970-01-01'))
    if len(ts) and all(type(t) is int and t > 0 for t in (ts[0], ts[-1])):
        first, last = (datetime(1970, 1, 1) + timedelta(microseconds=t // 1000) for t in (ts[0], ts[-1]))
        begins = first.date() - timedelta(days=first.hour < 8)
        if (first.hour >= 15 or first.hour < 8) and begins.isoformat() < day:night = begins.isoformat()
        if last < datetime.fromisoformat(day + 'T08:00:00'):
            # No day session: the weekday was closed. The night belongs to the next open date.
            real = next_open(requests, day)
            if real:
                sessions = [session(real, 'night', night)]
                closed = dict(query_date=day, day=real, session='night', start=sessions[0]['start'], end=sessions[0]['end'])
            night = None  # otherwise its rows stay without a trading date
    if night:sessions.insert(0, session(day, 'night', night))
    value = dict(version='IMDC_FIXED_HOURS_v1', sessions=sessions, basis='broker_trades_only')
    if closed:value['ClosedNight'] = closed
    cal = Calendar(value); cal.sha256 = digest(value)
    return cal
