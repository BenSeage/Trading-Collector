"""Bounded metadata projection of reviewed observations. Not a scheduler input."""
import json
from functools import lru_cache
from hashlib import sha256
from collections import namedtuple
from pathlib import Path
from .common import digest, file_sha
from .item_reviews import scope_inputs, validate_scope, DATA_HOLD
from .chart_use import CLAIM as CHART


# Canonical tuples sorted by Request ID and session, independent of SQLite row order.
QUALIFIED_DIGEST = '99949f630f2a2421257a6c1dac62cb4cce305d8105cf5bd71f17faaf3fb7adbf'


def bindings(db):
    """Bind the original finding, decision and exact source-row ranges, including tails."""
    groups = {}
    for row in db.execute('SELECT * FROM history_review_ranges ORDER BY request_id,first_row'):
        groups.setdefault(row[0], []).append(tuple(row))
    return {rid:digest([original, decision, diagnostic, groups.get(rid)]) for rid, original, decision, diagnostic
            in db.execute("""SELECT i.request_id,i.record,a.record,d.record FROM history_item_reviews i
                JOIN history_review_adjudications a USING(request_id)
                JOIN history_item_diagnostics d ON d.request_id=a.request_id AND d.manifest_sha256=a.manifest_sha256""")}


IndexInputs = namedtuple('IndexInputs', 'records bindings reviewed inputs coverage chart_request')


def index_inputs(db):
    """Use the caller's read transaction. Never read Parquet on the Dashboard thread."""
    tables = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    if 'history_review_adjudications' not in tables:
        return {}
    records = None
    if 'history_scope_qualifications' in tables:
        records = [tuple(row) for row in db.execute(
            'SELECT request_id,manifest_sha256,session,record FROM history_scope_qualifications ORDER BY request_id,session')]
    bound = bindings(db) if records is not None else {}
    reviewed = list(db.execute("""
        SELECT a.request_id,a.manifest_sha256,a.record,d.record diagnostic,p.day,i.record original,p.manifest
        FROM history_review_adjudications a
        JOIN history_item_diagnostics d USING(request_id,manifest_sha256)
        JOIN history_item_reviews i ON i.request_id=a.request_id
            AND json_extract(i.record,'$.manifest_sha256')=a.manifest_sha256
        CROSS JOIN publication p ON p.id=a.request_id AND p.state='COMMITTED'
        ORDER BY p.day
    """))
    inputs = {r['request_id']:scope_inputs(db,r['request_id']) for r in reviewed}
    coverage = list(db.execute('SELECT * FROM history_review_coverage ORDER BY mapped_day,first_ns'))
    req = db.execute('SELECT * FROM requests WHERE id=?',(CHART['request_id'],)).fetchone() if records else None
    return IndexInputs(records, bound, reviewed, inputs, coverage, req)


def read_index(db):
    return build_index(index_inputs(db))


