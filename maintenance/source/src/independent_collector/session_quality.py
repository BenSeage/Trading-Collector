"""Post-session evidence. Acquisition, market observation and native completeness are independent."""
from functools import lru_cache
from pathlib import Path
import json
from .common import digest,load
from .night_plan import identity

PIN='b436feafea6a7639167a01cb0dc1e058ae6d3feef05dacb3e87e6d0aa044e13b'

@lru_cache(maxsize=1)
def audit():
    value=load(Path(__file__).resolve().parents[2]/'policies/night_audit.json')
    if digest(value)!=PIN:
        raise ValueError('night_audit_digest_changed')
    return value

def backlog(db):
    """Six indexed publication lookups on the metadata thread. No Raw or SDK access."""
    result=[]
    for day,pair in audit()['days'].items():
        x=pair['night']
        if 'repair' not in x:continue
        row=db.execute("""SELECT j.manifest,p.manifest FROM jobs j JOIN publication p
            ON p.day=j.day AND p.id=? AND p.state='COMMITTED'
            WHERE j.product='TMF' AND j.day=? AND j.acquired=1""",(x['request'],day)).fetchone()
        bound=bool(row and all(m and digest(json.loads(m))==x['manifest'] for m in row))
        result.append(dict(scope=x['repair'],bound=bound,request=x['request']))
    return result

def native_records(db):
    # Read original-month proofs in the same transaction as the jobs. Never
    # infer successful publication from the gap monitor's JSON alone.
    return list(db.execute("""SELECT g.gap_id,p.id,p.day,p.manifest FROM gap_repair_requests g
        CROSS JOIN publication p ON p.id=g.request_id CROSS JOIN requests r ON r.id=p.id
        WHERE p.state='COMMITTED' AND r.state='VALIDATED' AND r.product='TMF'
        AND r.day=p.day AND p.day BETWEEN '2026-01-02' AND '2026-12-22'
        AND json_extract(g.plan,'$.session')='night' AND g.plan=json_extract(p.manifest,'$.GapRepairPlan')
        LIMIT 236"""))

def project(jobs, calendar, gaps=None, publications=()):
    """Join the bounded evidence cohort on source hashes, never by date alone."""
    present={j['day']:j.get('manifest_sha256') or digest(json.loads(j['manifest']))
             for j in jobs if j.get('manifest') and j.get('product')=='TMF' and j.get('generation')!='legacy_v1'}
    seen={(s['trading_date'],s['kind']):s for s in calendar.sessions}
    active={r['scope']['day']:r for r in (gaps or {}).get('rows',[]) if r.get('audited_night')}
    facts=audit()
    counts=dict(official_days=len(facts['days']),sessions=0,r1_observed=0,r1_missing=0,other_sales=0,
                unbound=0,verified_native=0,empty_confirmed=0,empty_pending=0,repair_targets=0)
    native={}
    for gap,rid,day,manifest in publications:
        m=json.loads(manifest)
        p=m['GapRepairPlan'];proof=m['GapCoverageProof']
        if (gap==p['id']==identity(p)==proof.get('gap_id') and m['request_id']==rid and
                day==p['day']==m['OfficialTradingDate'] and p['month']==m['ActualDeliveryMonth']
                and p['contract']==m['ActualContract'] and m['ContractVerified'] is True
                and m['SourceCompleteness']=='VERIFIED_CLOSED_NIGHT' and proof['coverage_verified'] is True):
            native[day]=(rid,p,proof)
    dates={}
    for day,pair in facts['days'].items():
        view={}
        for kind,x in pair.items():
            counts['sessions']+=1
            scope=seen.get((day,kind))
            # The two pre-closure R1 source dates are mapped by r031's reviewed ledger.
            if present.get(x['source_date'])!=x['manifest'] or (x.get('repair') and
                    (not scope or any(scope[k]!=x['repair'][k] for k in ('start','end')))):
                view[kind]={'coverage':'BINDING_CHANGED','native':'UNKNOWN'}
                counts['unbound']+=1
                continue
            y=dict(coverage='OBSERVED' if x['rows'] else 'MISSING_R1',native='NOT_PROVEN',
                   request=x['request'],source_date=x['source_date'],month=x.get('month'),rows=x['rows'],
                   observed=x['minutes'],slots=x['slots'],confirmed=[],unproven=x.get('empty_observed',[]))
            counts['r1_observed' if x['rows'] else 'r1_missing']+=1
            counts['empty_pending']+=len(y['unproven'])
            if 'certificate' in x:
                cert=facts['certificates'][x['certificate']]
                y.update(confirmed=cert['empty'],reference=cert['proof'])
                counts['empty_confirmed']+=len(cert['empty'])
            if 'alternative' in x:
                y.update(coverage=x['alternative'],reference=x['exchange_sha256'])
                counts['other_sales']+=1
            if 'repair' in x:
                counts['repair_targets']+=1
                y.update(repair='PENDING_INDEX',contract=x['repair']['contract'],gap_id=identity(x['repair']))
                row=active.get(day)
                if row and row['scope']==x['repair']:
                    y['repair']=row['wait_reason']
                    if row.get('night_attempt'):y['attempt']=row['night_attempt']
            if kind=='night' and day in native:
                rid,p,proof=native[day]
                if (p['start'][:16].replace('T',' ')==x['start'] and p['end'][:16].replace('T',' ')==x['end']
                        and p['month']==x.get('month',p['month']) and scope
                        and (p['start'],p['end'])==(scope['start'],scope['end'])):
                    y.update(native='VERIFIED_CLOSED_NIGHT',verified_request=rid,month=p['month'],
                             native_minutes=proof['minutes'],native_empty=proof.get('empty_minutes',[]))
                    counts['verified_native']+=1
                    if 'repair' in x:
                        y.update(coverage='ACTUAL_MONTH_REPAIRED',repair='verified_closed_night_history',
                                 confirmed=y['native_empty'])
                        counts['empty_confirmed']+=len(y['confirmed'])
            view[kind]=y
        dates[day]=view
    # Outside the frozen R1 cohort as well. Do not add dates to its denominator.
    post={}
    for row in (gaps or {}).get('rows',[]):
        if not row.get('post_session'):continue
        scope=row['scope']
        official=seen.get((scope['day'],'night'))
        if (official and scope['start']==official['start'] and scope['end']==official.get(
                'end_by_contract_month',{}).get(scope['month'],official['end'])):
            post[row['night_attempt']['request_id']]=dict(row['post_session'],scope=scope)
    return dict(post_session_nights=post,counts=counts,dates=dates,scope='TMF_20260102_20261222',audit=facts['audit'])
