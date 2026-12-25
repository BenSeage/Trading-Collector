"""Six reviewed nights that closed on a civil holiday. The supplier files an AllDay
response under the civil date a night ends on, which no official trading date covers.
The civil date is only a query key. Every row keeps its own official session label."""

# civil query date: official trading date, night start, night end
NIGHTS = {
    '2026-01-01': ('2026-01-02', '2025-12-31T15:00:00+08:00', '2026-01-01T05:00:00+08:00'),
    '2026-02-12': ('2026-02-23', '2026-02-11T15:00:00+08:00', '2026-02-12T05:00:00+08:00'),
    '2026-02-27': ('2026-03-02', '2026-02-26T15:00:00+08:00', '2026-02-27T05:00:00+08:00'),
    '2026-04-03': ('2026-04-07', '2026-04-02T15:00:00+08:00', '2026-04-03T05:00:00+08:00'),
    '2026-05-01': ('2026-05-04', '2026-04-30T15:00:00+08:00', '2026-05-01T05:00:00+08:00'),
    '2026-06-19': ('2026-06-22', '2026-06-18T15:00:00+08:00', '2026-06-19T05:00:00+08:00')}


def official_day(day):
    """The trading date an acquisition belongs to. Ordinary dates are unchanged."""
    return NIGHTS[day][0] if day in NIGHTS else day


def planned(civil):
    """The reviewed night behind a civil query date."""
    day, start, end = NIGHTS[civil]
    return dict(query_date=civil, day=day, session='night', start=start, end=end)


def scope(calendar, civil):
    """The same night, only when the given calendar agrees exactly."""
    night = calendar.value.get('ClosedNight') or planned(civil)
    found = [s for s in calendar.sessions if (s['trading_date'], s['kind']) == (night['day'], 'night')]
    if (len(found) != 1 or any(found[0][k] != night[k] for k in ('start', 'end'))
            or civil in calendar.dates or night['day'] in calendar.value.get('quarantined_dates', [])):
        raise ValueError('closed_night_calendar_mismatch')
    return night
