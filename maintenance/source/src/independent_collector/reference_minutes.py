"""TMFR1 local historical reference only. Never used by the capture or dispatch path."""
from functools import lru_cache
from pathlib import Path
from .common import digest,load
from .historical_calendar import for_request
from .history_schema import wall_ns

ROOT=Path(__file__).resolve().parents[2]/'policies'
PIN='cb3b5e09d6016e5c55d7350f52341958e595a593ff2257c78f701a0442dd37e2'

@lru_cache(maxsize=1)
def inventory():
    data=load(ROOT/'REFERENCE_MINUTES.json')
    if digest(data)!=PIN:raise ValueError('minute_inventory_changed')
    return data

def projection(cfg,calendar,day,status,manifest_sha):
    index=inventory()
    bar=index['nights'].get(day)
    if bar and status=='PARTIAL' and bar['manifest_sha256']==manifest_sha:
        session=next((s for s in for_request(cfg,day,calendar).sessions
                      if s['trading_date']==day and s['kind']=='night'),None)
        if not session or (wall_ns(session['begin']),wall_ns(session['finish']))!=(bar['start_ns'],bar['end_ns']):
            return None
        return dict(day=day,session='night',contract='TMFR1',version=index['version'],
                    minute='LOCAL_R1_1M_ONLY',native_tick='NOT_OBSERVED',quote='NOT_OBSERVED',
                    original_month='UNVERIFIED',request_id=bar['request_id'],sha256=bar['sha256'],
                    minutes=bar['minutes'],volume=bar['volume'],positive=bar['positive'],zero=bar['zero'],
                    day_quote=bar['day_quote'],origin=bar['origin'],comparison=bar['comparison'])
    issue=index['regressions'].get(day)
    if issue and status=='legacy_v1' and issue['binding']==manifest_sha:
        return dict(day=day,minute='NO_TICK_AGGREGATION',native_tick='ORDER_CONFLICT',
                    quote='MISSING_FIELDS',**issue)

def read_night(scope):
    day=scope['day']
    data=load(ROOT/'reference_minutes'/(day+'.json'))
    if digest(data)!=scope['sha256']:raise ValueError('minute_file_changed')
    return dict(scope=scope,sources={name:inventory()['sources'][name] for name in sorted({r['source'] for r in data['rows']})},
                **data)


# Additional, non-additive retrospective views. No change to the original 16 nights.
REPAIR_PIN='bb62a589544c14aff618bed166d6b6acf9d5073878ddae1e8f1b7e36b0b0f973'

@lru_cache(maxsize=1)
def repair_index():
    data=load(ROOT/'repair50/index.json')
    if digest(data)!=REPAIR_PIN:raise RuntimeError('repair50_index_changed')
    return data



# Scope proofs and incremental needs are data for retrospective consumers only.
SCOPE_PIN='63d38ef554795ebc35def7c81340f3bcbc93c3274fe00f1531af4c8a93a49a24'

@lru_cache(maxsize=1)
def scope_index():
    data=load(ROOT/'repair153/index.json')
    if digest(data)!=SCOPE_PIN:raise RuntimeError('repair153_index_changed')
    return data


ORDER_PIN='7a56ef000339daf22545c8df8c4bde4f96f68648dc3e736f810ee594ec61b6cb'

@lru_cache(maxsize=1)
def order_index():
    index=load(ROOT/'order6/index.json')
    if digest(index)!=ORDER_PIN or index['scope_pin']!=SCOPE_PIN:
        raise ValueError('order6_index_changed')
    return index['days']


