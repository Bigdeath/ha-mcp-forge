#!/usr/bin/env python3
"""Finite HA binary speech and controller progress protocol contracts."""
import base64,io,json,wave
from fastapi import HTTPException
from ha_stream import speech,pcm_from_wav,nvm

class Socket:
    def __init__(self,frames):self.frames=iter(frames);self.sent=[];self.binary=[]
    def send(self,value):self.sent.append(json.loads(value))
    def send_binary(self,value):self.binary.append(value)
    def settimeout(self,*args):pass
    def recv(self):return json.dumps(next(self.frames))
class Slot:
    def __init__(self,frames):self.ws=Socket(frames);self.closed=False
    def close(self):self.closed=True

def ev(t,data=None):return {"id":1,"type":"event","event":{"type":t,"data":data or {}}}
ok={"id":1,"type":"result","success":True}
wav=io.BytesIO()
with wave.open(wav,"wb") as w:w.setparams((1,2,16000,0,"NONE","not compressed"));w.writeframes(b"\0"*6400)
pcm=pcm_from_wav(base64.b64encode(wav.getvalue()).decode())
slot=Slot([ok,ev("run-start",{"runner_data":{"stt_binary_handler_id":5}}),ev("stt-end",{"stt_output":{"text":"fixture recognized"}}),ev("run-end")])
assert speech(lambda _:slot,"fixture","stt",pcm=pcm)=={"text":"fixture recognized"} and slot.closed
assert slot.ws.binary[-1]==b"\x05" and b"".join(x[1:] for x in slot.ws.binary)==pcm
slot=Slot([ok,ev("run-start"),ev("tts-end",{"tts_output":{"url":"/api/tts_proxy/fixture-audio","token":"hidden"}}),ev("run-end")])
assert speech(lambda _:slot,"fixture","tts",text="fixture")=={"path":"/api/tts_proxy/fixture-audio"} and slot.closed
slot=Slot([ok,ev("tts-end",{"tts_output":{"url":"https://external.test/audio"}}),ev("run-end")])
try:speech(lambda _:slot,"fixture","tts",text="fixture")
except HTTPException as e:assert e.status_code==502 and slot.closed
else:raise AssertionError("external audio URL accepted")
raw=base64.b64encode(b"controller fixture backup").decode()
slot=Slot([{"type":"event","id":1,"event":{"event":"finished","data":raw}},ok])
assert nvm(lambda _:slot,"entry","backup")==raw and slot.closed
slot=Slot([{"type":"event","id":1,"event":{"event":"finished"}},ok])
assert nvm(lambda _:slot,"entry","restore",raw) is True and slot.ws.sent[0]["data"]==raw and slot.closed
slot=Slot([ok])
try:nvm(lambda _:slot,"entry","backup")
except HTTPException as e:assert e.status_code==502 and slot.closed
else:raise AssertionError("unverified controller backup accepted")
print("PASS: fixed Assist audio stage, binary PCM framing, local-only TTS path, finite NVM progress and complete-result requirement")
