"""Sealed TMF AllDay dates. Does not replace the live calendar or its notice holds."""
from functools import lru_cache
from pathlib import Path
from .common import Calendar, digest, load

PIN = 'ed7b9d07b9971a01115fd93a0548c2b9d3f84dfb8caab783472e78cf9b7634ec'
YEARS = {2024, 2025}

@lru_cache(maxsize=1)
def archive(pin):
    if pin is None:
        return None
    data = load(Path(__file__).resolve().parents[2]/'policies/TMF_HISTORY_2024_2025.json')
    if pin != PIN or digest(data) != PIN:
        raise ValueError('tmf_historical_calendar_binding')
    cal = Calendar(data)
    cal.sha256 = PIN
    return cal

def for_request(cfg, day, live, product='TMF'):
    from .older_days import day_calendar, is_older
    if is_older(cfg, product, day):
        return day_calendar(day)
    if product == 'MTX':
        from .closed_nights import NIGHTS, holiday_night
        found = None if day in NIGHTS else holiday_night(cfg, live, day)
        if found:
            value = {**found[0].value, 'ClosedNight': found[1]}
            cal = Calendar(value); cal.sha256 = digest(value)
            return cal
    if int(day[:4]) in YEARS:
        cal = archive(cfg.get('tmf_historical_calendar_sha256'))
        if cal is not None:
            if day not in cal.dates:
                raise ValueError('tmf_historical_date_unqualified')
            return cal
    return live
