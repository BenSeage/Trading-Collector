"""Which MTX answers marked PARTIAL or FAILED are settled. Originals and their status never change.
New answers carry their own close review. The first 587 days were stored before it covered MTX, so
they are settled by a pinned replay of exactly those answers."""
import json
from functools import lru_cache
from pathlib import Path
from .boundary import NO_NIGHT

ROOT = Path(__file__).resolve().parents[2]/'policies'/'mtx_review'
PIN = 'e49fb52526042363c7a2d1190963409d14885a045858f7f49ef8c66dc93d14c9'
SESSION_ONLY = ['session_coverage_partial']


@lru_cache(maxsize=1)
def release():
    from hashlib import sha256
    b = (ROOT/'manifest.json').read_bytes()
    if sha256(b).hexdigest() != PIN:raise ValueError('mtx_review_manifest_changed')
    return json.loads(b)['entries']


def nights_held(requests):
    """Trading days whose MTX night is stored, under its own date or the holiday it ended on."""
    return {key[:10] for r in requests if r.get('product') == 'MTX' and r.get('session_rows')
            for key in json.loads(r['session_rows']) if key.endswith('/night')}


def problem():
    """Why the pinned replay cannot be used, or None. Its days then stay listed for review, and history goes on."""
    try:release()
    except (OSError, ValueError) as error:return str(error) if isinstance(error, ValueError) else 'mtx_review_manifest_unreadable'


def entry(row):
    found = None if problem() else release().get(row['id'])
    return found if found and found['day'] == row['day'] else None


def repaired(row):
    """A failed answer whose order was restored from its own kept response."""
    found = entry(row)
    return bool(found and found['category'] == 'REPAIRED_ORDER' and row['state'] == 'FAILED')


def settled(row, held):
    found = entry(row)
    if found:return not found['needs_night'] or row['day'] in held
    if row.get('close_reason') == 'isolated_historical_close_exception':return True
    # Only the night is missing and it is held elsewhere. Every other row was checked by the close review.
    unassigned, reasons = json.loads(row.get('review_detail') or '[null,[]]')
    return (row['day'] in held and reasons == SESSION_ONLY and row.get('close_reason') == NO_NIGHT
            and unassigned == (row.get('close_rows') or 0) and row['day'] + '/day' in (row.get('session_rows') or ''))
