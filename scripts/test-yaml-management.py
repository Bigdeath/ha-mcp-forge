"""Active HA include directory creation/deletion and rollback; isolated files."""
import tempfile,hashlib,json,shutil,threading
from pathlib import Path
from fastapi import HTTPException
from yaml_management import Files

def reject(code,fn,*args):
    try:fn(*args)
    except HTTPException as e:assert e.status_code==code,(e.status_code,e.detail);return
    raise AssertionError('Expected rejection')

def digest(value):return hashlib.sha256(json.dumps(value,sort_keys=True).encode()).hexdigest()
with tempfile.TemporaryDirectory() as tmp:
    root=Path(tmp);(root/'packages').mkdir();(root/'automation').mkdir();(root/'unused').mkdir();(root/'custom_components').mkdir();(root/'configuration.yaml').write_text('homeassistant:\n  packages: !include_dir_named packages\nautomation: !include_dir_merge_list automation\nscript: !include_dir_merge_named custom_components\n')
    backups=root/'backup';backups.mkdir()
    def backup(path):
        saved=backups/path.name;shutil.copyfile(path,saved);return saved
    def check():
        for p in (root/'packages').glob('*.yaml'):
            if 'invalid-fixture' in p.read_text():return {'result':'invalid'}
        return {'result':'valid'}
    def inventory():return ([(x.relative_to(root).as_posix(),x,x.stat().st_size) for x in root.glob('*.yaml')],[])
    m=Files(root=root,hash_data=digest,audit=lambda *a,**kw:{'event_id':'fixture'},backup=backup,check=check,protected=lambda text:'shell_command' in text,package_protected=lambda text:'http:' in text,inventory=inventory,scan=lambda p,s:(p.read_text().count(s),''),invalidate=lambda:None,lock=threading.RLock(),replace=lambda path,before,after:path.write_text(after))
    def plan(p):return m.execute('@file_plan',p,False,True)['plan_hash']
    def apply(p,h):return m.execute('@file_apply',{**p,'plan_hash':h},True,False)
    assert {x['directory'] for x in m.execute('@file_locations',{},False,True)['locations']}=={'packages','automation'}
    p={'action':'create','path':'packages/test.yaml','yaml':'automation: []\n'};h=plan(p)
    reject(409,apply,p,'0'*64)
    reject(403,m.execute,'@file_apply',{**p,'plan_hash':h},False,False)
    assert apply(p,h)['verified'] and (root/'packages/test.yaml').read_text()==p['yaml']
    update={**p,'action':'update','yaml':'script: {}\n'};assert apply(update,plan(update))['verified'] and (root/'packages/test.yaml').read_text()==update['yaml']
    rollback={**update,'yaml':'automation: [invalid-fixture]\n'};assert apply(rollback,plan(rollback))['rollback_verified'] and (root/'packages/test.yaml').read_text()==update['yaml']
    reject(409,plan,p)
    reject(409,plan,{**p,'path':'unused/notincluded.yaml'})
    reject(422,plan,{**p,'path':'packages/../secrets.yaml'})
    reject(403,plan,{**p,'path':'packages/protected.yaml','yaml':'automation: [shell_command]\n'})
    reject(403,plan,{**p,'path':'packages/badsection.yaml','yaml':'http: {}\n'})
    reject(422,plan,{**p,'path':'automation/notsequence.yaml','yaml':'automation: []\n'})
    p={'action':'create','path':'packages/invalid.yaml','yaml':'automation: [invalid-fixture]\n'};r=apply(p,plan(p));assert r['rollback_verified'] and not (root/'packages/invalid.yaml').exists()
    p={'action':'delete','path':'packages/test.yaml'};h=plan(p);(root/'references.yaml').write_text('path: packages/test.yaml\n');reject(409,apply,p,h);(root/'references.yaml').unlink()
    assert apply(p,plan(p))['verified'] and not (root/'packages/test.yaml').exists() and (backups/'test.yaml').read_text()=='script: {}\n'
    (root/'packages/symlink.yaml').symlink_to(root/'configuration.yaml');reject(403,plan,{'action':'delete','path':'packages/symlink.yaml'})
    p={'action':'create','path':'packages/stale.yaml','yaml':'automation: []\n'};h=plan(p);(root/'configuration.yaml').write_text((root/'configuration.yaml').read_text()+'# changed\n');reject(409,apply,p,h)
    (root/'dashboards').mkdir()
    config=root/'configuration.yaml';initial=config.read_text()
    config.write_text(initial+'lovelace:\n  dashboards:\n    demo-test:\n      mode: yaml\n      filename: dashboards/demo.yaml\n')
    d={'action':'create','path':'dashboards/demo.yaml','yaml':'views: [{cards: [{type: button, tap_action: {action: toggle}}]}]\n'}
    assert apply(d,plan(d))['verified']
    reject(409,plan,{'action':'delete','path':'dashboards/demo.yaml'})
    for invalid in ('views: !include secrets.yaml','views: &a [*a]','views: [{x: 1, x: 2}]'):
        reject(422,plan,{**d,'action':'update','yaml':invalid})
    reject(409,plan,{**d,'path':'dashboards/other.yaml'})
    config.write_text(config.read_text().replace('dashboards/demo.yaml','packages/demo.yaml'))
    reject(409,m.execute,'@file_locations',{},False,True)
print('PASS: actual include discovery, no-clobber creation, validated rollback, backup-bound deletion, include references, alias rejection and stale plans')
