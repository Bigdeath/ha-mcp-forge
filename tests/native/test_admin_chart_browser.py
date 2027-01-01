"""Real Chromium regression: visible plot uses card width in the actual admin UI."""
import os
from pathlib import Path
from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parents[2]
CHROME = os.environ["FORGE_RENDERER_FIXTURE_CHROMIUM"]
SOURCE = ROOT / "custom_components/ha_mcp_forge/frontend/forge-admin.js"
VERSION = (ROOT / "VERSION").read_text().strip()
FIXTURE = """
(version) => {
 const panel=document.querySelector("ha-mcp-forge-admin");
 window.calls=[];
 const status={ready:true,external_enabled:true,installation:"native",
   external_configured:true,server_id:"fixture",version,time_zone:"Europe/Berlin"};
 panel.hass={user:{id:"fixture",is_admin:true},locale:{language:"de-DE"},
 callWS:async msg=>{
  window.calls.push(msg);
  if(msg.type.endsWith("_status"))return status;
  if(msg.type.endsWith("_risk_count"))return 0;
  if(msg.type.endsWith("_clients"))return [];
  if(msg.type.endsWith("_metrics")){
   const period=msg.period,step={minute:60,hour:3600,day:86400,week:604800,month:2592000}[period],end=1767193200;
   const stamps=Array.from({length:period==="month"?12:60},(_,i)=>end-((period==="month"?12:60)-1-i)*step);
   return {period,bucket_stamps:stamps,series:stamps.map((stamp,i)=>({stamp,count:(i*17)%19})),
    total:{count:564,estimated_input:48500,estimated_output:84100,failures:4},rates:{minute:4,hour:128,day:230,week:480,month:564}};
  }
  return {};
 }};
}
"""
GEOMETRY = """e=>{
 const rect=e.getBoundingClientRect(),line=e.querySelector(".chart-grid"),a=new DOMPoint(Number(line.getAttribute("x1")),0).matrixTransform(e.getScreenCTM()),b=new DOMPoint(Number(line.getAttribute("x2")),0).matrixTransform(e.getScreenCTM());
 const labels=[...e.querySelectorAll(".chart-time")].map(x=>{const r=x.getBoundingClientRect();return [r.left,r.right]});
 return {width:rect.width,height:rect.height,plot:b.x-a.x,font:parseFloat(getComputedStyle(e.querySelector("text")).fontSize)*e.getScreenCTM().a,labels,viewWidth:e.viewBox.baseVal.width};
}"""
with sync_playwright() as pw:
    browser = pw.chromium.launch(executable_path=CHROME, headless=True,
        chromium_sandbox=True, args=["--disable-dev-shm-usage","--disable-background-networking","--no-proxy-server"])
    try:
        page=browser.new_page(viewport={"width":1626,"height":950},timezone_id="Europe/Berlin")
        errors=[]
        page.on("pageerror",lambda e: errors.append(str(e)))
        page.set_content("""<!doctype html><body style="margin:0;--primary-text-color:#eee;--primary-background-color:#121212;--card-background-color:#202020;--divider-color:#3a3a3a;--secondary-text-color:#c1c1c1;--primary-color:#00a4cc;--text-primary-color:#fff"><div id="frame"><ha-mcp-forge-admin></ha-mcp-forge-admin></div></body>""")
        page.add_script_tag(path=str(SOURCE))
        page.evaluate(FIXTURE,VERSION)
        svg=page.locator("ha-mcp-forge-admin .chart-card svg")
        svg.wait_for()
        def verify(min_ticks):
            page.wait_for_function("""()=>{const e=document.querySelector("ha-mcp-forge-admin").shadowRoot.querySelector(".chart-card svg");return e&&Math.abs(e.getBoundingClientRect().width-e.viewBox.baseVal.width)<2}""")
            g=svg.evaluate(GEOMETRY)
            assert g["plot"]/g["width"]>.79,g
            assert g["font"]>=12.5 and g["height"]>=190,g
            assert len(g["labels"])>=min_ticks,g
            assert all(b[0]>=a[1]+2 for a,b in zip(g["labels"],g["labels"][1:])),g
            assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth+1"),g
        verify(7)
        dest=os.environ.get("FORGE_CHART_SCREENSHOTS")
        if dest: page.locator(".chart-card").screenshot(path=str(Path(dest)/"zeitverlauf-desktop.png"))
        # Simulate the HA sidebar occupying width, independently of viewport.
        page.locator("#frame").evaluate("e=>e.style.width='810px'")
        verify(5)
        page.locator("#frame").evaluate("e=>e.style.width=''")
        page.set_viewport_size({"width":390,"height":844})
        verify(2)
        if dest: page.locator(".chart-card").screenshot(path=str(Path(dest)/"zeitverlauf-mobil.png"))
        for lang in ("de-DE","en-US"):
            page.evaluate("lang=>{const p=document.querySelector('ha-mcp-forge-admin');p.hass={...p._hass,locale:{language:lang}}}",lang)
            for period in ("minute","hour","day","week","month"):
                page.locator(".chart-card select").select_option(period)
                page.wait_for_function("period=>{const p=document.querySelector('ha-mcp-forge-admin');return !p.pending&&p.data?.period===period}",arg=period)
                verify(2)
                page.set_viewport_size({"width":1626,"height":950})
                verify(7 if period not in ("hour","month") else 6)
                page.set_viewport_size({"width":390,"height":844})
                verify(2)
        assert not errors,errors
    finally:
        browser.close()
print("PASS: real Chromium chart geometry, font size, time ticks, desktop/sidebar/mobile and all five periods in DE/EN")
