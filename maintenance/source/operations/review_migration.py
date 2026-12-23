"""Preserve the chart and r058 decisions. Install only the Dashboard read cache after backup."""
from contextlib import closing
import json
from pathlib import Path
import sqlite3
from types import SimpleNamespace

from independent_collector.chart_use import CLAIM, BINDING
from independent_collector.review_index import read_index, QUALIFIED_DIGEST
from independent_collector.item_reviews import effective_history_review
from independent_collector.common import atomic, digest, file_sha, load, stamp
from independent_collector.state import State

ROOT = Path(__file__).resolve().parents[1]
BASE_SOURCE = '86039347d804b05039d46869286560ed8d3b37e293a6899e0db0e714fc9ad209'
CASE = ROOT/'operations/CHART_BINDING.json'

def require(ok, reason):
    if not ok:
        raise RuntimeError('review_migration:' + reason)


def binding():
    require(file_sha(CASE) == BINDING, 'binding_changed')
    package = load(CASE)
    require(package['approved'] == CLAIM,'compiled_chart_binding_changed')
    study = ROOT.parent/'tmf_close_tick_ab_20261213_001'
    require(file_sha(study/'SHA256SUMS') == package['study_sha256']
            and all(file_sha(study/name) == value for name,value in package['evidence'].items()),
            'study_evidence_changed')
    return CLAIM

def preview(db_path, *, stopped=False):
    b = binding()
    rid = b['request_id']
    with closing(sqlite3.connect(Path(db_path).resolve(strict=True).as_uri()+'?mode=ro',uri=True,timeout=.25)) as db:
        db.row_factory = sqlite3.Row
        db.execute('BEGIN')
        if stopped:
            require(not State.session_blockers(SimpleNamespace(db=db)), 'unresolved_session')
        for table,condition in [('requests',"state IN ('INFLIGHT','UNKNOWN')"),
                                ('publication',"state='PREPARED'"),('archives',"status='PROCESSING'")]:
            require(not db.execute(f'SELECT 1 FROM {table} WHERE {condition} LIMIT 1').fetchone(),
                    'unresolved_'+table)
        index=read_index(db)
        require(rid in index,'chart_review_missing')
        uses = [scope['chart_use'] for item in index.values()
                for scope in item['current']['scopes'] if 'chart_use' in scope]
        require(uses==[b],'chart_qualification_mismatch')
        row=db.execute('SELECT manifest FROM publication WHERE id=?',(rid,)).fetchone()
        path=Path(json.loads(row[0])['final'])
        require(file_sha(path/'request.json') == b['request_file_sha256'] and
                file_sha(path/'manifest.json') == b['manifest_sha256'] and
                all(file_sha(path/name)==item['sha256'] for name,item in b['files'].items()),
                'original_chart_inputs_changed')
        original=db.execute("SELECT value FROM control WHERE key='history_review_required'").fetchone()
        remaining,_=effective_history_review(db,json.loads(original[0]) if original else None)
        return dict(status='APPLIED', request_id=rid, binding_sha256=BINDING,
                    qualifications_digest=QUALIFIED_DIGEST, effective_review=remaining,
                    rows=len(b['rows']),volume=b['lots'],purpose=b['purpose'],metadata_changed=False,
                    projection_only=True, chart_version=b['chart_version'], source_rows=b['rows'])

