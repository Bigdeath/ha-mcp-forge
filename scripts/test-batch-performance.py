#!/usr/bin/env python3
"""Mocked, read-only regression tests for the GPT batch response envelope."""
import importlib.util
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch


def size(obj):
    return len(json.dumps(obj, ensure_ascii=False, separators=(',', ':')).encode('utf-8'))


with TemporaryDirectory() as root:
    os.environ.update(CONFIG_ROOT=root, BACKUP_ROOT=root, HA_URL='http://offline-ha:8123', HA_TOKEN='fake', API_KEY='fake')
    os.environ.setdefault("MCP_SERVER_ID", "testserver")
    spec = importlib.util.spec_from_file_location('tested_ha_api', Path(__file__).resolve().parents[1] / 'api/app.py')
    api = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(api)

    items = [{'uid': f'u{i}', 'summary': f'API note {i}' if i % 3 == 0 else f'Other {i}',
              'description': 'API details ' + 'X'*1100, 'status':'needs_action'} for i in range(102)]
    with patch.object(api,'ha_request', return_value={'entity_id':'todo.technical'}), patch.object(api,'ha_ws_command', return_value={'response':{'todo.technical':{'items': items}}}):
        request={'type':'todo','entity_id':'todo.technical','q':'API','limit':5,'request_id':'knowledge'}
        first=api.read_batch({'requests':[request]})
        a=first['results'][0]
        assert a['ok'] and a['total_count']==102 and a['returned_count']==5 and a['next_cursor']
        assert 'description' not in a['result']['items'][0]
        assert first['response_bytes']==size(first)<=1024*1024
        second=api.read_batch({'requests':[{**request,'cursor':a['next_cursor']}]})['results'][0]
        assert second['ok'] and second['result']['items'][0]['uid']=='u5'
        bad=api.read_batch({'requests':[{**request,'q':'mismatch','cursor':a['next_cursor']}]})['results'][0]
        assert not bad['ok'] and bad['status_code']==422

    filtered=[{**item,'description':'generic'} for item in items]
    with patch.object(api,'ha_request', return_value={'entity_id':'todo.technical'}), patch.object(api,'ha_ws_command', return_value={'response':{'todo.technical':{'items':filtered}}}):
        matching=api.read_batch({'requests':[request]})['results'][0]
        assert matching['ok'] and matching['total_count']==34

    huge=[{'entity_id':f'sensor.test_{i}','state':'on','attributes':{'large_payload':'Z'*3200}} for i in range(30)]
    with patch.object(api,'_batch_read_one', return_value=huge):
        request={'type':'search_states','q':'test','limit':30,'summary_only':False}
        seen=[]
        for _ in range(40):
            rsp=api.read_batch({'requests':[request], 'max_response_bytes':8192,'max_item_bytes':6000})
            assert rsp['response_bytes']==size(rsp)<=8192
            record=rsp['results'][0]
            assert record['ok'] and record['status_code']==200 and record['returned_count']>0
            seen.extend(entry['entity_id'] for entry in record['result'])
            if record['next_cursor'] is None:
                break
            request={**request, 'cursor':record['next_cursor']}
        assert seen==[x['entity_id'] for x in huge]

    from fastapi import HTTPException
    def fail_or_succeed(item):
        if item['type']=='unknown':
            raise HTTPException(422,'bad read')
        return {'state':'on'}
    with patch.object(api,'_batch_read_one',side_effect=fail_or_succeed):
        batch=api.read_batch({'requests':[{'type':'unknown'}, {'type':'state'}]})
        assert batch['results'][0]['status_code']==422 and batch['results'][1]['ok']
        assert all(isinstance(r['duration_ms'],(int,float)) for r in batch['results'])

    large={'path':'automations.yaml','content':'- id: test\n'+('line: '+'A'*500+'\n')*300}
    with patch.object(api,'_batch_read_one',return_value=large):
        item={'type':'automation','automation_id':'test'}
        compact=api.read_batch({'requests':[item]})
        assert compact['max_response_bytes']==32*1024 and compact['response_bytes']<=32*1024
        assert compact['results'][0]['next_cursor']
        full=api.read_batch({'requests':[item], 'max_response_bytes':1024*1024})
        assert full['max_response_bytes']==1024*1024
        assert full['results'][0]['result']==large
        oversize=api.read_batch({'requests':[item], 'max_response_bytes':32768})['results'][0]
        assert oversize['ok'] and oversize['response_format']=='json-fragment' and oversize['next_cursor']
        segment=api.read_batch({'requests':[{**item,'line_start':1,'line_count':10}]})['results'][0]
        assert segment['ok'] and segment['result']['next_line']==11 and segment['result']['partial']

    with patch.object(api,'_batch_read_one', return_value=[[{'entity_id':'sensor.x','state':str(i),'attributes':{'heavy':'A'*500}} for i in range(100)]]):
        history=api.read_batch({'requests':[{'type':'history','entity_ids':['sensor.x'],'limit':10}]})['results'][0]
        assert history['ok'] and history['returned_count']==10 and history['next_cursor']
        assert all('attributes' not in entry for entry in history['result'])

    with patch.object(api,'_batch_read_one',side_effect=RuntimeError('E'*500)):
        requests = [{'type':'state'} for _ in range(25)]
        offset = 0
        seen = []
        while offset is not None:
            response=api.read_batch({'requests':requests,'max_response_bytes':8192,'request_offset':offset})
            assert response['response_bytes']==size(response)<=8192
            assert all(not entry['ok'] and entry['error']=='Internal batch operation failed' for entry in response['results'])
            assert 'E'*500 not in repr(response)
            seen.extend(entry['id'] for entry in response['results'])
            offset = response['next_request_offset']
        assert seen == [f'r{i+1}' for i in range(25)]

    # Oversized Unicode and quote-heavy data must survive all pages, with
    # no repeat upstream requests and the same 1 MiB transport budget.
    large = {'content': 'ä"\\\n' * 310000}
    with patch.object(api, '_batch_read_one', return_value=large) as source:
        item = {'type': 'config_file', 'path': 'automations.yaml'}
        fragments = []
        request = item
        while True:
            full = api.read_batch({'requests': [request], 'max_response_bytes': 4*1024*1024})
            assert full['max_response_bytes'] == 1024*1024
            assert full['response_bytes'] == size(full) <= 1024*1024
            assert api.text_wire_bytes(full) <= 1024*1024
            record = full['results'][0]
            assert record['ok'] and record['response_format'] == 'json-fragment', record
            fragments.append(record['result']['fragment'])
            if not record['next_cursor']:
                break
            request = {**item, 'cursor': record['next_cursor']}
        assert json.loads(''.join(fragments)) == large and source.call_count == 1
    with patch.object(api, '_batch_read_one', return_value={'content': 'ä' * 2300000}):
        response = api.read_batch({'requests': [item]})
        assert response['response_bytes'] == size(response) <= 1024*1024
        assert response['results'][0]['ok'] and response['results'][0]['next_cursor']

    print('PASS: todo search/summary, stable cursor, response byte budget, error isolation, YAML paging, history, 25 errors')