def build_index(snapshot):
    if not snapshot:
        return {}
    records, bound, reviewed, inputs, coverage, req = snapshot
    proof = {}
    if records is not None:
        if digest(records) != QUALIFIED_DIGEST:
            raise ValueError('review_qualification_seal_mismatch')
        for rid, manifest, session, record in records:
            proof[rid,session] = json.loads(record)
    index = {}
    manifests = {}
    # Drive lookups from the reviewed set, not every historical publication.
    for row in reviewed:
        rid = row['request_id']
        original = json.loads(row['original'])
        decision = json.loads(row['record'])
        if (validate_scope(rid,*inputs[rid]) != {k:v for k,v in original.items() if k not in ('original_hold','recorded_at')}
                or decision['source_hash'] != original['source_sha256']):
            continue  # Keep this finding open; never inherit a different publication's qualifications.
        manifests[rid] = json.loads(row['manifest'])
        note = json.loads(row['diagnostic'])
        tail = decision['boundary']
        volume = tail['volume'] if tail else 0
        label = '已裁決：保留收盤尾列隔離，等待來源證據' if tail else '盤曆已校正'
        note.update(review_status=label, volume_difference=None, unassigned_volume=volume)
        issues = []
        current = dict(status='ISOLATED' if tail else 'CORRECTED', label=label, decided_at=decision['applied_at'],
                       checked_at=None, mapped_day=note['mapped_day'], issues=issues, scopes=[])
        if tail:
            note['unassigned_ticks'] = [
                dict(source_row=t['source_row'], local=t['local'], ts=str(t['ts']), close=t['close'],
                     volume=t['volume'], offset_ns=t['offset_ns']) for t in tail['rows']]
            issues.append(dict(id='HCB:'+rid, status='WAITING_SOURCE',
                reason=f"收盤後 {len(tail['rows'])} 列、{volume} 口未歸盤。超量與超時可重疊。",
                next='需對應原月的交易所成交序號、撮合時間及供應商時間戳映射，依 HCB-001-r001 另審。'))
        index[rid] = dict(manifest_sha256=row['manifest_sha256'], query_day=row['day'],
            decision=decision['decision'], applied_at=decision['applied_at'], diagnostic=note, coverage=[],
            unassigned_rows=note['unassigned_count'], unassigned_volume=volume,
            difference=decision['volume_difference'], current=current)
    for row in coverage:
        rid = row['request_id']
        if rid not in index:
            continue
        source = index[rid]
        if row['query_day'] != source['query_day'] or row['mapped_day'] != source['diagnostic']['mapped_day']:
            raise ValueError('review_coverage_binding_mismatch')
        source['coverage'].append(dict(row))
    for rid,item in list(index.items()):
        note = item['diagnostic']
        if sum(x['rows'] for x in item['coverage']) != sum(x['rows'] for x in note['session_ranges']):
            raise ValueError('review_session_range_incomplete')
        if proof:
            for c in item['coverage']:
                claim = proof.get((rid,c['session']))
                if (not claim or bound[rid]!=claim['binding']
                    or any(claim['scope'][key]!=c[key] for key in ('request_id','session','mapped_day','query_day',
                                                                  'first_row','last_row','rows','volume','first_ns','last_ns'))):
                    del index[rid]
                    break
                q = dict(claim['scope'])
                interval = next(x for x in note['session_ranges'] if x['session']==c['session'])
                q.update(start=interval['start'],end=interval['end'],first_ns=str(c['first_ns']),last_ns=str(c['last_ns']),
                         full_day=c['full_day'],source_completeness=c['source_completeness'],
                         readable='盤內原序列與已觀測分鐘，保留同時戳重數', raw_parquet_verified=True)
                missing = []
                if not q['month_verified']:
                    missing.append('缺此盤唯一對應原月的成交序列')
                m = manifests[rid]
                if not (m.get('ContractVerified') and m.get('ActualContract')
                        and m.get('ActualDeliveryMonth')==q['contract_month']):
                    missing.append('TMFR1 發布未綁定 ActualContract 及 ActualDeliveryMonth')
                if m.get('OfficialTradingDate') != c['mapped_day']:
                    missing.append('原查詢日期與官方交易日不同，校正僅用於衍生觀測')
                if not m.get('GapCoverageProof',{}).get('coverage_verified'):
                    missing.append('未具指定缺口兩側完整時間群組含 tick_type 及原生累計量差證明')
                q.update(native_tick=not missing, native_missing=missing,
                         native_use='Collector 指定缺口替補', temporal_integrity=m['TemporalIntegrity'],
                         schema_integrity=m['SchemaIntegrity'],round_trip=m['RoundTripVerification']['Verified'])
                item['current']['checked_at'] = claim['checked_at']
                # Only a retrospective projection. The reviewed row range itself still ends
                # before the isolated rows; the raw Tick reader and gap engine do not append them.
                if (rid == CHART['request_id'] and c['session'] == CHART['session']
                        and item['manifest_sha256'] == CHART['manifest_sha256']
                        and claim['binding'] == CHART['original_scope_binding']
                        and q['mapped_day'] == CHART['trading_day'] and q['contract_month'] == CHART['contract_month']
                        and q['month_verified'] and digest(m) == CHART['manifest_sha256']):
                    if req and digest(dict(req)) == CHART['request_digest']:
                        q['chart_use'] = CHART
                        item['current']['checked_at'] = CHART['checked_at']
                item['current']['scopes'].append(q)
    for rid,item in index.items():
        if item['difference'] is not None:
            note = item['diagnostic']
            other = note['paired_request_id']
            pair = [index[key] for key in (rid,other) if key in index]
            delta = {x['coverage'][0]['session']:x['difference'] for x in pair}
            note['volume_difference'] = delta
            note['volume_basis'] = '原月日報與 TMFR1 盤內量口徑待證，不能據此推定漏筆。'
            text = '、'.join(label+'少 '+str(delta[key])+' 口' for key,label in [('night','夜盤'),('day','日盤')] if key in delta)
            item['current']['issues'].append(dict(id='VOLUME:'+note['mapped_day']+':'+':'.join(sorted([rid,other])),
                status='WAITING_SOURCE', reason=text+'。'+note['volume_basis'],
                next='需 202607 分盤單式成交明細及價差拆腿計量口徑，按時間、價量及重數對照。'))
    return index


def counts_for_hold(db, hold):
    if not hold or hold.get('reason') not in (DATA_HOLD,'validation_or_publication_boundary'):
        return None
    rid = hold.get('reference')
    if db.execute('SELECT 1 FROM history_item_reviews WHERE request_id=?',(rid,)).fetchone():
        return None
    row = db.execute('SELECT day FROM requests WHERE id=?',(rid,)).fetchone()
    return dict(day=row[0] if row else None)


