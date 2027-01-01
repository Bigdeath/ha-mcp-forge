const {JSDOM}=require("jsdom");
const fs=require("fs"),path=require("path"),assert=require("assert");
const w=new JSDOM("<!doctype html><body></body>",{runScripts:"outside-only",url:"https://test.invalid"}).window;
w.confirm=()=>{throw Error("Browser confirm is unavailable")};
w.eval(fs.readFileSync(path.join(__dirname,"../../custom_components/ha_mcp_forge/frontend/forge-admin.js"),"utf8"));
let enabled=false,mode="confirm",restartAfter=false,approved=false,configured=false,removed=false,revoked=false,journalReviewed=false,additionalRedirects=[],imagePolicy={entities:[],dashboards:[],screenshots:[],assets:[]},clientProfile={label:"",read_only:false};
const calls=[];
let notice=null,lanState=null;
const status=()=>({tool_contract_notice:notice,ready:true,external_enabled:enabled,installation:"native",external_configured:true,server_id:"test-server",version:"4.4.38",mcp_url:"https://test.invalid/api/ha_mcp_forge/mcp",local_mcp_url:"http://127.0.0.1:8485/mcp",local_mcp_port:8485,lan_settings:lanState,lan_mcp_url:lanState?"http://"+lanState.address+":"+lanState.port+"/mcp":null});
const metric={total:{count:21,estimated_input:100,estimated_output:200,duration_sum:840,failures:1},rates:{second:1,minute:12,hour:21,day:21,month:21},series:[{stamp:Math.floor(Date.now()/60000)*60,count:21}],recent:[{id:30,ts_ms:Date.now(),client:"abcd123456789abcdef0",method:"tools/call",tool:"ha_service",operation:"light / turn_on",access:"write",result:"ok",duration_ms:4,estimated_input:8,estimated_output:9,targets:["light.kitchen","<img src=x onerror=alert(1)>"]},{id:29,ts_ms:Date.now()-1,client:"abcd123456789abcdef0",method:"tools/call",tool:"ha_service",operation:"todo / update_item",access:"write",result:"ok",duration_ms:4,estimated_input:8,estimated_output:9,targets:["todo.test"],audit_ref:"test-ref"}]};
const hass={user:{id:"admin",is_admin:true},locale:{language:"de-DE"},callWS:async msg=>{
 calls.push(msg);
 switch(msg.type){
  case "ha_mcp_forge/native_status":return status();
  case "ha_mcp_forge/native_lan_configure":assert.equal(msg.confirm,true);assert.equal(msg.address,"192.168.1.20");assert.equal(msg.network,"192.168.1.40/32");assert.equal(msg.port,8495);lanState={address:msg.address,network:msg.network,port:msg.port};return status();
  case "ha_mcp_forge/native_tool_contract_acknowledge":assert.equal(msg.notice_id,"e".repeat(64));notice=null;return {acknowledged:true};
  case "ha_mcp_forge/native_activity_audit":assert.equal(msg.ref,"test-ref");return {event_id:"test-ref",audit_details:{service_data:{description:"Tatsächlich geschrieben: <img src=x onerror=alert(1)>",item:"fixture"}}};
  case "ha_mcp_forge/native_metrics":return metric;
  case "ha_mcp_forge/native_oauth_redirects":return {redirects:[...additionalRedirects]};
  case "ha_mcp_forge/native_oauth_redirect_change":assert.equal(msg.confirm,true);if(msg.add)additionalRedirects.push(msg.uri);else additionalRedirects=additionalRedirects.filter(x=>x!==msg.uri);return {redirects:[...additionalRedirects]};
  case "ha_mcp_forge/native_journal_snapshot":return {total:journalReviewed?0:1,items:journalReviewed?[]:[{journal_id:"f".repeat(64),status:"uncertain",created_at:"2026-12-20T18:37:23Z",action:"service",evidence:{upstream_status:502},audit:{event_id:"test-ref",operation:"Switch.GetConfig",target:"shelly.command",device:"Gang-Leiste",channel:2,status:"failed"}}]};
  case "ha_mcp_forge/native_journal_review":assert.equal(msg.confirm,true);assert.equal(msg.key,"f".repeat(64));journalReviewed=true;return {outcome:"reviewed",replay_blocked:true};
  case "ha_mcp_forge/native_activity_page":{
   const older={...metric.recent[0],id:1,targets:["sensor.older"]};const all=[...metric.recent,...Array.from({length:9},(_,i)=>({...older,id:28-i,targets:["sensor.fixture_"+i]})),older].filter(v=>(!msg.client||v.client===msg.client)&&(msg.access==="all"||v.access===msg.access)&&(!msg.query||v.targets.join(" ").includes(msg.query)));const rows=all.filter(v=>msg.before_id==null||v.id<msg.before_id);const items=rows.slice(0,msg.limit);return {items,total_matching:all.length,clients:["abcd123456789abcdef0"],next_before_id:rows.length>msg.limit?items.at(-1).id:null};}
  case "ha_mcp_forge/native_external":enabled=msg.enabled;return status();
  case "ha_mcp_forge/native_clients":return [{client:"abcd123456789abcdef0",provider:"chatgpt.com",access_grants:revoked?0:1,...clientProfile},...(!removed?[{client:"deadbeef123456789abc",provider:"old.example",access_grants:0,refresh_grants:0}]:[])];
  case "ha_mcp_forge/native_remove_client":assert.equal(msg.confirm,true);assert.equal(msg.client,"deadbeef123456789abc");removed=true;return {removed:true};
  case "ha_mcp_forge/native_client_profile":assert.equal(msg.client,"abcd123456789abcdef0");clientProfile={label:msg.label,read_only:msg.read_only,entities:msg.entities||[]};return clientProfile;
  case "ha_mcp_forge/native_risk_import":assert.equal(msg.confirm,true);assert.equal(msg.expected.updates,mode);mode=msg.profile.groups.updates;return {};
  case "ha_mcp_forge/native_revoke_client":assert.equal(msg.confirm,true);revoked=true;return {revoked_grants:1};
  case "ha_mcp_forge/native_accesses":return [{id:"1".repeat(20),label:"ChatGPT",kind:"oauth",provider:"chatgpt",enabled:true,read_only:false,connected:true},{id:"2".repeat(20),label:"Local",default_label:"local",kind:"local",provider:"custom",enabled:true,read_only:true,connected:false}];
       case "ha_mcp_forge/native_access_secret":return {secret:"fixture-only-secret"};
       case "ha_mcp_forge/native_oauth_password":return {oauth_password:"test-only-secret"};
  case "ha_mcp_forge/native_risk":return {restart_after_update:restartAfter,groups:{restart:"confirm",host_restart:"confirm",service_restart:"confirm",updates:mode,installations:"confirm",destructive:"confirm",security:"confirm"},pending:[{id:"a".repeat(64),state:approved?"approved":"pending",expires:Date.now()/1000+300,changes:[{group:"updates",kind:"firmware_install",firmware_versions:[{entity_id:"update.shelly",version:"2.2.2"}]}]}]};
  case "ha_mcp_forge/native_risk_count":return approved?0:1;
  case "ha_mcp_forge/native_risk_archive_page":return {items:[{id:"b".repeat(64),state:"consumed",decision:"approved",created:Date.now()/1000-60,outcome:"confirmed",change_count:1,target_count:84,changes:[{group:"destructive",kind:"native_object_restore",object_name:"Fixture restored automation"}]}],offset:0,total:1,next_offset:null,clients:[],retention_days:30};
  case "ha_mcp_forge/native_risk_archive_detail":assert.equal(msg.ident,"b".repeat(64));return {id:msg.ident,state:"consumed",outcome:"confirmed",changes:[{group:"destructive",kind:"native_object_restore",object_name:"Fixture restored automation",backup_id:"fixture-version",targets:Array.from({length:84},(_,i)=>"sensor.old_"+i)}]};
  case "ha_mcp_forge/native_risk_archive":return {items:[{id:"b".repeat(64),state:"consumed",decision:"approved",created:Date.now()/1000-60,decided_at:Date.now()/1000-40,used_at:Date.now()/1000-20,outcome:"confirmed",changes:[{group:"destructive",kind:"native_object_restore",object_name:"Fixture restored automation",location:"automation",backup_id:"fixture-version"}]}],next_before:null,retention_days:30};
  case "ha_mcp_forge/native_risk_set":mode=msg.mode;return {};
  case "ha_mcp_forge/native_restart_after_update_set":restartAfter=msg.enabled;return {};
  case "ha_mcp_forge/native_risk_decide":assert.equal(msg.plan,"a".repeat(64));approved=msg.approve;return {};
  case "ha_mcp_forge/native_images":return {policy:imagePolicy,entities:[{entity_id:"camera.fixture",name:"Fixture camera"}],dashboards:[{url_path:"default",title:""}]};
  case "ha_mcp_forge/native_image_change":assert.equal(msg.confirm,true);imagePolicy[msg.category]=msg.enabled?[...new Set([...imagePolicy[msg.category],msg.target])]:imagePolicy[msg.category].filter(x=>x!==msg.target);return imagePolicy;
  case "ha_mcp_forge/native_services":return {connections:{nodered:{configured:false},matter_hub:{configured,url:configured?"http://hub.local:8482":"",authentication:configured}},supervisor_candidates:[]};
  case "ha_mcp_forge/native_service_configure":assert.equal(msg.name,"matter_hub");assert.equal(msg.fields.username,"custom");assert.equal(msg.fields.password,"fixture-pass");assert(!Object.hasOwn(msg.fields,"confirm_binding"));configured=true;return {};
  default:throw Error("unexpected command "+msg.type)
 }}};
