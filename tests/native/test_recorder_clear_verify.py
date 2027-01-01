from pathlib import Path
import sys
sys.path.insert(0,str(Path(__file__).resolve().parents[2]/"api"))
from recorder_clear_verify import verify_absent
ids=["sensor.old_a","sensor.old_b"]
values=iter([[{"statistic_id":"sensor.old_a"}],[]]);calls=[]
def read(cmd,timeout):
    calls.append(cmd);assert timeout==2;return next(values)
assert verify_absent(ids,read,lambda _:None)["verified"] is True
assert calls==[{"type":"recorder/get_statistics_metadata","statistic_ids":ids}]*2
for malformed in (None,{},[{}],[{"statistic_id":"sensor.unrelated"}]):
    assert verify_absent(ids,lambda *a,**k:malformed,lambda _:None)["verified"] is False
assert verify_absent(ids,lambda *a,**k:[{"statistic_id":"sensor.old_b"}],lambda _:None)["remaining_count"]==1
print("PASS: Recorder clear readback proves exact absence, rejects malformed responses or unremoved rows, and only polls reads")
