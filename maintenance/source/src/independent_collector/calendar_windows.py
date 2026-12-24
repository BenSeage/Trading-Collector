"""Pure calendar-derived rest windows inside explicitly attested coverage only."""
from datetime import datetime,timedelta
from .common import aware,digest

def coverage(calendar):
    proof=getattr(calendar,'historical_schedule',None)
    if not proof or proof.get('SchemaVersion')!='historical_schedule_coverage_v1':return []
    out=[]
    for r in proof.get('coverage',[]):
        if r.get('session_list_complete') is not True or not r.get('evidence'):continue
        a,b=aware(r['start']),aware(r['end'])
        selected=[{k:v for k,v in s.items() if k not in ('begin','finish')} for s in calendar.sessions if s['begin']<b and s['finish']>a]
        if a>=b or r.get('sessions_sha256')!=digest(selected):continue
        out.append((a,b))
    return out

def rest_windows(calendar,cfg):
    buffer=timedelta(seconds=cfg['historical_pause_before_open']);horizon=timedelta(seconds=cfg['historical_query_timeout_seconds'])
    result=[]
    for begin,end in coverage(calendar):
        cursor=begin
        for s in calendar.sessions:
            if s['finish']+buffer<begin or s['begin']-buffer-horizon>=end:continue
            # Preserve original inclusive close-buffer and strict query-horizon opening guard.
            stop=min(end,s['begin']-buffer-horizon)
            if cursor<stop:result.append((cursor,stop))
            cursor=max(cursor,s['finish']+buffer+timedelta(microseconds=1))
        if cursor<end:result.append((cursor,end-horizon))
    return [(a,b) for a,b in result if a<b]

def window_status(calendar,cfg,now):
    covered=any(a<=now<b for a,b in coverage(calendar))
    if getattr(calendar,'uncertain_after',None) and now>=calendar.uncertain_after:
        return {'market_status':'UNKNOWN','eligible':False,'reason':'official_calendar_review_or_source_stale','current_session':None,'window':None}
    session=calendar.public_session(now)
    market='OPEN' if session else 'CLOSED' if covered else 'UNKNOWN'
    eligible=next(((a,b) for a,b in rest_windows(calendar,cfg) if a<=now<b),None)
    reason='ok' if eligible else 'calendar_unknown' if not covered else 'market_open' if session else 'market_buffer_or_query_horizon'
    return {'market_status':market,'eligible':bool(eligible),'reason':reason,'current_session':session,
            'window':{'start':eligible[0].isoformat(),'end_exclusive':eligible[1].isoformat()} if eligible else None}

def rest_seconds(calendar,cfg,now):
    window=window_status(calendar,cfg,now)['window']
    return (datetime.fromisoformat(window['end_exclusive'])-now).total_seconds() if window else 0

def next_window(calendar,cfg,at):
    if getattr(calendar,'uncertain_after',None) and at>=calendar.uncertain_after:return None
    for a,b in rest_windows(calendar,cfg):
        if b>at:return {'start':max(a,at).isoformat(),'end_exclusive':b.isoformat()}
    return None

def next_reset(calendar,now):
    ranges=coverage(calendar)
    return next((d+'T08:00:00+08:00' for d in calendar.dates if any(s['kind']=='day' and s['trading_date']==d for s in calendar.sessions)
                 and aware(d+'T08:00:00+08:00')>now and any(a<=aware(d+'T08:00:00+08:00')<b for a,b in ranges)),None)
