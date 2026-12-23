"""Offline build. Never write to installed releases, data stores or session controls."""
from pathlib import Path
import json, hashlib, os, subprocess, sys, shutil, re, datetime, ast
here=Path(__file__).resolve().parent
root=here.parent
def load(p):return json.loads(p.read_bytes())
def sha(p):
    with p.open('rb') as f:return hashlib.file_digest(f,'sha256').hexdigest()
base=load(here/'baseline.json')
engine=base['product']=='engine'
def inventory(path):
    files={}
    for f in path.rglob('*'):
        if f.lstat().st_file_attributes&1024:raise ValueError('unexpected link '+str(f))
        if f.name in ('.private','.secrets') or f.name.startswith('.env') or f.suffix.lower() in ('.pfx','.key','.pem','.p12'):raise ValueError('Private material in source')
        if f.is_file() and '__pycache__' not in f.parts and f.suffix!='.pyc':
            files[f.relative_to(path).as_posix()]=sha(f)
    return files
def put(p,data):
    with p.open('x',encoding='utf8') as out:json.dump(data,out,sort_keys=True,indent=2,ensure_ascii=False)
def run_dir(name):
    if not re.fullmatch('[a-zA-Z0-9_-]{1,36}',name):raise ValueError('use a short new run name')
    return (here if engine else here/'toolchain')/'builds'/name
def build(name):
    run=run_dir(name)
    src=here/'source'
    stage=run/'product'
    before=inventory(src)
    if not before:raise ValueError('missing source')
    run.mkdir(parents=True)
    put(run/'inputs.json',before)
    for k,v in before.items():
        p=stage/k
        p.parent.mkdir(parents=True,exist_ok=True)
        shutil.copyfile(src/k,p)
        if sha(p)!=v:raise ValueError(k)
        if p.suffix=='.py':compile(p.read_bytes(),str(p),'exec',ast.PyCF_ONLY_AST)
    lib=here/'node_modules' if engine else here/'toolchain/node_modules'
    node=root/'runtime/node24/node.exe' if engine else here/'toolchain/node.exe'
    web=stage/'w/tmf-strategy-web' if engine else stage/'dashboard'
    if (web/'dist').exists():raise ValueError('Do not import a prior dist into source.')
    cfg=load(here/'toolchain.json')
    for k,v in cfg.items():
        p=here/k
        if not p.resolve(strict=True).is_relative_to(root) or sha(p)!=v:raise ValueError('toolchain changed '+k)
    env={**os.environ,'CLOUDFLARE_CF_FETCH_ENABLED':'false','WRANGLER_SEND_METRICS':'false',
         'WRANGLER_WRITE_LOGS':'false','NODE_ENV':'production','NEXT_TELEMETRY_DISABLED':'1',
         'RAYON_NUM_THREADS':'2','GOMAXPROCS':'2','UV_THREADPOOL_SIZE':'2',
         'SITES_RUNTIME_ROOT':str(run/'scratch'),'COREPACK_ENABLE_NETWORK':'0','npm_config_offline':'true'}
    commands=[[node,lib/'vinext/dist/cli.js','build']] if engine else [
        [node,lib/'typescript/bin/tsc','--noEmit'],[node,lib/'vite/bin/vite.js','build']]
    with (run/'build.log').open('xb') as f:
        for cmd in commands:
            res=subprocess.run(cmd,env=env,cwd=web,stdout=f,stderr=subprocess.STDOUT,timeout=300,
                               creationflags=subprocess.BELOW_NORMAL_PRIORITY_CLASS|subprocess.CREATE_NO_WINDOW)
            if res.returncode:raise RuntimeError(f'build exit {res.returncode}, see {run}/build.log')
    dist=web/'dist'
    built=inventory(dist)
    if not built or not any(k.endswith('.js') for k in built):raise ValueError('missing JS')
    if engine and not any('history-analytics-' in k and k.endswith('.js') for k in built):raise ValueError('missing worker')
    if not engine and 'index.html' not in built:raise ValueError('missing index')
    bad=[k for k in built if b'tmf-analyzer' in (dist/k).read_bytes().lower()]
    if bad:raise ValueError('old workspace in output '+str(bad))
    if inventory(src)!=before:raise ValueError('source changed while building')
    for k,v in before.items():
        if (stage/k).suffix!='.ts' and sha(stage/k)!=v:raise ValueError('input changed '+k)
    put(run/'build.json',dict(time=datetime.datetime.now().astimezone().isoformat(),product=base['product'],version=base['version'],
        source=sha(run/'inputs.json'),toolchain=sha(here/'toolchain.json'),dist=dist.relative_to(stage).as_posix(),files=built,
        digest=hashlib.sha256(json.dumps(built,sort_keys=True,separators=(',',':'),ensure_ascii=False).encode()).hexdigest(),
        status='BUILT_OFFLINE',productionActivated=False))
    print('BUILT_OFFLINE',name,len(before),len(built),load(run/'build.json')['digest'],flush=True)
if __name__=='__main__':
    if len(sys.argv)!=2:raise SystemExit('build.py RUN_ID')
    build(sys.argv[1])

