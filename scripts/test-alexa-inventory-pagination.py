"""Bounded provider inventory pages; refresh remains asynchronous and honest."""
from unittest.mock import patch
from fastapi import HTTPException
import nodered
CFG={'url':'http://nodered:1880','token':'fixture-token'}
flows=[{'type':'alexa-home-conf','id':'account1'},{'type':'alexa-home','id':'node1','conf':'account1','device':'1'}]
rows=[{'applianceId':str(i),'friendlyName':'Example '+str(i)} for i in range(1,5)]
def request(**args):return nodered.NodeRedRequest(operation='alexa_devices',**args)
def denied(code,req):
    try:nodered.alexa_devices(CFG,req)
    except HTTPException as exc:assert exc.status_code==code,exc.detail
    else:raise AssertionError('Expected rejection')
with patch.object(nodered,'snapshot',return_value={'rev':'fixture-rev','flows':flows}),patch.object(nodered.time,'sleep'):
    with patch.object(nodered,'call',side_effect=[rows,{},rows,rows,rows]) as call:
        first=nodered.alexa_devices(CFG,request(limit=2))
        assert first['total_devices']==4 and first['returned_devices']==2 and first['next_offset']==2
        assert first['accounts'][0]['devices'][0]['flow_node_ids']==['node1']
        assert first['accounts'][0]['devices'][1]['flow_node_ids']==[]
        assert not first['accounts'][0]['provider_freshness_verified'] and sum(x.args[1]=='POST' for x in call.call_args_list)==1
    with patch.object(nodered,'call',return_value=list(reversed(rows))) as call:
        second=nodered.alexa_devices(CFG,request(offset=first['next_offset'],limit=2,expected_rev=first['inventory_revision']))
        assert second['inventory_revision']==first['inventory_revision'] and second['next_offset'] is None
        assert [x['device_id'] for x in second['accounts'][0]['devices']]==['3','4'] and call.call_count==1 and call.call_args.args[1]=='GET'
        denied(422,request(offset=2));call.assert_called_once()
    with patch.object(nodered,'call',return_value=rows+[{'applianceId':'5','friendlyName':'New device'}]) as call:
        denied(409,request(offset=2,expected_rev=first['inventory_revision']));assert call.call_count==1
    with patch.object(nodered,'call',side_effect=[rows,{},rows,rows,rows]) as call:
        filtered=nodered.alexa_devices(CFG,request(query='Example 3'))
        assert filtered['total_devices']==4 and filtered['total_matched']==1 and filtered['accounts'][0]['devices'][0]['device_id']=='3'
print('PASS: Alexa inventory limit and search, unused device, exact revision, GET-only continuation, changed cache rejected and no false freshness claim')