@lru_cache(maxsize=1)
def review_readback():
    from .reference_minutes import ROOT, SCOPE_PIN
    data=json.loads((ROOT/'review_readback.json').read_bytes())
    if digest(data)!='c2911c165e9a803a2a76184fe47e07085c9e3353d8d1adc64eb8e51a6d38d18b' or data['repair_index']!=SCOPE_PIN:
        raise ValueError('review_readback_seal_changed')
    data['scoped']=json.loads((ROOT/'scope_decisions.json').read_bytes())
    if digest(data['scoped'])!=DECISIONS_SHA:
        raise ValueError('limited_scope_seal_changed')
    return data


DECISIONS_SHA='c6d65bf645d0dc6275328c47e2c5aa8433fce64df2a9c43a7d8b32898ca3209f'


@lru_cache(maxsize=1)
def current_batch():
    from .processed_eight import release
    base=review_readback()
    records=dict(base['records'])
    for rid,r in release()['entries'].items():
        records[rid]=dict(day=r['day'],finding=r['finding'],manifest=r['manifest_sha256'],release=r)
    return dict(base,records=records)


def decision_record(scope, applied_at):
    body=dict(scope,applied_at=applied_at,decision_id=digest(scope))
    return dict(body,decision_sha256=digest(body))


def review_sources(db, ids):
    # Fetch only the pinned IDs in the caller's snapshot. Hash after the SQL deadline.
    if not ids or not db.execute("SELECT 1 FROM sqlite_master WHERE name='history_budget_observations'").fetchone():
        return []
    return list(db.execute(f"""SELECT d.request_id, d.work_key, r.day, CAST(p.manifest AS BLOB),
               b.failure_sha256,a.manifest_sha256,a.record FROM history_dispatch d JOIN requests r ON r.id=d.request_id
               LEFT JOIN publication p ON p.id=r.id AND p.day=r.day AND p.state='COMMITTED'
               LEFT JOIN history_review_adjudications a ON a.request_id=r.id
               LEFT JOIN history_budget_observations b ON b.request_id=r.id AND b.origin='local_failure_receipt'
               WHERE d.request_id IN ({','.join('?' for _ in ids)}) AND r.product='TMF'
               AND d.dispatched_at<=d.sdk_entered_at AND d.response_at IS NOT NULL""",tuple(ids)))