def backup(db_path,folder):
    """The installation lock and maintenance hold are active, and the old process has exited."""
    checked = preview(db_path,stopped=True)
    import scope_migration
    checked['limited_before']=scope_migration.preflight(db_path)
    require(checked['limited_before']['status']=='APPLIED','previous_scopes_not_applied')
    from independent_collector.reference_minutes import repair_index,ROOT as POLICIES,REPAIR_PIN
    folder50=POLICIES/'repair50'
    with closing(sqlite3.connect(db_path.resolve(strict=True).as_uri()+'?mode=ro',uri=True,timeout=.25)) as con:
        con.execute('BEGIN')
        for day,binding in repair_index()['days'].items():
            job=con.execute("SELECT status,manifest FROM jobs WHERE product='TMF' AND day=?",(day,)).fetchone()
            require(job and job[0]==binding['status'] and digest(json.loads(job[1]))==binding['manifest_sha256'],
                    'repair50_job_changed_'+day)
            for kind,part in binding['sessions'].items():
                data=load(folder50/(day+'_'+kind+'.json'))
                require(digest(data)==part['sha256'],'repair50_pack_changed')
                page=data['observations']
                if page:require(file_sha(folder50/Path(page['file']).name)==page['sha256'],'repair50_segment_changed')
        from independent_collector.reference_minutes import scope_index,SCOPE_PIN,read_repair,repair_projection,by_official,repair_counts
        from independent_collector.cli import effective_calendar
        cfg=load(ROOT/'operations/LONG_TERM_CONFIG.TEMPLATE.json')
        scope_migration.check_files(cfg)
        calendar=effective_calendar(cfg)
        con.row_factory=sqlite3.Row
        reviews=read_index(con)
        sources=[]
        for day in scope_index()['days']:
            status,manifest=con.execute("SELECT status,manifest FROM jobs WHERE product='TMF' AND day=?",(day,)).fetchone()
            sources.append(repair_projection(cfg,calendar,day,status,digest(json.loads(manifest)),reviews))
        groups=by_official(sources)
        counts=repair_counts(groups.values())
        require(counts['requests']==153 and counts['sessions']==302,'repair153_binding_changed')
        for row in groups.values():
            for session,part in row['sessions'].items():
                data=read_repair(cfg,row,session)
                if part['storage']=='repair153' and part['observation']:
                    page=data['observations']
                    require(file_sha(POLICIES/'repair153'/Path(page['file']).name)==page['sha256'],'repair153_segment_changed')
        from independent_collector.reference_minutes import order_index,ORDER_PIN
        for d,proof in order_index().items():
            for kind,p in proof['sessions'].items():
                require(groups[d]['sessions'][kind]['order_reference']['request_id']==proof['request_id'],'order6_changed')
                read_repair(cfg,groups[d],kind,True,0,1,trade_reference=True)
        checked['order6_binding']=ORDER_PIN
        checked['scope153_binding']=SCOPE_PIN
    checked['retrospective_bindings']=REPAIR_PIN
    path = folder/'METADATA_BEFORE.sqlite3'
    path.touch(exist_ok=False)
    with closing(sqlite3.connect(db_path.resolve(strict=True).as_uri()+'?mode=ro',uri=True,timeout=.25)) as db, \
            closing(sqlite3.connect(path)) as copy:
        db.execute('BEGIN')
        n = db.execute('SELECT count(*) FROM evidence').fetchone()[0]
        db.backup(copy)
        require(copy.execute('PRAGMA quick_check').fetchall()==[('ok',)]
                and copy.execute('SELECT count(*) FROM evidence').fetchone()[0]==n, 'full_backup_failed')
    receipt = dict(checked,backup=str(path),backup_sha256=file_sha(path),evidence_rows=n,backed_up_at=stamp())
    atomic(folder/'REVIEW_BACKUP.json',receipt)
    return receipt


def verify_offline(cfg,folder,source):
    import scope_migration
    path=Path(cfg['metadata_root'])/'jobs.sqlite3'
    check=preview(path,stopped=True)
    prior=load(folder/'REVIEW_BACKUP.json')
    saved=Path(prior['backup'])
    require(saved==folder/'METADATA_BEFORE.sqlite3'
            and prior['limited_before']==scope_migration.preflight(path), 'scope_backup_mismatch')
    from cache_migration import apply_stopped
    limited=dict(prior['limited_before'],inserted=0)
    result=apply_stopped(path,prior)
    atomic(folder/'CACHE_APPLIED.json',result)
    check.update(verified_at=stamp(),source_sha256=source,limited=limited,cache=result,
                 metadata_changed=result['changed'],projection_only=True)
    atomic(folder/'REVIEW_APPLIED.json',check)
    return check
