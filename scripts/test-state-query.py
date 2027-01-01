#!/usr/bin/env python3
"""First-party, bounded projections/aggregations, no arbitrary code."""
import os,tempfile
from unittest.mock import patch
from fastapi import HTTPException
with tempfile.TemporaryDirectory() as work:
    os.environ.update(CONFIG_ROOT=work,BACKUP_ROOT=work,HA_URL="http://ha.invalid:8123",HA_TOKEN="test-token",API_KEY="test-key",MCP_SERVER_ID="testserver")
    import app as api
    from state_query import query
    states=[{"entity_id":"sensor.battery_"+str(i),"state":str(i%100),"attributes":{"device_class":"battery","friendly_name":"Battery sensor","details":"x"*80000}} for i in range(500)]
    states += [{"entity_id":"sensor.unavailable_battery","state":"unavailable","attributes":{"device_class":"battery"}},
               {"entity_id":"sensor.light","state":"1","attributes":{"device_class":"illuminance"}}]
    registry=([{"entity_id":r["entity_id"],"device_id":"dev"} for r in states],[{"id":"dev","area_id":"kitchen"}],[{"area_id":"kitchen","name":"Kitchen"}])
    params={"domain":"sensor","where":[{"field":"attributes.device_class","op":"eq","value":"battery"},{"field":"state","op":"lt","value":20}],"fields":["entity_id","state","area_name"],"sort_by":"state"}
    good=query(params,states,registry)
    assert good["matched_count"]==100 and good["items"][0]["area_name"]=="Kitchen"
    aggregate=query({"domain":"sensor","where":params["where"],"aggregate":{"op":"count"},"group_by":"area_name"},states,registry)
    assert aggregate["items"]==[{"group":"Kitchen","value":100,"matched":100}]
    multi={"domain":"sensor","where":params["where"],"aggregates":[{"name":"count","op":"count"},{"name":"mean","op":"avg","field":"state"},{"name":"total","op":"sum","field":"state"}],"group_by":"area_name"}
    named=query(multi,states,registry)
    assert named["items"]==[{"group":"Kitchen","matched":100,"metrics":{"count":{"value":100,"matched":100},"mean":{"value":9.5,"matched":100,"numeric_count":100,"excluded":0},"total":{"value":950.0,"matched":100,"numeric_count":100,"excluded":0}}}]
    for bad in ([{"name":"a","op":"count"},{"name":"a","op":"count"}],[{"name":"a","op":"avg","field":"attributes.api_key"}],[{"name":"a","op":"sum"}]):
        try:query({"domain":"sensor","aggregates":bad},states)
        except HTTPException as e:assert e.status_code==422
        else:raise AssertionError(bad)
    with patch.object(api,"ha_request",return_value=states),patch.object(api,"_entity_registry_list_snapshot",return_value=registry[0]),patch.object(api,"ha_ws_command",side_effect=lambda row:registry[1] if row["type"].endswith("device_registry/list") else registry[2]):
        first_multi=api.read_batch({"requests":[{"type":"state_query",**multi}]})["results"][0]
        assert first_multi["ok"] and first_multi["result"]["items"]==named["items"]
        item={"type":"state_query",**params}
        first=api.read_batch({"requests":[item]})["results"][0]
        assert first["ok"] and first["returned_count"]==40 and first["next_cursor"]
        seen=first["result"]["items"];cursor=first["next_cursor"]
        while cursor:
            result=api.read_batch({"requests":[{**item,"cursor":cursor}]})["results"][0]
            assert result["ok"] and result["returned_count"]<=40
            seen+=result["result"]["items"];cursor=result["next_cursor"]
        assert seen==good["items"] and sum(len(str(i)) for i in seen)<12000
    for bad in [{"fields":["attributes.api_key"]},{"where":[{"field":"state","op":"python","value":"1"}]},{"where":[{"field":"state","op":"lt","value":"nan"}]},{"domain":"sensor","aggregate":{"op":"count","field":"state"}}]:
        try:query({"domain":"sensor",**bad},states)
        except HTTPException as e:assert e.status_code==422
        else:raise AssertionError(bad)
    print("PASS: safe state query, numeric comparisons, room grouping, projection and stable default-page pagination (100 of 502 entities)")
