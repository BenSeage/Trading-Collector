"""Prepare a versioned update or an exact rollback. Only the local maintenance slot changes."""
import sys, os, json, datetime, hashlib, zipfile, shutil, subprocess
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parent))
from build import base, here, root, engine, run_dir, inventory, put, sha, load

def check(ok, reason):
    if not ok:raise ValueError(reason)
def digest(files):
    return hashlib.sha256(json.dumps(files,sort_keys=True,separators=(',',':'),ensure_ascii=False).encode()).hexdigest()
def archive(dir,rollback):
    z=here/'baseline.zip'
    check(sha(z)==base['archive'],'archive digest')
    with zipfile.ZipFile(z) as pack:
        check(set(pack.namelist())==set(base['files']),'archive file set')
        for k,exp in base['files'].items():
            check(not Path(k).anchor and '..' not in Path(k).parts,'relative path')
            if not rollback and k.startswith('product/'):continue
            f=dir/k
            f.parent.mkdir(exist_ok=True,parents=True)
            with f.open('xb') as w:w.write(pack.read(k))
            check(sha(f)==exp,k)
        return {k[8:]:pack.read(k) for k in pack.namelist() if k.startswith('product/') and k.count('/')==1 and k.endswith('.json')}
def engine_release(p, old, inp, build, version):
    spec,art,lock=[json.loads(old[k+'.json']) for k in ('SOURCE_MANIFEST','BUILD_MANIFEST','TOOL_MANIFEST')]
    files={k[2:]:v for k,v in inp.items() if k.startswith('w/')}
    src=digest(files)
    ui=build['digest']
    changed=sorted(k for k in set(files)|set(spec['files']) if files.get(k)!=spec['files'].get(k))
    spec.update(files=files,source_sha256=src,build_sha256=ui,file_count=len(files),candidate=version,
                based_on=lock['source'],modified=changed,webArtifact=version,executionRevision=version,uiAcceptance=False)
    art.update(files=build['files'],build_sha256=ui,file_count=len(build['files']),candidate=version,webArtifact=version)
    put(p/'SOURCE_MANIFEST.json',spec)
    put(p/'BUILD_MANIFEST.json',art)
    for k in ['RELEASE.json','DAILY_POLICY.json']:
        obj=load(p/k)
        obj['executionRevision']=version
        if k=='RELEASE.json':
            obj.update(version=version,sourceSha256=src,buildSha256=ui,basedOn=base['version'],webBuildVersion=version)
        else:obj.update(candidate=version,uiAcceptance=False,deployment_eligible=False)
        (p/k).write_text(json.dumps(obj,sort_keys=True,indent=2,ensure_ascii=False),encoding='utf8')
    lock.update(executionRevision=version,candidate=version,source=src,build=ui,isolatedCandidate=True,
        uiAcceptance=False,productAcceptance=False,deployment_eligible=False,realLoginAuthorized=False)
    for field in ['manifests','files']:
        lock[field]={k:sha(p/k) for k in lock[field]}
    put(p/'TOOL_MANIFEST.json',lock)
    new=sha(p/'TOOL_MANIFEST.json')
    was=base['files']['product/TOOL_MANIFEST.json']
    bindings={}
    n=p.parent/'jobs/context-sync-night'
    for sub in ('context-sync-night','close-sync/worker-43','performance-sync/worker-46'):
        j=p.parent/'jobs'/sub
        f=j/'binding.json'
        x=load(f)
        x['priorBinding']=sha(f)
        if j==n:
            data=(j/'run.py').read_bytes()
            check(x['tool']==was and was.encode() in data,'context tool binding')
            (j/'run.py').write_bytes(data.replace(was.encode(),new.encode()))
            x.update(tool=new,daily=version)
        elif sub.startswith('close'):
            check(x['tool']==was,'close tool binding')
            x.update(tool=new,revision=version,readers=[dict(bootstrap=sha(n/'run.py'),context=sha(n/'binding.json'),tool=new)])
        else:
            check(was in x['toolHashes'],'performance tool binding')
            x.update(toolHashes=[new],priorScan=x['priorBinding'])
        x['files']={k:sha(j/k) for k in x['files']}
        f.write_text(json.dumps(x,sort_keys=True,indent=2,ensure_ascii=False),encoding='utf8')
        bindings[sub]=sha(f)
    return dict(version=version,source=src,build=ui,tool=new,bindings=bindings)
