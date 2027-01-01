"""Real browser: HA disconnect/reconnect, stale reads and unsaved draft isolation."""
import os
from pathlib import Path
from playwright.sync_api import sync_playwright

ROOT=Path(__file__).resolve().parents[2]
SOURCE=ROOT/'custom_components/ha_mcp_forge/frontend/forge-admin.js'
CHROME=os.environ['FORGE_RENDERER_FIXTURE_CHROMIUM']
FIXTURE=r'''() => {
 const p=document.querySelector('ha-mcp-forge-admin');
 const user={id:'fixture',is_admin:true},locale={language:'de-DE'};
 window.calls=[];window.held=[];
 const base={ready:true,installation:'native',external_enabled:false,external_configured:true,server_id:'fixture'};
 window.makeHass=(version,connected=true,hold=false)=>({user,locale,connected,connection:{connected},callWS:async msg=>{
  const name=msg.type.split('native_')[1];calls.push({version,name});
  if(hold&&['status','risk_count'].includes(name))return new Promise(resolve=>held.push(()=>resolve(name==='status'?{...base,version}:99)));
  if(name==='status')return {...base,version};if(name==='risk_count')return version==='new'?3:1;
  if(name==='clients'||name==='accesses')return [];
  if(name==='metrics')return {period:'minute',total:{count:1,failures:0},rates:{minute:1},series:[]};
  if(name==='risk')return {groups:{},pending:[]};return {};
 }});
 p.hass=makeHass('old');
}'''
with sync_playwright() as pw:
    browser=pw.chromium.launch(executable_path=CHROME,headless=True,chromium_sandbox=True,args=['--disable-dev-shm-usage','--disable-background-networking','--no-proxy-server'])
    try:
        page=browser.new_page();errors=[];page.on('pageerror',lambda e:errors.append(str(e)))
        page.set_content('<!doctype html><ha-mcp-forge-admin></ha-mcp-forge-admin>')
        page.add_script_tag(path=str(SOURCE));page.evaluate(FIXTURE)
        panel=page.locator('ha-mcp-forge-admin')
        page.wait_for_function("document.querySelector('ha-mcp-forge-admin').status?.version==='old'")
        # A transport change leaves old reads unresolved. A reconnect must not
        # wait for them or apply their stale data after the new connection wins.
        page.evaluate("""()=>{const p=document.querySelector('ha-mcp-forge-admin');p.hass=makeHass('stale',true,true)}""")
        page.wait_for_function('window.held.length>=2')
        page.evaluate("""()=>{const p=document.querySelector('ha-mcp-forge-admin');p.hass={...p._hass,connected:false};window.offlineCount=calls.length}""")
        panel.locator('.connection-banner').wait_for()
        page.wait_for_timeout(1200)
        assert page.evaluate('calls.length===offlineCount')
        page.evaluate("document.querySelector('ha-mcp-forge-admin').hass=makeHass('new')")
        page.wait_for_function("const p=document.querySelector('ha-mcp-forge-admin');p.status?.version==='new'&&!p.pending&&!p.loadFailed")
        panel.locator('.connection-banner').wait_for(state='detached')
        page.wait_for_function("document.querySelector('ha-mcp-forge-admin').approvalBadge.textContent==='3'")
        page.evaluate('held.splice(0).forEach(f=>f())');page.wait_for_timeout(100)
        assert page.evaluate("document.querySelector('ha-mcp-forge-admin').status.version==='new'&&document.querySelector('ha-mcp-forge-admin').approvalBadge.textContent==='3'")
        # The reconnection must not automatically discard a local unsaved draft.
        page.evaluate("""()=>{const p=document.querySelector('ha-mcp-forge-admin');p.formDirty=true;p.hass={...p._hass,connected:false};p.hass=makeHass('draft-recovered')}""")
        assert page.evaluate("document.querySelector('ha-mcp-forge-admin').formDirty&&document.querySelector('ha-mcp-forge-admin').status.version==='new'")
        page.evaluate("""()=>{const p=document.querySelector('ha-mcp-forge-admin');p.formDirty=false;p.retryAt=0;p.resumeReads()}""")
        page.wait_for_function("document.querySelector('ha-mcp-forge-admin').status?.version==='draft-recovered'")
        # A never-settling badge read has its own bounded timeout and cannot
        # permanently prevent refresh. No production write is issued or retried.
        page.evaluate("""()=>{const p=document.querySelector('ha-mcp-forge-admin');p.approvalReadTimeout=50;const old=p._hass.callWS;p._hass.callWS=msg=>msg.type.endsWith('_risk_count')?new Promise(()=>{}):old(msg);p.refreshApprovalCount()}""")
        page.wait_for_function("!document.querySelector('ha-mcp-forge-admin').approvalCountBusy")
        assert page.evaluate("calls.every(c=>['status','risk_count','clients','accesses','metrics','risk'].includes(c.name))")
        assert not errors,errors
    finally:browser.close()
print('PASS: real Chromium disconnected/reconnected HA transport, stale results and badge timeout; local drafts preserved')