const panel=w.document.createElement("ha-mcp-forge-admin");panel.hass=hass;w.document.body.append(panel);
const text=()=>panel.shadowRoot.textContent;
const button=label=>Array.from(panel.shadowRoot.querySelectorAll("button")).find(x=>x.textContent===label||(label==="Freigaben"&&x.dataset.tab==="approvals"));
const wait=async(fn)=>{for(let i=0;i<100;i++){if(fn())return;await new Promise(r=>setTimeout(r,10));}throw Error("Expected content absent: "+text());};
(async()=>{
 // A response containing a credential belongs only to its original connection.
 const credentialPanel=w.document.createElement("ha-mcp-forge-admin");
 let finishCredential;
 let fake={user:{is_admin:true},callWS:()=>new Promise(resolve=>{finishCredential=resolve})};
 credentialPanel._hass=fake;credentialPanel.haOnline=true;
 let pendingCredential=credentialPanel.ws("access_secret",{client:"fixture",reveal:true});
 credentialPanel.connectionEpoch++;finishCredential({secret:"fixture-only"});
 await assert.rejects(pendingCredential,/Credential request expired/);
 pendingCredential=credentialPanel.ws("access_secret",{client:"fixture",reveal:true});
 finishCredential({secret:"fixture-only"});assert.equal((await pendingCredential).secret,"fixture-only");
 pendingCredential=credentialPanel.ws("status");credentialPanel.connectionEpoch++;
 finishCredential(42);assert.equal(await pendingCredential,42);

 await wait(()=>text().includes("Anfragen gesamt"));
 assert(text().includes("Externer Zugriff gesperrt")&&text().includes("Anfragen in diesem Zeitraum"));
 assert(!text().includes("GitHub-CI")&&panel.shadowRoot.querySelector("svg"));const reload=panel.shadowRoot.querySelector(".reload-icon");assert(reload.title.includes("kein Softwareupdate"));reload.click();await wait(()=>panel.shadowRoot.querySelector(".toast")?.textContent.includes("Daten neu geladen"));
 assert(!panel.shadowRoot.querySelector(".tool-update"));
 notice={id:"e".repeat(64),from_release:"4.4.76",to_release:"4.4.77",from_contract:"4.0.0",to_contract:"4.1.0",added:["ha_fixture_new"],removed:[],changed:["ha_read_batch"]};
 await panel.load(true);assert(panel.shadowRoot.querySelector(".tool-update").textContent.includes("1 neu · 0 entfernt · 1 geändert"));
 button("Anleitung öffnen").click();await wait(()=>text().includes("KI-Assistenten verbinden")&&text().includes("MCP-Werkzeuge aktualisieren"));
 button("Werkzeuge aktualisiert").click();await wait(()=>!panel.shadowRoot.querySelector(".tool-update"));
 button("Übersicht").click();await wait(()=>text().includes("Anfragen gesamt"));
 const tokenHelp=panel.shadowRoot.querySelector('[aria-label="Information zu Geschätzte Eingabetokens"]');assert(tokenHelp);assert(panel.shadowRoot.querySelector('[aria-label="Information zu Geschätzte Ausgabetokens"]'));tokenHelp.click();assert(panel.shadowRoot.querySelector(".info-popover")&&text().includes("ein Token je vier Bytes"));assert.equal(panel.shadowRoot.querySelector("[data-overview-key=totals]").children.length,4);assert(!panel.shadowRoot.querySelector(".approval-badge").hidden);tokenHelp.click();assert(!panel.shadowRoot.querySelector(".info-popover"));button("Zugriff freigeben").click();await wait(()=>panel.shadowRoot.querySelector("[role=dialog]"));button("Bestätigen").click();await wait(()=>text().includes("Externer Zugriff freigegeben"));
 button("Aktivitäten").click();await wait(()=>text().includes("light.kitchen"));assert(!panel.shadowRoot.querySelector("img"));let exp=panel.shadowRoot.querySelector("[aria-label=\"Details öffnen\"]");exp.click();await wait(()=>text().includes("Kein zusätzlicher Änderungsnachweis"));assert(text().includes("Geschätzte Eingabetokens"));let inline=panel.shadowRoot.querySelector(".activity-detail-row");assert(inline&&inline.previousElementSibling.querySelector("[aria-expanded=true]"));panel.shadowRoot.querySelector("[aria-label=\"Details schließen\"]").click();assert(!panel.shadowRoot.querySelector(".activity-detail-row"));
 panel.shadowRoot.querySelectorAll("[aria-label=\"Details öffnen\"]")[1].click();await wait(()=>panel.shadowRoot.querySelector(".activity-detail-row")?.textContent.includes("Tatsächlich geschrieben"));assert(panel.shadowRoot.querySelector(".activity-detail-row").previousElementSibling.textContent.includes("todo.test"));assert(!panel.shadowRoot.querySelector("img"));
 const pageSize=panel.shadowRoot.querySelector(".page-size select");pageSize.value="10";pageSize.dispatchEvent(new w.Event("change"));await wait(()=>text().includes("Seite 1 von 2"));button("Weiter").click();await wait(()=>text().includes("sensor.older"));button("Zurück").click();await wait(()=>!text().includes("sensor.older"));
 const journal=panel.shadowRoot.querySelector("details");journal.open=true;journal.dispatchEvent(new w.Event("toggle"));await wait(()=>button("Als geprüft markieren"));
 assert(text().includes("Ergebnis nicht bestätigt")&&!text().includes("f".repeat(64)));assert(text().includes("Ausgangskonfiguration lesen")&&text().includes("Gang-Leiste")&&text().includes("Ausgang 2"));
 button("Als geprüft markieren").click();await wait(()=>panel.shadowRoot.querySelector("[role=dialog]"));button("Abbrechen").click();assert(!journalReviewed);
 button("Als geprüft markieren").click();await wait(()=>panel.shadowRoot.querySelector("[role=dialog]"));button("Bestätigen").click();await wait(()=>journalReviewed&&text().includes("Keine ungeklärten Änderungen"));
 button("Freigaben").click();await wait(()=>text().includes("Firmware installieren"));
 const archive=[...panel.shadowRoot.querySelectorAll("details")].find(d=>d.querySelector("summary")?.textContent==="Freigabearchiv");assert(archive);archive.open=true;archive.dispatchEvent(new w.Event("toggle"));await wait(()=>archive.textContent.includes("Fixture restored automation"));assert(archive.textContent.includes("Erfolgreich ausgeführt")&&archive.textContent.includes("Betroffene Ziele: 84")&&!archive.textContent.includes("fixture-version"));archive.querySelector(".archive-summary button").click();await wait(()=>archive.textContent.includes("fixture-version"));assert(!archive.querySelector(".archive-targets").open&&archive.querySelectorAll(".archive-pager").length===2);

 assert(text().includes("update.shelly → 2.2.2"));
 button("Freigeben").click();await wait(()=>approved);await wait(()=>text().includes("Freigegeben"));
 button("Einrichtung").click();await wait(()=>text().includes("KI-Assistenten verbinden"));assert(text().includes("Version: 4.4.38")&&text().includes("MCP-Verbindungsadresse"));assert(text().includes("OAuth-Anmeldepasswort"));
 const route=[...panel.shadowRoot.querySelectorAll("select")].find(x=>x.parentElement.textContent.includes("Wo läuft dein KI-Assistent?"));assert(route);route.value="lan";route.dispatchEvent(new w.Event("change"));await wait(()=>text().includes("IP-Adresse von Home Assistant"));assert.equal(panel.shadowRoot.querySelectorAll(".access-entry").length,2);assert(!panel.shadowRoot.querySelector(".identity-row input[value^=\"https://\"]"));
 const lform=panel.shadowRoot.querySelector("input[name=forge-lan-address]").closest("form");lform.querySelector("input[name=forge-lan-address]").value="192.168.1.20";const peer=lform.querySelector("input[name=forge-lan-peer]");assert(!peer.disabled&&lform.querySelector("input[name=forge-lan-network]").disabled);peer.value="192.168.1.40";lform.dispatchEvent(new w.Event("submit",{bubbles:true,cancelable:true}));await wait(()=>panel.shadowRoot.querySelector("[role=dialog]"));button("Bestätigen").click();await wait(()=>lanState&&text().includes("LAN-Adresse verfügbar"));assert([...panel.shadowRoot.querySelectorAll("input")].some(x=>x.value==="http://192.168.1.20:8495/mcp"));
 button("Einstellungen").click();await wait(()=>text().includes("Daten löschen, migrieren"));assert(![...panel.shadowRoot.querySelectorAll("input")].some(x=>x.value.startsWith("https://test.invalid/api/")));assert.equal(panel.shadowRoot.querySelectorAll("input[type=radio]").length,23);const allow=panel.shadowRoot.querySelector("input[name=forge-policy-updates][value=allow]");allow.click();await wait(()=>panel.shadowRoot.querySelector("[role=dialog]"));button("Bestätigen").click();await wait(()=>mode==="allow");assert(!text().includes("Ausstehende Freigaben"));
 // Both changes to the separate update-restart preference use the same
 // pre-write dialog as the other policy settings. Cancel cannot mutate.
 const restartRadio=mode=>panel.shadowRoot.querySelector('input[name=forge-policy-restart-after-update][value='+mode+']');
 const restartWrites=()=>calls.filter(x=>x.type.endsWith("native_restart_after_update_set")).length;
 assert(restartRadio("block").checked);
 for(const [choice,old,enabled] of [["allow","block",true],["block","allow",false]]){
   const before=restartWrites();
   restartRadio(choice).click();await wait(()=>panel.shadowRoot.querySelector(".confirm-overlay"));
   assert(restartRadio(old).checked&&restartWrites()===before);
   button("Abbrechen").click();assert(restartRadio(old).checked&&restartWrites()===before);
   restartRadio(choice).click();await wait(()=>panel.shadowRoot.querySelector(".confirm-overlay"));
   button("Bestätigen").click();await wait(()=>restartAfter===enabled&&restartRadio(choice).checked);
   assert.equal(restartWrites(),before+1);
 }
 button("Clients").click();await wait(()=>panel.shadowRoot.querySelector(".client-profile"));
 const clientCard=()=>panel.shadowRoot.querySelector(".authorized-client");
 const profile=()=>clientCard().querySelector(".client-profile");
 assert(clientCard().querySelector(".client-technical").textContent.includes("Client-ID: abcd123456789abcdef0"));
 assert(!clientCard().querySelector("details"));
 profile().querySelector("input[type=text]").value="Lesender Testclient";
 button("Name speichern").click();await wait(()=>clientProfile.label==="Lesender Testclient"&&clientCard().querySelector("h3").textContent==="Lesender Testclient");
 const beforeClientWrite=calls.filter(x=>x.type.endsWith("native_client_profile")).length;
 profile().querySelector(".client-profile-mode button").click();await wait(()=>panel.shadowRoot.querySelector("[role=dialog]"));button("Abbrechen").click();
 assert(!clientProfile.read_only&&calls.filter(x=>x.type.endsWith("native_client_profile")).length===beforeClientWrite);
 profile().querySelector(".client-profile-mode button").click();await wait(()=>panel.shadowRoot.querySelector("[role=dialog]"));button("Bestätigen").click();await wait(()=>clientProfile.read_only&&profile().querySelector(".client-profile-mode button").getAttribute("aria-pressed")==="true");
 assert(!profile().querySelector(".client-scope").hidden);profile().querySelector("textarea").value="sensor.fixture";button("Entitäten speichern").click();await wait(()=>panel.shadowRoot.querySelector("[role=dialog]"));button("Bestätigen").click();await wait(()=>clientProfile.entities?.[0]==="sensor.fixture"&&profile().querySelector("textarea").value==="sensor.fixture");
 profile().querySelectorAll(".client-profile-mode button")[1].click();await wait(()=>panel.shadowRoot.querySelector("[role=dialog]"));assert(text().includes("Beschränkung auf ausgewählte Entitäten aufheben"));button("Abbrechen").click();assert(clientProfile.read_only&&clientProfile.entities.length===1);
 profile().querySelectorAll(".client-profile-mode button")[1].click();await wait(()=>panel.shadowRoot.querySelector("[role=dialog]"));button("Bestätigen").click();await wait(()=>!clientProfile.read_only&&profile().querySelectorAll(".client-profile-mode button")[1].getAttribute("aria-pressed")==="true");assert.deepEqual(clientProfile.entities,[]);

 button("Einstellungen").click();await wait(()=>panel.shadowRoot.querySelector("input[name=forge-policy-updates]"));assert(!panel.shadowRoot.querySelector(".permission-backup"));const reset=panel.shadowRoot.querySelector("input[name=forge-policy-updates][value=confirm]");reset.click();await wait(()=>panel.shadowRoot.querySelector("[role=dialog]"));button("Bestätigen").click();await wait(()=>mode==="confirm");
 button("Clients").click();await wait(()=>panel.shadowRoot.querySelector(".client-profile"));const callbackCard=[...panel.shadowRoot.querySelectorAll("details")].find(x=>x.querySelector("summary")?.textContent==="Erweiterte OAuth-Einstellungen");assert(callbackCard);callbackCard.open=true;callbackCard.dispatchEvent(new w.Event("toggle"));await wait(()=>button("Rückrufadresse hinzufügen"));
 callbackCard.querySelector("input").value="https://another-client.example/callback";button("Rückrufadresse hinzufügen").click();await wait(()=>panel.shadowRoot.querySelector("[role=dialog]"));button("Bestätigen").click();await wait(()=>additionalRedirects.length===1&&text().includes("https://another-client.example/callback"));
 button("Adresse entfernen").click();await wait(()=>panel.shadowRoot.querySelector("[role=dialog]"));button("Bestätigen").click();await wait(()=>additionalRedirects.length===0);callbackCard.open=false;callbackCard.dispatchEvent(new w.Event("toggle"));
 button("Registrierung entfernen").click();await wait(()=>panel.shadowRoot.querySelector("[role=dialog]"));button("Abbrechen").click();assert(!removed);
 button("Registrierung entfernen").click();await wait(()=>panel.shadowRoot.querySelector("[role=dialog]"));button("Bestätigen").click();await wait(()=>removed);await wait(()=>panel.shadowRoot.querySelector(".toast")?.textContent.includes("Registrierung entfernt."));assert(!text().includes("old.example"));
 button("Zugang widerrufen").click();await wait(()=>panel.shadowRoot.querySelector("[role=dialog]"));button("Bestätigen").click();await wait(()=>revoked);await wait(()=>text().includes("Zugang widerrufen."));
 button("Bildfreigaben").click();await wait(()=>text().includes("Fixture camera"));const imageCard=panel.shadowRoot.querySelector("main .card");assert(imageCard);const group=[...imageCard.querySelectorAll("details")].find(x=>x.textContent.includes("Fixture camera"));group.open=true;const entityBox=[...group.querySelectorAll(".image-permission")].find(x=>x.textContent.includes("Fixture camera")).querySelector("button");entityBox.click();await wait(()=>panel.shadowRoot.querySelector("[role=dialog]"));button("Bestätigen").click();await wait(()=>imagePolicy.entities.includes("camera.fixture"));
 button("Einstellungen").click();await wait(()=>text().includes("Optionale Verbindungen"));const details=[...panel.shadowRoot.querySelectorAll("details")].find(d=>d.querySelector("summary span")?.textContent==="Optionale Verbindungen");assert(details);details.open=true;details.dispatchEvent(new w.Event("toggle"));await wait(()=>button("Verbindung einrichten"));
 assert(!details.querySelector("input[type=password]"));button("Verbindung einrichten").click();await wait(()=>details.querySelector("form"));
 const form=details.querySelector("form"),auth=form.querySelector("select");assert(!form.querySelector("input[type=password]"));assert(!text().includes("Dieser Dienst gehört"));
 form.querySelector("input[type=url]").value="http://hub.local:8482";auth.value="user";auth.dispatchEvent(new w.Event("change"));
 form.querySelector("input[type=text]").value="custom";form.querySelector("input[type=password]").value="fixture-pass";
 form.dispatchEvent(new w.Event("submit",{bubbles:true,cancelable:true}));await wait(()=>configured);await wait(()=>text().includes("Verbindung erfolgreich geprüft"));
 assert(!details.querySelector("input[type=password]"));button("Verbindung bearbeiten").click();assert(details.querySelector("select").parentElement.hidden);assert(text().includes("Zugangsdaten gespeichert"));assert(!details.querySelector("input[type=password]"));button("Abbrechen").click();
 button("Verbindung einrichten").click();assert(button("ⓘ Was ist ein Node-RED-API-Token?"));button("ⓘ Was ist ein Node-RED-API-Token?").click();assert(text().includes("POST /auth/token"));
 const infoLink=details.querySelector("a");assert.equal(infoLink.href,"https://nodered.org/docs/api/admin/oauth");assert.equal(infoLink.parentElement.hidden,false);button("Abbrechen").click();
 panel.hass={...hass,locale:{language:"en-US"}};await wait(()=>text().includes("Permissions"));
 assert(!text().includes("Einstellungen"));
 panel.hass={...hass,user:{id:"normal",is_admin:false}};await wait(()=>text().includes("Nur Administratoren"));
 console.log("PASS: DE/EN admin DOM, overview, external access, seven critical groups and separate restart-after-update rule, exact approval, optional connection form, safe text and admin denial");
 w.close();
})().catch(err=>{console.error(err);w.close();process.exitCode=1;});