def collector_release(p,old,inp,build,version):
    original=json.loads(old['SOURCE_MANIFEST.json'])
    files=inventory(p)
    rel={k:v for k,v in files.items() if k.startswith(('dashboard/src/','dashboard/dist/')) or
         k in ('collector.py','dashboard/package.json','dashboard/pnpm-lock.yaml','dashboard/tsconfig.json','dashboard/vite.config.ts','dashboard/index.html') or
         (Path(k).parent.as_posix() in ('src/independent_collector','src/independent_collector/capture','operations') and k.endswith('.py')) or
         (Path(k).parent.as_posix()=='windows' and k.endswith(('.py','.ps1','.bat','.url'))) or
         (Path(k).parent.as_posix()=='windows/tray' and k.endswith(('.ps1','.cs','.exe')))}
    def mapped(v):return {str(root/'releases'/v/k):h for k,h in rel.items()}
    same=mapped(base['version'])==original['files'] and all(v==base['files'].get('product/'+k) for k,v in files.items()) and len(files)+2==sum(k.startswith('product/') for k in base['files'])
    if same:
        version=base['version']
        for k in ['SOURCE_MANIFEST.json','DASHBOARD_BUILD.json']:(p/k).write_bytes(old[k])
    else:
        import ast,re
        tree=ast.parse((p/'src/independent_collector/__init__.py').read_bytes())
        versions=[ast.literal_eval(n.value) for n in tree.body if isinstance(n,ast.Assign)
                  and any(isinstance(t,ast.Name) and t.id=='VERSION' for t in n.targets)]
        check(len(versions)==1 and re.fullmatch(r'IMDC-001-r\d{3,}',versions[0]),'set release VERSION')
        version=versions[0]
        check(version!=base['version'] and not (root/'releases'/version).exists(),'set a new unused VERSION before building changes')
        spec=mapped(version)
        source=digest(spec)
        cfgpath=p/'operations/LONG_TERM_CONFIG.TEMPLATE.json'
        winpath=p/'windows/collector-current.json'
        def save(path,obj):
            path.write_text(json.dumps(obj,sort_keys=True,indent=2,ensure_ascii=False),encoding='utf8')
        cfg=json.loads(cfgpath.read_text(encoding='utf8').replace(base['version'],version))
        save(cfgpath,cfg)
        win=json.loads(winpath.read_text(encoding='utf8').replace(base['version'],version))
        win['source_sha256']=source
        save(winpath,win)
        operations=p.parent/'tools/collector-operations'
        for f in (p/'windows').iterdir():
            if f.is_file() and f.suffix in ('.bat','.url','.py','.ps1'):
                shutil.copyfile(f,operations/f.name)
        save(operations/'collector-current.json',win)
        auto=p/'policies/AUTO_START_POLICY.json'
        new_policy=dict(Approved=False,ApprovedAt=None,ApprovalReference=None,SourceSHA256=source)
        save(auto,{**load(auto),**new_policy})
        policy=p/'LONG_TERM_OPERATION_POLICY.json'
        binding=load(policy)
        binding['AutomaticRecovery'].update(Approved=False,SourceSHA256=source)
        binding.update(**new_policy,DeploymentApproved=False,CReleaseApproved=False,SourceVersion=version,
                       AutoStartPolicySHA256=sha(auto),RetentionPolicySHA256=sha(p/'RETENTION_POLICY.json'),
                       ConfigTemplateSHA256=digest({k:v for k,v in cfg.items() if k!='run_id'}))
        save(policy,binding)
        put(p/'SOURCE_MANIFEST.json',dict(source_version=version,files=spec,source_sha256=digest(spec),parent_source_sha256=original['source_sha256']))
        put(p/'DASHBOARD_BUILD.json',dict(root=json.loads(old['DASHBOARD_BUILD.json'])['root'],files=build['files'],build_sha256=build['digest']))
    check(load(p/'SOURCE_MANIFEST.json')['source_sha256']==digest(mapped(version)),'collector source')
    return dict(version=version,source=digest(mapped(version)),build=build['digest'],sameRelease=same,needsNewPolicyBinding=not same)
