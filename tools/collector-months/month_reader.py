"""Collector TMF 每盤原月資格。無 SDK、唯讀 publication，不改寫收件與原始 Manifest。"""
import argparse,hashlib,json,sqlite3,datetime as dt
from pathlib import Path
from contextlib import closing
HERE=Path(__file__).resolve().parent
def get(p):return json.loads(p.read_bytes())
def digest(p):
    with p.open('rb') as f:return hashlib.file_digest(f,'sha256').hexdigest()
def read_scopes(date=None,kind=None,month=None,request=None):
    current=get(HERE/'CURRENT.json')
    file=HERE/'versions'/current['version']/'month-ledger.json'
    if digest(file)!=current['sha256']:raise ValueError('month ledger changed')
    data=get(file)
    cfg=get(Path(get(HERE.parent/'collector-operations/collector-current.json')['config']))
    metadata=Path(cfg['metadata_root'])/'jobs.sqlite3'
    answer={}; checked={}
    with closing(sqlite3.connect(metadata.as_uri()+'?mode=ro',uri=True,timeout=.25)) as db:
        for key,s in data['sessions'].items():
            if any(value and s[field]!=value for field,value in [('date',date),('kind',kind),('month',month),('request',request)]):continue
            request_id=s['request']
            src=data['sources'][request_id]
            if request_id not in checked:
                found=db.execute('select day,state,manifest from publication where id=?',(request_id,)).fetchone()
                day=src['sourceDate']
                if not found or found[:2]!=(day,'COMMITTED') or hashlib.sha256(found[2].encode()).hexdigest()!=src['manifest']:
                    raise ValueError('publication changed: '+request_id)
                path=Path(cfg['historical_storage_root'])/'TMF/R1'/day[:4]/day[5:7]/day/request_id
                if digest(path/'manifest.json')!=src['manifest'] or digest(path/'ticks.parquet')!=src['parquet'] or digest(path/'raw.json.zst')!=src['raw']:
                    raise ValueError('source changed: '+request_id)
                checked[request_id]={**src,'path':str(path)}
            answer[key]=s
    return {**current,'checkedAt':dt.datetime.now().astimezone().isoformat(),'verifiedAt':data['verifiedAt'],
        'sourceCount':len(checked),'count':len(answer),'status':'VERIFIED_SESSION_MONTH' if answer else 'NO_SCOPE',
        'basis':data['basis'],'sources':checked,'sessions':answer}
if __name__=='__main__':
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--date',help='官方交易日 YYYYMMDD 或 YYYY-MM-DD')
    p.add_argument('--kind',choices=['day','night'])
    p.add_argument('--month',help='到期月 YYYYMM')
    p.add_argument('--request')
    a=p.parse_args()
    result=read_scopes(a.date.replace('-','') if a.date else None,a.kind,a.month,a.request)
    print(json.dumps(result,ensure_ascii=False,indent=2))