def project_reviews(items, index, total, extra_hold, *, batch=None, sources=(), jobs=(), prior=()):
    """Counts cover all original findings, even when the recent list is paged."""
    applied = [x['current'] for x in index.values()]
    scopes = [s for x in applied for s in x['scopes']]
    pending = int(bool(extra_hold))
    counts = dict(total=total+pending, unreviewed=total-len(applied)+pending,
                  unreviewed_items=total-len(applied),global_pending=pending,global_day=extra_hold['day'] if pending else None,
                  corrected=sum(x['status']=='CORRECTED' for x in applied),
                  isolated=sum(x['status']=='ISOLATED' for x in applied),
                  waiting=len({i['id'] for x in applied for i in x['issues'] if i['status']=='WAITING_SOURCE'}),
                  month_unverified_scopes=sum(not s['month_verified'] for s in scopes),
                  native_unqualified_scopes=sum(not s['native_tick'] for s in scopes))
    evidence = batch['records'] if batch else {}
    bound = {rid:(work,day,sha256(raw).hexdigest() if raw else failure)
             for rid,work,day,raw,failure,_,_ in sources}
    decisions={row[0]:(row[-2],json.loads(row[-1])) for row in sources if row[-1] is not None}
    local = {j['day']:j for j in jobs if j['product']=='TMF'}
    counts.update(scope_checked=0,binding_mismatch=0,limited_decisions=0,approved_sessions=0,
                  awaiting_evidence=0,awaiting_application=0)
    for item in items:
        rid=item['request_id']
        if rid in index:
            item['current']=index[rid]['current']
            continue
        c=item['current']=dict(status='UNREVIEWED',label='尚未審查',decided_at=None,
                               checked_at=None,mapped_day=None,issues=[],scopes=[])
        record=evidence.get(rid)
        if not record and rid not in prior:
            continue
        counts['unreviewed']-=1
        counts['unreviewed_items']-=1
        job=local.get(item['day'])
        manifest=None
        if job and job['manifest']:
            manifest=(job['manifest_sha256'] if 'manifest_sha256' in job.keys()
                      else sha256(job['manifest'].encode()).hexdigest())
        # TMFL6 night is a separate gap publication, never the same-day R1 job.
        scope=batch['scoped'].get(rid) if batch else None
        stored=decisions.get(rid)
        pub=record and record.get('release')
        if (not record or (pub and (not job or job['status']!=pub['state']
                or (stored[1].get('decision_sha256') if stored else None)!=pub['original_decision_sha256']))
                or record['finding']!=digest({k:v for k,v in item.items() if k!='current'})
                or bound.get(rid)!=(item['work_key'],record['day'],record['manifest'])
                or (item['contract']=='TMFR1' and manifest!=record['manifest'])
                or (stored and (not scope or stored[0]!=record['manifest']
                    or not stored[1].get('applied_at') or stored[1]!=decision_record(scope,stored[1]['applied_at'])))):
            c.update(status='BINDING_MISMATCH',label='來源或裁決綁定待核對')
            counts['binding_mismatch']+=1
            continue
        if pub:
            from .processed_eight import qualify
            q=qualify(pub)
            uses=[dict(session=k,use=s['use'],minutes=s['minutes'],evidence_sha256=s['sha256']) for k,s in q['sessions'].items()]
            c.update(status='SCOPE_ADJUDICATED',label=q['label'],mapped_day=pub['day'],processed_release=q,
                     decision_id=q['version']+':'+rid,checked_at=q['decided_at'],decided_at=q['decided_at'],decision_sha256=q['decision_sha256'],
                     readable='、'.join(('夜盤' if k=='night' else '日盤')+str(s['rows'])+' 列' for k,s in q['sessions'].items()),
                     remaining=q['remaining'],approved_uses=uses)
            counts['scope_checked']+=1
            counts['limited_decisions']+=1
            counts['approved_sessions']+=len(uses)
            continue
        c.update(label=record['label'],checked_at=batch['checked_at'],mapped_day=record['day'],
                 readable=record['readable'],remaining=scope['remaining'] if scope else record['remaining'])
        counts['scope_checked']+=1
        if stored:
            decision=stored[1]
            c.update(status='SCOPE_ADJUDICATED',decided_at=decision['applied_at'],decision_id=decision['decision_id'],
                     decision_sha256=decision['decision_sha256'],approved_uses=decision['uses'])
            counts['limited_decisions']+=1
            counts['approved_sessions']+=len(decision['uses'])
        elif scope:
            c['status']='AWAITING_APPLICATION'
            counts['awaiting_application']+=1
        else:
            c['status']='WAITING_SOURCE'
            counts['awaiting_evidence']+=1
    return counts


def read_scope(state, cfg, day, session):
    """Read one reviewed TMFR1 interval by official day, never the vendor-day alias."""
    matches = [(item, scope) for item in state.get('review_index', {}).values()
               for scope in item['coverage'] if scope['mapped_day']==day and scope['session']==session]
    if len(matches) != 1:
        raise ValueError('no_unique_reviewed_TMFR1_scope')
    item, scope = matches[0]
    qualification = next((q for q in item['current']['scopes'] if q['session']==session),None)
    scope = dict(scope, qualification=qualification)
    job = next(j for j in state['jobs'] if j['product']=='TMF' and j['day']==scope['query_day'])
    manifest = json.loads(job['manifest'])
    path = (Path(manifest['final'])/'ticks.parquet').resolve()
    if (digest(manifest)!=item['manifest_sha256'] or manifest['request_id']!=scope['request_id']
            or not path.is_relative_to(Path(cfg['historical_storage_root']).resolve())
            or file_sha(path)!=manifest['files'][path.name]['sha256']):
        raise ValueError('review_manifest_or_parquet_changed')
    from .history import _deps
    _deps(cfg['dependency_path'])
    import pyarrow as pa
    import pyarrow.parquet as pq
    with pq.ParquetFile(path) as parquet:
        table = parquet.read(use_threads=False).slice(scope['first_row'],scope['rows'])
    if not (scope['last_row']-scope['first_row']+1 == table.num_rows == scope['rows']
            and table['ts'][0].as_py()==scope['first_ns'] and table['ts'][-1].as_py()==scope['last_ns']
            and table['source_row'][0].as_py()==scope['first_row'] and table['source_row'][-1].as_py()==scope['last_row']):
        raise ValueError('review_row_range_changed')
    for name, value in [('official_trading_date',day),('official_session',session)]:
        table = table.append_column('original_'+name,table[name])
        table = table.set_column(table.schema.get_field_index(name), name, pa.repeat(value,table.num_rows))
    for name in ('request_id','query_day'):
        table = table.append_column(name,pa.repeat(scope[name],table.num_rows))
    return scope, table.replace_schema_metadata({**(table.schema.metadata or {}),
        b'scope':b'TMFR1 observations only; full_day NOT_PROVEN; ContractVerified=false; SourceCompleteness=UNKNOWN; no Native Tick promotion'})
