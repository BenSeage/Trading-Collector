"""Reuse existing lossless export; only our closed runs, never old/active source DBs."""
from pathlib import Path
from .relocation import capture_path
from .common import load,atomic,file_sha
def closed_archive(db_path,closure_path,live_root,archive_root):
    from .capture.storage import archive_database,database_binding
    db=capture_path(db_path).resolve();root=Path(live_root).resolve();proof=load(capture_path(closure_path))
    if not db.is_relative_to(root) or proof.get('writer_closed') is not True or proof.get('unknown_tail') is not False:raise ValueError('own_clean_closed_source_required')
    binding=database_binding(db,proof['CaptureRunId'])
    if binding['DatabaseId']!=proof['DatabaseId']:raise ValueError('closed_database_identity_mismatch')
    out=Path(archive_root)/proof['CaptureRunId'];part=out.with_name(out.name+'.part')
    if out.exists():
        m=load(out/'manifest.json')
        if m.get('CollectorSource')!=binding:raise ValueError('archive_source_identity_mismatch')
        for r in m['files']:
            if file_sha(out/r['path'])!=r['sha256']:raise ValueError('archive_output_hash')
        return m
    # A part from an interrupted archive is preserved; no blind restart/overwrite.
    result=load(part/'manifest.json') if (part/'manifest.json').exists() else archive_database(db,part)
    for r in result['files']:
        if file_sha(part/r['path'])!=r['sha256']:raise ValueError('archive_output_hash')
    result={**result,'CollectorSource':binding,'closure_sha256':file_sha(closure_path),'wire_stream_complete':False}
    atomic(part/'manifest.json',result);part.rename(out);return result
