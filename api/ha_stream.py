"""Finite authenticated HA WS operations; no generic streaming/proxy tool."""
from __future__ import annotations
import base64,io,json,re,time,wave,threading
from fastapi import HTTPException

AUDIO_MAX=384*1024
PCM_MAX=30*16000*2
SLOTS=threading.BoundedSemaphore(2)

def fail(code,detail):raise HTTPException(code,detail)

def pcm_from_wav(value):
    if not isinstance(value,str) or len(value)>4*(PCM_MAX+4096)//3+8:fail(413,"WAV input exceeds 30 seconds")
    try:
        raw=base64.b64decode(value,validate=True)
        with wave.open(io.BytesIO(raw),"rb") as wav:
            if wav.getnchannels()!=1 or wav.getsampwidth()!=2 or wav.getframerate()!=16000 or wav.getcomptype()!="NONE" or not 1<=wav.getnframes()<=30*16000:raise ValueError
            audio=wav.readframes(wav.getnframes())
            if not audio or len(audio)%2 or len(audio)>PCM_MAX or len(audio)!=wav.getnframes()*2:raise ValueError
            return audio
    except (ValueError,TypeError,wave.Error,EOFError):fail(422,"Expected 16 kHz, 16-bit mono PCM WAV, up to 30 seconds")

def speech(ws_open,pipeline,stage,text=None,pcm=None):
    if stage not in {"stt","tts"}:fail(422,"Unsupported speech stage")
    if not SLOTS.acquire(blocking=False):fail(429,"Speech processing busy")
    slot=None
    try:
        slot=ws_open(10);ws=slot.ws
        body={"id":1,"type":"assist_pipeline/run","pipeline":pipeline,"start_stage":stage,"end_stage":stage,
              "input":{"sample_rate":16000} if stage=="stt" else {"text":text},"timeout":50}
        ws.send(json.dumps(body))
        deadline=time.monotonic()+55
        acknowledged=False;sent=False;result=None
        for _ in range(512):
            remaining=deadline-time.monotonic()
            if remaining<=0:fail(504,"Assist speech deadline exceeded")
            ws.settimeout(remaining)
            raw=ws.recv()
            if not isinstance(raw,str) or len(raw)>1024*1024:fail(502,"Unexpected Assist speech response")
            msg=json.loads(raw)
            if msg.get("id")!=1:continue
            if msg.get("type")=="result":
                if msg.get("success") is not True:fail(502,"Assist pipeline cannot run this speech stage")
                acknowledged=True
            elif msg.get("type")=="event":
                event=msg.get("event") or {};kind=event.get("type");data=event.get("data") or {}
                if kind=="run-start" and stage=="stt" and not sent:
                    handler=(data.get("runner_data") or {}).get("stt_binary_handler_id")
                    if type(handler) is not int or not 0<=handler<=255:fail(502,"Assist did not provide an audio channel")
                    for offset in range(0,len(pcm),3200):
                        if time.monotonic()>=deadline:fail(504,"Assist audio input deadline exceeded")
                        ws.send_binary(bytes([handler])+pcm[offset:offset+3200])
                    ws.send_binary(bytes([handler]));sent=True
                elif kind=="error":fail(502,"Assist speech stage reported an error; verify the configured speech engine")
                elif kind=="stt-end" and stage=="stt":
                    value=(data.get("stt_output") or {}).get("text")
                    if not isinstance(value,str) or not value.strip() or len(value)>32000:fail(502,"Assist speech recognition returned no bounded text")
                    result={"text":value}
                elif kind=="tts-end" and stage=="tts":
                    output=data.get("tts_output") or {};path=output.get("url")
                    if not isinstance(path,str) or not re.fullmatch(r"/api/tts_proxy/[A-Za-z0-9_.-]{1,256}",path):fail(502,"Assist did not provide a local audio stream")
                    result={"path":path}
                elif kind=="run-end":
                    if not acknowledged or result is None or stage=="stt" and not sent:fail(502,"Assist speech result incomplete")
                    return result
        fail(502,"Assist speech event limit exceeded")
    except HTTPException:raise
    except Exception:fail(502,"Assist speech connection failed; inspect the configured pipeline")
    finally:
        if slot is not None:slot.close()
        SLOTS.release()

def nvm(ws_open,entry_id,action,data=None):
    if action not in {"backup","restore"}:fail(422,"Unsupported NVM operation")
    if not SLOTS.acquire(blocking=False):fail(429,"Radio stream busy")
    slot=None
    try:
        slot=ws_open(10);ws=slot.ws
        body={"id":1,"type":"zwave_js/"+action+"_nvm","entry_id":entry_id}
        if action=="restore":body["data"]=data
        ws.send(json.dumps(body));deadline=time.monotonic()+100;finished=None
        for _ in range(4096):
            remaining=deadline-time.monotonic()
            if remaining<=0:fail(504,"Z-Wave controller operation exceeded its deadline")
            ws.settimeout(remaining);raw=ws.recv()
            if not isinstance(raw,str) or len(raw)>2*1024*1024:fail(502,"Unexpected controller stream response")
            msg=json.loads(raw)
            if msg.get("id")!=1:continue
            if msg.get("type")=="event":
                event=msg.get("event") or {}
                if event.get("event")=="finished":
                    if action=="backup":
                        value=event.get("data")
                        if not isinstance(value,str) or len(value)>1400000:fail(502,"Controller backup exceeds storage limit")
                        binary=base64.b64decode(value,validate=True)
                        if not binary or len(binary)>1024*1024:fail(502,"Invalid controller backup")
                        finished=value
                    else:finished=True
            elif msg.get("type")=="result":
                if msg.get("success") is not True or finished is None:fail(502,"Controller operation was not confirmed complete")
                return finished
        fail(502,"Controller event limit exceeded")
    except HTTPException:raise
    except Exception:fail(502,"Controller stream failed; inspect actual state before any new request")
    finally:
        if slot is not None:slot.close()
        SLOTS.release()
