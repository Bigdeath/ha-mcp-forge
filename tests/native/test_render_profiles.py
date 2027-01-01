"""Local profile grants, one-shot consent and exact render projection regressions."""
import tempfile,sys
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[2]))
from api import render_profiles as p
from api.risk_policy import RiskPolicy
from api.image_reads import ImageReadError
from api.image_access import approved_render_templates
from fastapi import HTTPException
profile='a'*32;other='b'*32
with tempfile.TemporaryDirectory() as temp:
    root=Path(temp);backup=root/'backups';backup.mkdir()
    assert p.rule(root,profile,'dash','room')['mode']=='block'
    p.set_rule(root,profile,'dash',None,'allow',True)
    assert p.rule(root,profile,'dash','room')['mode']=='allow'
    assert p.rule(root,other,'dash','room')['mode']=='block'
    p.set_rule(root,profile,'dash','room','block',True)
    assert p.rule(root,profile,'dash','room')['mode']=='block' and not p.rule(root,profile,'dash','room')['sidebar']
    p.set_rule(root,profile,'dash','room','confirm',False)
    r=p.rule(root,profile,'dash','room')
    risk=RiskPolicy(backup);risk.render_profile_policy=lambda changes:p.approvals_mode(root,changes)
    changes=[{'group':'security','kind':'dashboard_profile_render','profile_id':profile,'dashboard':'dash','view':'room','policy_revision':r['revision'],'include_sidebar':False}]
    body={'profile_id':profile,'dashboard':'dash','view':'room','width':1920};req='a'*32
    approval=risk.check('test','actor-a',req,'image_read',body,changes)
    assert approval['state']=='pending'
    assert risk.check('test','actor-b',req,'image_read',body,changes)['state']=='conflict'
    assert not risk.claim('test','actor-a',req,'image_read',body,changes)
    risk.decide(approval['id'],True)
    assert not risk.claim('test','actor-b',req,'image_read',body,changes)
    assert not risk.claim('test','actor-a',req,'image_read',{**body,'width':1280},changes)
    assert risk.claim('test','actor-a',req,'image_read',body,changes)
    assert not risk.claim('test','actor-a',req,'image_read',body,changes)
    risk.record_outcome(approval['id'],'confirmed')
    pending=risk.check('test','actor-a','b'*32,'image_read',body,changes);assert pending['state']=='pending'
    p.set_rule(root,profile,'dash','room','block',False)
    try:risk.decide(pending['id'],True)
    except ValueError:pass
    else:raise AssertionError('Revoked profile consent accepted')
    assert not risk.claim('test','actor-a','b'*32,'image_read',body,changes)
    doc={'views':[{'path':'room','visible':[{'user':profile}],'cards':[{'content':'{{ states("sensor.room") }}'}]},{'path':'private','visible':[{'user':other}],'cards':[{'content':'{{ states("sensor.private") }}'}]}]}
    assert p.project_dashboard(doc,None,profile)['views']==[doc['views'][0]]
    assert p.project_dashboard({'views':[{'path':'room'},{'path':'other'}]},None,profile,lambda path:path=='room')['views']==[{'path':'room'}]
    try:p.project_dashboard(doc,'private',profile)
    except ImageReadError as exc:assert exc.status==403
    else:raise AssertionError('Hidden profile view served')
print('PASS: default blocked, inheritance, exact overrides, single-use scoped consent, cross-actor denial, revocation and selected user projection')
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[2]/"host-extension"))
from dashboard_renderer import _allowed_http_read
origin="http://127.0.0.1"
assert _allowed_http_read(origin+"/dash/room",origin,"dash")
assert _allowed_http_read(origin+"/api/map_tiles/raster/1/1/1.png",origin,"dash")
assert not _allowed_http_read(origin+"/api/webhook/test",origin,"dash")
assert not _allowed_http_read(origin+"/api/hassio/ingress/token",origin,"dash")
assert not _allowed_http_read(origin+"/local/%2e%2e/api/webhook/test",origin,"dash")
assert not _allowed_http_read("http://192.0.2.1/api/map_tiles/tilejson.json",origin,"dash")
print("PASS: browser cannot send same-origin GET webhooks or arbitrary ingress requests")
