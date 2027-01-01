import os,sys,tempfile
from pathlib import Path
from fastapi import HTTPException
with tempfile.TemporaryDirectory() as work:
    os.environ.update(CONFIG_ROOT=work,BACKUP_ROOT=work+"/backups",HA_URL="http://127.0.0.1:8123",
        HA_TOKEN="private-fixture-token",API_KEY="a"*64,MCP_SERVER_ID="haos-test",Z2M_HA_CONFIG_LOGS="1")
    sys.path.insert(0,str(Path(__file__).resolve().parents[2]/"api"))
    import app as m
    m.ha_request=lambda *a,**k:{"components":["hassio"]}
    rows=[{"slug":"fixture_zigbee2mqtt","installed":True,"version":"1","state":"started"},{"slug":"other_nodered","installed":True,"version":"1","state":"started"}]
    m.ha_ws_command=lambda cmd:{"addons":rows}
    seen=[]
    def tail(slug,count):
        seen.append((slug,count))
        return "[info] normal\n[error] password=secret-example private-fixture-token\n"
    m._ha_supervisor_log_tail=tail
    result=m.zigbee2mqtt_logs(m.Z2MLogRequest(lines=10,level="error"))
    assert result["source"]=="haos-supervisor-app-log" and result["returned"]==1 and result["installation_verified"]
    assert seen==[("fixture_zigbee2mqtt",100)] and "secret-example" not in str(result) and "private-fixture-token" not in str(result)
    try:m.zigbee2mqtt_logs(m.Z2MLogRequest(app_slug="other_nodered"))
    except HTTPException as e:assert e.status_code==404
    else:raise AssertionError("Wrong service accepted")
    rows.append({"slug":"another_zigbee2mqtt","installed":True,"version":"1","state":"started"})
    try:m.zigbee2mqtt_logs(m.Z2MLogRequest())
    except HTTPException as e:assert e.status_code==409
    else:raise AssertionError("Ambiguous app accepted")
    assert m.zigbee2mqtt_logs(m.Z2MLogRequest(app_slug="another_zigbee2mqtt"))["coverage"]=="recent_window_only"
    print("PASS: bounded exact Supervisor app log selection and redaction")
    from types import SimpleNamespace
    from unittest.mock import patch
    # A busy info ring must not hide a historical warning/error.
    empty={"status":"ok","source":"zigbee2mqtt-mqtt-live","lines":[],"received":32,"returned":0}
    history={"status":"ok","source":"zigbee2mqtt-file-log","lines":["error: fixture"],"returned":1}
    with patch.object(m.app.state,"z2m_live_logs",SimpleNamespace(read=lambda q:dict(empty)),create=True), \
            patch.object(m,"read_z2m_logs",return_value=history) as read:
        result=m.zigbee2mqtt_logs(m.Z2MLogRequest(source="auto",level="error",lines=2))
        assert result==history and read.call_count==1
        assert m.zigbee2mqtt_logs(m.Z2MLogRequest(source="live",level="error"))==empty and read.call_count==1
        assert m.zigbee2mqtt_logs(m.Z2MLogRequest(source="history",level="error"))==history and read.call_count==2
        m.app.state.z2m_live_logs=SimpleNamespace(read=lambda q:{**empty,"returned":1,"lines":["error: live"]})
        result=m.zigbee2mqtt_logs(m.Z2MLogRequest(source="auto",level="error"))
        assert result["lines"]==["error: live"] and read.call_count==2
    print("PASS: auto source honors requested filter; explicit live/history selection remains strict")