def repair_projection(cfg,calendar,day,status,manifest_sha,reviews=None):
    index=scope_index()
    item=index['days'].get(day)
    if not item or item['status']!=status or item['manifest_sha256']!=manifest_sha:return None
    original=for_request(cfg,day,calendar)
    official=item['official']
    slots={s['kind']:s for s in original.sessions if s['trading_date']==day}
    corrected=official!=day
    adjudication=(reviews or {}).get(item['request_id'])
    if corrected and (not adjudication or adjudication['decision']!='CALENDAR_CORRECTED'
                      or adjudication['manifest_sha256']!=manifest_sha
                      or adjudication['diagnostic']['mapped_day']!=official):return None
    if official in original.value.get('quarantined_dates',[]) and not (adjudication and adjudication['decision']=='CALENDAR_CORRECTED'):return None
    valid={}
    for kind,info in item['sessions'].items():
        slot=slots.get(kind)
        if not slot:continue
        end=slot['finish'].isoformat()
        if info['short_candidate'] or info['method']=='TMFL6_KBARS_SHORT':
            end=slot.get('end_by_contract_month',{}).get(day[:7].replace('-',''))
        if (slot['begin'].isoformat(),end)!=(info['start'],info['end']):continue
        if corrected and not any(p['session']==kind and p['mapped_day']==official and p['starts_at']==info['start'] and p['ends_at']==info['end'] for p in adjudication['current']['scopes']):continue
        if status=='FAILED' and day in order_index():
            proof=order_index()[day]
            verified=proof['sessions'][kind]
            if (proof['manifest_sha256']!=manifest_sha or proof['request_id']!=info['request_id']
                or proof['raw_sha256']!=item['raw_sha256'] or verified['scope_sha256']!=info['sha256']):
                raise ValueError('order6_binding_changed')
            info=dict(info,order_reference=dict(verified,reversals=proof['reversals'],version='ORDER6-v1',
                      raw_eight_received=True,official_tick_publication=False,
                      trade_only=True,non_additive=True))
        valid[kind]=info
    if not valid:return None
    return dict(item,day=official,query_day=day,version=index['version'],use=index['use'],sessions=valid,
                product='TMFR1',source_completeness='UNKNOWN',full_day='NOT_PROVEN',
                native_gap_repair=False,book=False,live=False,replay=False)


def by_official(parts):
    merged={}
    for part in parts:
        if not part:continue
        day=part['day']
        row=merged.setdefault(day,dict(part,sessions={},sources=[]))
        if row['sessions'].keys() & part['sessions'].keys():raise ValueError('duplicate_official_session')
        row['sessions'].update(part['sessions'])
        row['sources'].append({k:part[k] for k in ('query_day','request_id','manifest_sha256','status','issue','unassigned','unassigned_lots')})
        if len(row['sources'])>1:
            for k in ('query_day','request_id','manifest_sha256','raw_sha256','unassigned','unassigned_lots'):
                row.pop(k,None)
    return merged


def repair_counts(items):
    groups={}
    for item in items:
        if item:groups.setdefault(item['day'],{}).update(item['sessions'])
    parts=[s for r in groups.values() for s in r.values()]
    q={s['request_id']:s['query_day'] for s in parts}
    rows=[scope_index()['days'][d] for d in q.values()]
    return dict(dates=sorted(groups),sessions=len(parts),minutes=sum(s['minutes'] for s in parts),
        requests=len(rows),partial=sum(r['status']=='PARTIAL' for r in rows),
        reversals=sorted(r['official'] for r in rows if r['status']=='FAILED'),
        legacy_nights=sorted(d for d,r in groups.items() if r.get('night',{}).get('observation')=='legacy4'),
        minute_only=sorted(d for d,r in groups.items() if r.get('night',{}).get('observation_mode')=='NO_TICKS'),
        proof_dates=sorted(d for d,r in groups.items() if any(s['needs'] for s in r.values())),
        proof_ranges=sum(s['needs']for s in parts),two_sided_sessions=sum(s['valid_both']>0 for s in parts),
        conflict_minutes=sum(s['conflicts'] for s in parts),missing=sum(s['missing'] for s in parts),
        added_minutes=sum(s['minutes'] for s in parts if s['observation'] or s['observation_mode']=='NO_TICKS'),
        edge_rows=sum(s['edge_rows'] for s in parts),edge_lots=sum(s['edge_lots'] for s in parts))