def verify(slot):
    receipt=load(slot/'receipt.json')
    directory=slot/'payload'
    check(inventory(directory)==receipt['files'],'payload mismatch')
    p=directory/'product'
    if engine:
        cmd=[str(root/'tmf-strategy-web/.engine-venv/Scripts/python.exe'),'-I','-B','-c',
             "import sys,os;sys.path.insert(0,os.getcwd());from product_files import verify_product;verify_product()"]
        subprocess.run(cmd,cwd=p,check=True,timeout=60)
        for b in (directory/'jobs').rglob('binding.json'):
            x=load(b)
            check(all(sha(b.parent/k)==h for k,h in x['files'].items()),str(b))
            tool=sha(p/'TOOL_MANIFEST.json')
            check(tool in (x['toolHashes'] if 'toolHashes' in x else [x['tool']]),'job binding')
    else:
        x=load(p/'SOURCE_MANIFEST.json')
        check(digest(x['files'])==x['source_sha256'],'source digest')
        dest=root/'releases'/x['source_version']
        for k,h in x['files'].items():check(sha(p/Path(k).relative_to(dest))==h,k)
        win=load(p/'windows/collector-current.json')
        binding=load(p/'LONG_TERM_OPERATION_POLICY.json')
        check(load(directory/'tools/collector-operations/collector-current.json')==win,'central registry')
        cfg=load(p/'operations/LONG_TERM_CONFIG.TEMPLATE.json')
        check(win['version']==x['source_version'] and Path(win['collector_root'])==dest and
              binding['SourceSHA256']==win['source_sha256']==x['source_sha256'],'collector registry')
        check(digest({k:v for k,v in cfg.items() if k!='run_id'})==binding['ConfigTemplateSHA256'],'configuration hash')
        check(binding['AutoStartPolicySHA256']==sha(p/'policies/AUTO_START_POLICY.json') and
              binding['RetentionPolicySHA256']==sha(p/'RETENTION_POLICY.json'),'policy hashes')
        if receipt['proof'].get('needsNewPolicyBinding'):
            check(not any([binding['Approved'],binding['DeploymentApproved'],binding['AutomaticRecovery']['Approved'],
                           load(p/'policies/AUTO_START_POLICY.json')['Approved']]),'unexpected prior approval')
        y=load(p/'DASHBOARD_BUILD.json')
        check(inventory(p/'dashboard/dist')==y['files'] and digest(y['files'])==y['build_sha256'],'dashboard build')
    return receipt
def main(action,name):
    run=run_dir(name)
    slot=here/'slots'/name
    if action=='verify':
        print('VERIFIED',name,len(verify(slot)['files']))
        return
    check(action in ('update','restore'),'action')
    slot.mkdir(parents=True)
    directory=slot/'payload'
    p=directory/'product'
    old=archive(directory,action=='restore')
    if action=='restore':
        check(inventory(directory)==base['files'],'incomplete rollback')
        proof=dict(version=base['version'],archive=base['archive'])
    else:
        build=load(run/'build.json')
        inp=load(run/'inputs.json')
        stage=run/'product'
        check(build['source']==sha(run/'inputs.json') and build['toolchain']==sha(here/'toolchain.json'),'build inputs')
        check(inp==inventory(here/'source'),'rebuild changed source')
        check(build['dist']==('w/tmf-strategy-web/dist' if engine else 'dashboard/dist'),'dist')
        check(digest(build['files'])==build['digest'] and inventory(stage/build['dist'])==build['files'],'dist digest')
        for k,h in {**inp,**{build['dist']+'/'+f:v for f,v in build['files'].items()}}.items():
            dst=p/k
            dst.parent.mkdir(exist_ok=True,parents=True)
            shutil.copyfile(stage/k,dst)
            check(sha(dst)==h,k)
        proof=(engine_release if engine else collector_release)(p,old,inp,build,base['version']+'-'+name)
    put(slot/'receipt.json',dict(action=action,proof=proof,baseline=sha(here/'baseline.json'),files=inventory(directory),
        created=datetime.datetime.now().astimezone().isoformat(),productionActivated=False,loginAuthorized=False))
    receipt=verify(slot)
    tmp=slot/'selected.json'
    put(tmp,dict(slot=name,receipt=sha(slot/'receipt.json'),offlineOnly=True))
    os.replace(tmp,here/'slots/CURRENT.json')
    print('VERIFIED_OFFLINE',name,action,len(receipt['files']),proof['version'],flush=True)
if __name__=='__main__':
    if len(sys.argv)!=3:raise SystemExit('release.py update|restore|verify RUN_ID')
    main(*sys.argv[1:])
