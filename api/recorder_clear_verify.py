"""Read-only postcondition for one exact Recorder clear dispatch."""
from __future__ import annotations


def verify_absent(ids, read, pause):
    wanted=set(ids)
    observed=None
    # HA may finish the database job after its WebSocket response has timed
    # out. Read only; never retry the clear itself or infer absence on error.
    for delay in (0,0.5,1.0):
        if delay:pause(delay)
        try:
            rows=read({"type":"recorder/get_statistics_metadata","statistic_ids":list(ids)},timeout=2)
            if not isinstance(rows,list) or any(not isinstance(x,dict) or not isinstance(x.get("statistic_id"),str) or x["statistic_id"] not in wanted for x in rows):
                continue
            observed={x["statistic_id"] for x in rows}
            if not observed:return {"verified":True,"remaining_count":0,"requested_count":len(wanted),"source":"recorder/get_statistics_metadata"}
        except Exception:
            continue
    return {"verified":False,"remaining_count":len(observed) if observed is not None else None,"requested_count":len(wanted),"source":"recorder/get_statistics_metadata"}