def read_repair(cfg,item,session,observations=False,offset=0,limit=100,*,trade_reference=False):
    from .common import file_sha
    part=item['sessions'][session]
    folder=ROOT/part['storage']
    day=item['day']
    result=dict(version=item['version'],usage=item['use'],timezone='Asia/Taipei',
                label='START',non_additive=True,eligible_live=False,native_gap_repair=False,
                source_completeness='UNKNOWN',full_day='NOT_PROVEN',request_id=part['request_id'],
                qualification=part,official_day=day,query_day=part['query_day'])
    prefix=day+'_'+session
    needs=load(ROOT/'repair153'/(prefix+'.needs.json')) if part['needs'] else []
    if digest(needs)!=part['needs_digest']:raise RuntimeError('reference_needs_changed')
    result.update(evidence_ranges=needs,broker_jobs=False)
    if part['storage']=='reference_minutes':
        data=load(folder/(day+'.json'))
        if digest(data)!=part['sha256']:raise RuntimeError('minute_file_changed')
        scope=inventory()['nights'][day]
        return {**result,**data,'scope':dict(scope,session=session,digest=part['manifest_sha256'],day=day,
                minute='LOCAL_R1_1M_ONLY',native_tick='NOT_OBSERVED',quote='NOT_OBSERVED',original_month='UNVERIFIED'),
                'sources':{name:inventory()['sources'][name]for name in sorted({r['source'] for r in data['rows']})}}
    data=load(folder/(prefix+'.json'))
    if digest(data)!=part['sha256']:raise RuntimeError('repair_payload_changed')
    if not observations:return dict(result,**data)
    if not 0<=offset or not 1<=limit<=1000:raise ValueError('invalid_page')
    ref=data['observations']
    path=folder/Path(ref['file']).name
    if file_sha(path)!=ref['sha256']:raise RuntimeError('repair_observations_changed')
    import sys
    if 'pyarrow' not in sys.modules:
        from .history import _deps
        _deps(cfg['dependency_path'])
    import pyarrow.parquet as pq
    with pq.ParquetFile(path) as file:
        if trade_reference:
            import pyarrow as pa
            proof=part['order_reference']
            if proof['base_sha256']!=ref['sha256']:raise ValueError('order6_base_changed')
            table=file.read(columns=['source_row0','ts','close','volume'],use_threads=False)
            table=table.append_column('basis',pa.array(['OBSERVED_8']*len(table)))
            if proof['extra_reference_rows']:
                delta=ROOT/'order6'/(prefix+'.parquet')
                if file_sha(delta)!=proof['delta_sha256']:raise ValueError('order6_delta_changed')
                with pq.ParquetFile(delta) as extra:
                    additions=extra.read(use_threads=False).cast(table.schema)
                # Disjoint whole minutes. Ties always retain the original row order.
                table=pa.concat_tables([table,additions]).sort_by([('ts','ascending'),('source_row0','ascending')])
            if len(table)!=proof['observed_rows']+proof['extra_reference_rows']:raise ValueError('order6_size_changed')
            ref=dict(rows=len(table),version=proof['version'],mode='post_session_trade_reference',
                     base=ref,delta_sha256=proof.get('delta_sha256'),quotes=False,native_tick=False)
            page=table.slice(offset,limit).to_pylist()
        else:
            page=file.read(use_threads=False).slice(offset,limit).to_pylist()
    for row in page:row['ts']=str(row['ts'])
    return dict(result,scope=data['scope'],source=ref,legacy_sources=data['legacy_sources'],
                columns_ts='Asia/Taipei wall ns',offset=offset,rows=page,
                next_offset=offset+len(page) if offset+len(page)<int(ref['rows']) else None)
