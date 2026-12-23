"""Append-only notice decisions. No hold deletion, SDK access, or arbitrary calendar edits."""
from pathlib import Path
from urllib.parse import urlparse
from datetime import datetime,timezone
import json
from .relocation import evidence_path
from .common import load,atomic,digest,file_sha,aware,stamp

def notice_is_pdf(notice):
    return urlparse(notice.get('link','')).path.lower().endswith('.pdf')

def validate(decision,notice,hold_sha,*,evidence_roots):
    if decision.get('SchemaVersion')!='IMDC_CALENDAR_REVIEW_v1' or decision.get('Approved') is not True or not decision.get('ReviewReference'):raise ValueError('explicit_notice_review_required')
    if decision.get('DecisionId')!=digest({k:v for k,v in decision.items() if k!='DecisionId'}):raise ValueError('notice_decision_digest')
    if decision.get('NoticeId')!=notice.get('NoticeId') or decision.get('NoticeMetadataSHA256')!=digest({k:v for k,v in notice.items() if k not in ('ContentSHA256','ContentPath','ContentFetchedAt')}):raise ValueError('notice_identity_changed')
    if decision.get('OriginalHoldSHA256')!=hold_sha:raise ValueError('original_notice_hold_binding')
    if decision.get('Products')!=['TMF','TX','MTX'] or decision.get('CalendarImpact') not in ('NONE','SERVICE_WINDOW_ONLY'):raise ValueError('calendar_change_requires_new_verified_calendar')
    if not decision.get('Reason') or len(decision['Reason'])>4096:raise ValueError('bounded_full_content_review_reason_required')
    role='full_notice_pdf' if notice_is_pdf(notice) else 'full_notice_html'
    if role=='full_notice_pdf' and not notice.get('ContentSHA256'):raise ValueError('notice_pdf_body_unbound')
    total=0;full=[]
    for evidence in decision.get('Evidence',[]):
        path=evidence_path(evidence['path']).resolve();u=urlparse(evidence['url'])
        if u.scheme!='https' or u.hostname!='www.taifex.com.tw' or not any(path.is_relative_to(Path(r).resolve()) for r in evidence_roots):raise ValueError('official_owned_notice_evidence_required')
        size=path.stat().st_size;total+=size
        if size>2097152 or total>8388608 or file_sha(path)!=evidence['sha256']:raise ValueError('notice_source_hash_or_capacity')
        if evidence.get('role')==role:full.append(evidence['sha256'])
    if not full or not decision.get('FullContentAndAttachmentsReviewed'):raise ValueError('full_notice_not_just_title_required')
    if notice.get('ContentSHA256') and notice['ContentSHA256'] not in full:raise ValueError('notice_body_changed_new_review_required')
    for window in decision.get('HistoricalServiceBlocks',[]):
        if aware(window['start'])>=aware(window['end']):raise ValueError('bounded_maintenance_window_required')
    return decision

def queue(cfg,path):
    decision=load(path,65536);root=Path(cfg['calendar_manager_root']);hold=root/'notice_hold.json'
    if not hold.is_file():raise ValueError('existing_original_notice_hold_required')
    original=load(root/'notice_current.json') if (root/'notice_current.json').is_file() else load(hold);notice=next((n for n in original['notices'] if n['NoticeId']==decision.get('NoticeId')),None)
    if not notice:raise ValueError('notice_not_in_original_hold')
    validate(decision,notice,file_sha(hold),evidence_roots=cfg['calendar_review_evidence_roots'])
    folder=root/'review_requests';folder.mkdir(exist_ok=True);dest=folder/(decision['DecisionId']+'.json')
    if dest.exists():
        if load(dest)!=decision:raise ValueError('append_only_review_conflict')
    else:atomic(dest,decision)
    return {'DecisionId':decision['DecisionId'],'queued':True,'original_hold_unchanged':True,'runtime_must_apply_at_safe_boundary':True,'SDK_calls':0}

def resolve(cfg,state,notices,now):
    root=Path(cfg['calendar_manager_root']);hold=root/'notice_hold.json'
    if not hold.is_file():return list(notices),[],[]
    hold_sha=file_sha(hold);folder=root/'review_requests';decisions={};blocks=[];ids=[]
    paths=sorted(folder.glob('*.json')) if folder.is_dir() else []
    if len(paths)>256:raise ValueError('notice_review_request_bound_requires_operator')
    for path in paths:
        value=load(path,65536);notice=next((n for n in notices if n['NoticeId']==value.get('NoticeId')),None)
        if not notice:continue
        try:validate(value,notice,hold_sha,evidence_roots=cfg.get('calendar_review_evidence_roots',[]))
        except (ValueError,OSError,KeyError):continue # A bad/stale decision never clears a notice.
        if not state.db.execute('SELECT 1 FROM calendar_review_decisions WHERE id=?',(value['DecisionId'],)).fetchone():
            with state.transaction():state.db.execute('INSERT INTO calendar_review_decisions VALUES(?,?,?,?)',(value['DecisionId'],value['NoticeId'],hold_sha,json.dumps(value,ensure_ascii=False,sort_keys=True)))
        decisions[notice['NoticeId']]=value;ids.append(value['DecisionId'])
        blocks.extend(w for w in value.get('HistoricalServiceBlocks',[]) if aware(w['start'])<=now<aware(w['end']))
    return [n for n in notices if n.get('NoticeId') not in decisions],ids,blocks
