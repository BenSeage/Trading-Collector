"""Initialize the existing Writer before SDK callbacks; no alternate queue or writer."""
import os
from .common import load

def prepare(capture):
    if capture.writer is not None:raise RuntimeError('capture_writer_already_initialized')
    capture._assert_deployment_authorized()
    capture.root.mkdir(parents=True,exist_ok=True)
    with capture._lock_path.open('xb') as out:out.write(str(os.getpid()).encode())
    from .capture.storage import atomic_json
    if not capture.control.exists():atomic_json(capture.control,{'enabled':True,'shadow_enabled':False})
    control=load(capture.control)
    capture._last_worker_reload_token=control.get('worker_reload_token')
    capture._last_capture_recover_token=control.get('capture_recover_token')
    capture._health['StartupContractResolution']='PENDING_NOT_MARKET_QUALIFIED'
    capture._start_writer()
    if not capture.ready.wait(float(capture.config.get('startup_timeout_seconds',5))):
        raise RuntimeError('capture_writer_startup_not_ready')
    if not capture.writer.is_alive():raise RuntimeError('capture_writer_stopped_during_startup')

def attach(capture,api,primary):
    from .capture.runtime import contract_info
    if not capture.writer or not capture.writer.is_alive() or not capture.ready.is_set():
        raise RuntimeError('capture_writer_required_before_contract_binding')
    capture._api=api
    _,code,info=contract_info(api,'TMFR1',primary)
    capture.contracts[code]=info
    capture._health['StartupContractResolution']='BOUND_AFTER_OWN_LOGIN_AND_CONTRACT_RESOLUTION'

def finish(capture):
    result=capture.stop()
    stats=capture.ingress.stats()
    complete=bool(result.get('complete') and capture.ingress.drained()
                  and stats['Accepted']==stats['CommittedEvents'] and not stats['UncommittedEvents'])
    return {**result,'complete':complete,'counters':stats,'unknown_tail':not complete,
            'accepted_not_committed':stats['Accepted']-stats['CommittedEvents']}


def wait_for_writer_exit(capture, first_result):
    # The existing host waits on this same owner's stop Future and projects
    # STOP_BLOCKED if the Writer is still live. Never force the Writer or
    # resume callbacks. A previously unknown tail stays unknown.
    if not first_result.get('writer_alive'):
        return first_result
    writer=capture.writer
    if writer is None:
        raise RuntimeError('capture_writer_identity_missing')
    writer.join()
    lock_error=None
    try:capture._lock_path.unlink(missing_ok=True)
    except OSError as error:lock_error=type(error).__name__
    stats=capture.ingress.stats()
    return {**first_result,'complete':False,'writer_alive':False,'unknown_tail':True,
            'counters':stats,'accepted_not_committed':stats['Accepted']-stats['CommittedEvents'],
            'writer_exited_after_initial_stop_deadline':True,'writer_lock_release_error':lock_error}
