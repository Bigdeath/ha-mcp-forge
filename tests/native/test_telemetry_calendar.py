"""Exact calendar boundaries and retained access timestamps."""
from datetime import datetime,timezone
import tempfile, sqlite3
from pathlib import Path
import sys
sys.path.insert(0,str(Path(__file__).resolve().parents[2]))
from unittest.mock import patch
from api.telemetry import TelemetryStore
def row(stamp,client):return (stamp*1000,client,'tools/call','ha_read_batch','read','ok',200,10.0,12,22,'[]',None,None,None,None)
with tempfile.TemporaryDirectory() as d:
    t=TelemetryStore(Path(d)/"stats.db");t.start();t.stop()
    now=int(datetime(2026,12,29,0,10,tzinfo=timezone.utc).timestamp())
    before=now-15*60
    with sqlite3.connect(t.path) as c:
        t._insert(c,row(before,"new-client"));t._insert(c,row(now-31*86400,"old-client"));t._cleanup(c,now)
    assert t.access_counts()["old-client"]["last_successful_access"]
    with patch('api.telemetry.time.time',return_value=now):
        assert t.diagnostic_counts("Europe/Berlin")["requests_day"]==1
        assert t.diagnostic_counts("UTC")["requests_day"]==0
        for period in ("day","week","month"):
            snap=t.snapshot(period,60,time_zone="Europe/Berlin")
            assert snap["bucket_stamps"] and len(snap["series"])<=60
            assert snap["series"][-1]["count"]==1,(period,snap["series"][-1])
            assert snap["rates"]["day"]==1
    t.start();t.stop()
    assert t.access_counts()["old-client"]["last_successful_access"]
print("PASS: calendar day/week/month, matching HA counters and retained last successful access across cleanup and restart")