# Concurrent HTTP batches share one process-wide worker budget. No actual HA calls.
    import threading
    import time
    from concurrent.futures import ThreadPoolExecutor
    active = peak = 0
    lock = threading.Lock()
    def counted(item):
        global active, peak
        with lock:
            active += 1
            peak = max(peak, active)
        try:
            time.sleep(0.008)
            return {"item": item["id"]}
        finally:
            with lock:
                active -= 1
    def run_batch(batch):
        requests = [{"type": "states", "id": f"{batch}-{i}"} for i in range(20)]
        response = api.read_batch({"requests": requests, "max_concurrency": 12})
        assert [x["id"] for x in response["results"]] == [x["id"] for x in requests]
        assert all(x["ok"] for x in response["results"])
    with patch.object(api, "_BATCH_WORKER_LIMIT", 4), patch.object(api, "_batch_read_one", side_effect=counted):
        with ThreadPoolExecutor(max_workers=6) as pool:
            list(pool.map(run_batch, range(6)))
        assert 1 < peak <= 4, peak
        assert api._BATCH_WORKERS_ACTIVE == 0
        with api._batch_worker_window(4):
            with patch.object(api, "BATCH_UPSTREAM_TIMEOUT", 0.01):
                try:
                    with api._batch_worker_window(1):
                        raise AssertionError("overcommitted batch worker budget")
                except api.HTTPException as exc:
                    assert exc.status_code == 503
        assert api._BATCH_WORKERS_ACTIVE == 0
    print('PASS: shared batch worker budget, concurrent ordered reads, bounded admission timeout and release')


# Exact size helper calculates a self-inclusive count with a single JSON
# serialization, even at decimal-digit boundaries and with Unicode escapes.
    for n in (0, 7, 77, 777, 7777, 80000):
        value = {"data": "ä𝄞\\\n\"" * n}
        with patch.object(api, "_batch_json_bytes", wraps=api._batch_json_bytes) as serialize:
            result = api._batch_set_response_bytes(value)
            assert result == value["response_bytes"] == size(value) and serialize.call_count == 1
    print("PASS: exact self-inclusive compact bytes with one serialization")

# Two simultaneous batches and an independent health-style WS call must not
# inflate each other's metrics; cache hits do not count as upstream dispatches.
    from fastapi import HTTPException
    class Slot:
        def command(self, cmd, timeout):
            time.sleep(0.01)
            return {"type": cmd["type"]}
    import httpx
    def dispatch(item):
        api.ha_ws_command({"type": "config/entity_registry/list"})
        api.ha_request("GET", "/api/config")
        return {"ok": True}
    slots = api.queue.Queue()
    for _ in range(4):
        slots.put(Slot())
    def fake_http(*args, **kwargs):
        time.sleep(0.01)
        return httpx.Response(200, json={"ok": True})
    with patch.object(api, "_HA_WS_POOL", slots), patch.object(api._HA_HTTP_CLIENT, "request", side_effect=fake_http), patch.object(api, "_batch_read_one", side_effect=dispatch):
        with ThreadPoolExecutor(max_workers=3) as pool:
            f1 = pool.submit(api.read_batch, {"requests":[{"type":"state", "id":str(i)} for i in range(4)]})
            f2 = pool.submit(api.read_batch, {"requests":[{"type":"state", "id":str(i)} for i in range(3)]})
            external = pool.submit(api.ha_ws_command, {"type":"config/entity_registry/list"})
            for result in (f1.result(), f2.result()):
                assert result["ws_commands"] == 1 and result["ha_core_http_requests"] == 1
                assert result["cache_hits"] >= (len(result["results"])-1)*2
                assert result["response_bytes"] == size(result)
                assert result["estimated_result_tokens"] == (sum(r["response_bytes"] for r in result["results"]) + 3)//4
            external.result()
    print("PASS: concurrent batch metrics isolate actual logical upstream dispatches, with cache hits and token-size estimate")
