"""One exact local module URL migration, never arbitrary system YAML or code."""
import hashlib,json,shutil,tempfile,threading
from pathlib import Path
from fastapi import HTTPException
from yaml_management import FrontendModules
from native_management import descriptors
from risk_policy import classify

OLD='/hacsfiles/example-sidebar/sidebar-plugin.js'
NEW='/local/community/example-sidebar/sidebar-plugin-public.js'
BASE=f'# comments remain\nfrontend:\n  themes: !include_dir_merge_named themes\n  extra_module_url:\n    - "{OLD}" # keep\nother: !secret fixture\n'
def reject(code,fn,*args):
    try:fn(*args)
    except HTTPException as e:assert e.status_code==code,(e.status_code,e.detail);return
    raise AssertionError('Expected rejection')
def hash_data(value):return hashlib.sha256(json.dumps(value,sort_keys=True).encode()).hexdigest()
with tempfile.TemporaryDirectory() as work:
    root=Path(work);config=root/'configuration.yaml';config.write_text(BASE)
    directory=root/'www/community/example-sidebar';directory.mkdir(parents=True)
    asset=directory/'sidebar-plugin-public.js';asset.write_text('// existing synthetic JS\n')
    backupdir=root/'backup';backupdir.mkdir();audits=[];bad=False
    def backup(path):
        saved=backupdir/f'copy-{len(list(backupdir.iterdir()))}.yaml';shutil.copyfile(path,saved);return saved
    def check():return {'result':'invalid' if bad and NEW in config.read_text() else 'valid'}
    def replace(path,before,after):assert path.read_text()==before;path.write_text(after)
    m=FrontendModules(root=root,hash_data=hash_data,audit=lambda *a,**kw:(audits.append((a,kw)) or {'event_id':str(len(audits))}),backup=backup,check=check,
        protected=lambda _:True,package_protected=lambda _:True,inventory=lambda:None,scan=lambda:None,invalidate=lambda:None,lock=threading.RLock(),replace=replace)
    args={'old_url':OLD,'new_url':NEW}
    def plan(p=args):return m.execute_module('@module_plan',p,False,True)
    def apply(p,h,consent=True):return m.execute_module('@module_apply',{**p,'plan_hash':h,'confirm_third_party_code':consent},True,False)
    assert m.execute_module('@modules',{},False,True)['modules']==[{'url':OLD,'installed':False}]
    h=plan();assert h['third_party_code'] and h['restart_required'] and h['module_sha256']==hashlib.sha256(asset.read_bytes()).hexdigest()
    reject(409,apply,args,'0'*64);reject(403,apply,args,h['plan_hash'],False)
    reject(403,m.execute_module,'@module_apply',{**args,'plan_hash':h['plan_hash'],'confirm_third_party_code':True},False,False)
    reject(403,m.execute_module,'@module_apply',{**args,'plan_hash':h['plan_hash'],'confirm_third_party_code':True},True,True)
    reject(422,plan,{**args,'path':'secrets.yaml'});reject(422,plan,{**args,'new_url':'https://example.test/a.js'})
    reject(422,plan,{**args,'new_url':'/local/community/example-sidebar/../x.js'})
    reject(409,plan,{**args,'new_url':'/local/community/other/alt.js'})
    reject(404,plan,{**args,'new_url':'/local/community/example-sidebar/absent.js'})
    alias=directory/'alias.js';alias.symlink_to(asset);reject(403,plan,{**args,'new_url':'/local/community/example-sidebar/alias.js'});alias.unlink()
    original=directory/'sidebar-plugin.js';original.write_text('// original');reject(409,plan);original.unlink()
    asset.write_text('// changed code');reject(409,apply,args,h['plan_hash']);asset.write_text('// existing synthetic JS\n')
    config.write_text(BASE+'# changed\n');reject(409,apply,args,h['plan_hash']);config.write_text(BASE)
    bad=True;assert apply(args,plan()['plan_hash'])['rollback_verified'] and config.read_text()==BASE;bad=False
    assert apply(args,plan()['plan_hash'])['verified'] and config.read_text()==BASE.replace(OLD,NEW)
    assert m.inventory_modules()['modules']==[{'url':NEW,'installed':True}]
    assert all(p.read_text()==BASE for p in backupdir.iterdir())
    assert len(audits)==4
    for fixture in (BASE.replace('frontend:','frontend: &alias')+'extra: *alias\n', BASE+'frontend: {}\n',BASE.replace('    - "'+OLD+'"','    - "'+OLD+'"\n    - "'+OLD+'"')):
        config.write_text(fixture);reject(409,plan)
    config.write_text(BASE.replace('    - "'+OLD+'"','    - !secret module'))
    reject(409,plan)
    assert classify('integration',{'domain':'frontend_modules','command':'@module_apply','payload':args})[0]['group']=='security'
    row=next(i for i in descriptors('frontend_modules') if i['name']=='@module_apply')
    assert set(row['required_fields'])=={'old_url','new_url','plan_hash','confirm_third_party_code'},row
print('PASS: exact scoped local frontend-module migration, explicit code consent, stale hashes, backup, rollback and security classification')
