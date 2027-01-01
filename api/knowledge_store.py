"""Local Forge technical knowledge stored on the HA instance.

Only this integration's own private data directory is touched. No HA storage
records, credentials, history database or user todo lists are modified.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import sqlite3
import stat
import time
from contextlib import contextmanager, closing
from datetime import datetime, timezone
from pathlib import Path
from fastapi import HTTPException
import fcntl

KINDS = ("knowledge", "decision", "task", "issue", "history", "reference")
STATUSES = ("needs_action", "completed")
ID = re.compile(r"[a-f0-9]{64}")
MAX_TITLE = 4096  # Retain long titles from the one-time legacy migration.
MAX_BODY = 256 * 1024
MAX_RECORDS = 10000
MAX_PAGES = 8192  # 32 MiB at 4096-byte pages
SCHEMA = """CREATE TABLE IF NOT EXISTS notes (
 id TEXT PRIMARY KEY, title TEXT NOT NULL, body TEXT NOT NULL,
 kind TEXT NOT NULL, status TEXT NOT NULL, tags TEXT NOT NULL,
 archived INTEGER NOT NULL DEFAULT 0, version INTEGER NOT NULL,
 updated TEXT NOT NULL, search TEXT NOT NULL,
 source TEXT, source_uid TEXT, source_digest TEXT, original TEXT
);
CREATE TABLE IF NOT EXISTS store_meta (key TEXT PRIMARY KEY, value INTEGER NOT NULL);
INSERT OR IGNORE INTO store_meta(key,value) VALUES ('revision',0);
CREATE INDEX IF NOT EXISTS notes_kind ON notes(kind,status,archived);
CREATE UNIQUE INDEX IF NOT EXISTS notes_source ON notes(source,source_uid);"""

def fail(code, message):
    raise HTTPException(code, message)

def canonical(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)

def digest(value):
    return hashlib.sha256(canonical(value).encode()).hexdigest()

def time_now():
    return datetime.now(timezone.utc).isoformat()

def _text(value, maximum, *, nonempty=False):
    if not isinstance(value, str) or (nonempty and not value.strip()) or len(value.encode("utf-8")) > maximum or "\x00" in value:
        fail(422, "Invalid knowledge text")
    return value

def clean_entry(value):
    if not isinstance(value, dict) or set(value) != {"title", "body", "kind", "status", "tags"}:
        fail(422, "Knowledge entry requires title, body, kind, status and tags")
    title = _text(value["title"], MAX_TITLE, nonempty=True)
    body = _text(value["body"], MAX_BODY)
    if value["kind"] not in KINDS or value["status"] not in STATUSES:
        fail(422, "Invalid knowledge kind or status")
    tags = value["tags"]
    if not isinstance(tags, list) or len(tags) > 24 or any(not isinstance(t, str) or not t.strip() or len(t.encode()) > 128 or "\x00" in t for t in tags):
        fail(422, "Invalid knowledge tags")
    if len(set(tags)) != len(tags):
        fail(422, "Duplicate knowledge tags")
    return {"title": title, "body": body, "kind": value["kind"], "status": value["status"], "tags": tags}

def _search(entry):
    return "\n".join((entry["title"], entry["body"], " ".join(entry["tags"]))).casefold()

def _private_directory(config):
    parent = Path(config) / ".storage"
    parent.mkdir(exist_ok=True, mode=0o700)
    if parent.is_symlink() or not parent.is_dir():
        fail(503, "Unsafe Forge knowledge location")
    directory = parent / "ha_mcp_forge_knowledge"
    directory.mkdir(exist_ok=True, mode=0o700)
    info = directory.lstat()
    if not stat.S_ISDIR(info.st_mode) or info.st_mode & 0o077 or info.st_uid != os.geteuid():
        fail(503, "Unsafe Forge knowledge directory")
    return directory

@contextmanager
def _exclusive(config):
    directory = _private_directory(config)
    lock = os.open(directory/"lock", os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)
    try:
        info = os.fstat(lock)
        if not stat.S_ISREG(info.st_mode) or info.st_mode & 0o077 or info.st_uid != os.geteuid():
            fail(503, "Unsafe Forge knowledge lock")
        deadline=time.monotonic()+5
        while True:
            try:fcntl.flock(lock, fcntl.LOCK_EX|fcntl.LOCK_NB);break
            except BlockingIOError:
                if time.monotonic()>=deadline:fail(503,"Knowledge store busy")
                time.sleep(.025)
        yield directory
    finally:
        os.close(lock)

def purge_knowledge(config):
    # Called only by the explicit native remove-data choice. Preserve the
    # stable lock inode so a waiting process cannot open an unlinked lock.
    parent = Path(config) / ".storage" / "ha_mcp_forge_knowledge"
    if not parent.exists() and not parent.is_symlink(): return
    with _exclusive(config) as root:
        path = root/"knowledge.sqlite3"
        if path.is_symlink(): fail(503, "Unsafe Forge knowledge database")
        if path.exists():
            if not stat.S_ISREG(path.lstat().st_mode): fail(503, "Unsafe Forge knowledge database")
            # All Forge connections acquire the same lock. SQLite DELETE mode
            # never retains a WAL after a successful transaction.
            path.unlink()
        for suffix in ("-journal", "-wal", "-shm"):
            candidate = root/("knowledge.sqlite3"+suffix)
            if candidate.exists() or candidate.is_symlink():
                if candidate.is_symlink() or not stat.S_ISREG(candidate.lstat().st_mode):
                    fail(503, "Unsafe Forge knowledge sidecar")
                candidate.unlink()

class Knowledge:
    def __init__(self, config, audit=None):
        self.config = Path(config)
        self.audit = audit

    @contextmanager
    def db(self):
        with _exclusive(self.config) as root:
            path = root/"knowledge.sqlite3"
            fd = os.open(path, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)
            try:
                info = os.fstat(fd)
                if not stat.S_ISREG(info.st_mode) or info.st_mode & 0o077 or info.st_uid != os.geteuid():
                    fail(503, "Unsafe Forge knowledge database")
            finally: os.close(fd)
            try:
                with closing(sqlite3.connect(path, timeout=5)) as c:
                    c.row_factory = sqlite3.Row
                    c.execute("PRAGMA journal_mode=DELETE")
                    c.execute("PRAGMA secure_delete=ON")
                    c.execute(f"PRAGMA max_page_count={MAX_PAGES}")
                    c.executescript(SCHEMA)
                    with c:
                        yield c
            except sqlite3.Error:
                fail(503, "Forge knowledge storage unavailable or full")

    @staticmethod
    def _row(c, ident):
        if not isinstance(ident,str) or not ID.fullmatch(ident): fail(422,"Invalid knowledge identifier")
        row = c.execute("SELECT * FROM notes WHERE id=?", (ident,)).fetchone()
        if row is None: fail(404, "Knowledge entry not found")
        return row

    @staticmethod
    def _revision(c):
        return c.execute("SELECT value FROM store_meta WHERE key='revision'").fetchone()[0]

    @staticmethod
    def _bump(c):
        c.execute("UPDATE store_meta SET value=value+1 WHERE key='revision'")

    @staticmethod
    def _summary(row):
        return {"id":row["id"],"title":row["title"],"kind":row["kind"],"status":row["status"],
                "tags":json.loads(row["tags"]),"archived":bool(row["archived"]),"version":row["version"],
                "updated":row["updated"],"source":row["source"],"source_uid":row["source_uid"]}

    def status(self):
        with self.db() as c:
            groups = [{"kind":r[0],"status":r[1],"archived":bool(r[2]),"count":r[3]} for r in c.execute("SELECT kind,status,archived,count(*) FROM notes GROUP BY kind,status,archived")]
            return {"total":sum(r["count"] for r in groups),"groups":groups,"revision":self._revision(c),
                    "imported":c.execute("SELECT count(*) FROM notes WHERE source IS NOT NULL").fetchone()[0]}

    def list(self, p):
        if set(p)-{"q","kind","status","archived","limit","offset","revision"}:fail(422,"Invalid knowledge search")
        q = _text(p.get("q",""),512)
        kind,status,archived = p.get("kind"),p.get("status"),p.get("archived",False)
        limit,offset = p.get("limit",30),p.get("offset",0)
        if kind is not None and kind not in KINDS or status is not None and status not in STATUSES or type(archived) is not bool:
            fail(422,"Invalid knowledge filters")
        if type(limit) is not int or not 1<=limit<=100 or type(offset) is not int or not 0<=offset<=MAX_RECORDS:fail(422,"Invalid knowledge page")
        where=["archived=?"]; values=[int(archived)]
        if kind:where.append("kind=?");values.append(kind)
        if status:where.append("status=?");values.append(status)
        for word in q.casefold().split():
            where.append("instr(search,?)>0");values.append(word)
        condition=" AND ".join(where)
        with self.db() as c:
            revision=self._revision(c)
            if "revision" in p and (type(p["revision"]) is not int or p["revision"]!=revision):fail(409,"Knowledge changed; start a fresh search")
            total=c.execute("SELECT count(*) FROM notes WHERE "+condition,values).fetchone()[0]
            rows=c.execute("SELECT id,title,kind,status,tags,archived,version,updated,source,source_uid FROM notes WHERE "+condition+" ORDER BY title COLLATE NOCASE,id LIMIT ? OFFSET ?",[*values,limit,offset]).fetchall()
            return {"items":[self._summary(row) for row in rows],"total":total,"next_offset":offset+len(rows) if offset+len(rows)<total else None,"revision":revision}

    def get(self,p,*,local=False):
        if set(p)-{"id","offset","limit","original"}:fail(422,"Invalid knowledge detail")
        offset,limit=p.get("offset",0),p.get("limit",12000)
        if type(offset) is not int or offset<0 or type(limit) is not int or not 1<=limit<=262144:fail(422,"Invalid knowledge detail page")
        with self.db() as c:
            row=self._row(c,p.get("id"));body=row["body"]
            if offset>len(body):fail(422,"Invalid knowledge detail offset")
            result={**self._summary(row),"body":body[offset:offset+limit],"body_chars":len(body),"next_offset":offset+limit if offset+limit<len(body) else None}
            if p.get("original"):
                if not local:fail(403,"Original import metadata is available to the local HA administrator")
                result["original"]=json.loads(row["original"]) if row["original"] else None
            return result

    def _plan(self,c,p):
        if set(p)-{"action","id","entry","expected_version"}:fail(422,"Invalid knowledge change")
        action=p.get("action")
        if action not in {"create","update","archive","restore"}:fail(422,"Invalid knowledge action")
        if action=="create":
            if set(p)!={"action","entry"}:fail(422,"Create accepts entry only")
            entry=clean_entry(p["entry"]);ident=digest({"entry":entry})
            if c.execute("SELECT 1 FROM notes WHERE id=?",(ident,)).fetchone():fail(409,"Identical knowledge entry already exists")
            before=None;archived=False
        else:
            ident=p.get("id");before=self._row(c,ident)
            if type(p.get("expected_version")) is not int or p["expected_version"]!=before["version"]:fail(409,"Knowledge entry changed")
            if action=="update":
                if "entry" not in p:fail(422,"Updated entry required")
                entry=clean_entry(p["entry"]);archived=bool(before["archived"])
            else:
                if "entry" in p:fail(422,"Unexpected knowledge contents")
                entry={"title":before["title"],"body":before["body"],"kind":before["kind"],"status":before["status"],"tags":json.loads(before["tags"])}
                archived=action=="archive"
        plan={"action":action,"id":ident,"before_version":before["version"] if before else None,
              "after_digest":digest(entry),"archived":archived}
        return plan,entry

    def plan(self,p):
        with self.db() as c:
            plan,entry=self._plan(c,p)
            return {**plan,"title":entry["title"],"kind":entry["kind"],"status":entry["status"],"plan_hash":digest(plan)}

    def apply(self,p):
        if not isinstance(p,dict) or not isinstance(p.get("plan_hash"),str):fail(422,"Exact knowledge plan required")
        with self.db() as c:
            c.execute("BEGIN IMMEDIATE")
            plan,entry=self._plan(c,{k:v for k,v in p.items() if k!="plan_hash"})
            if digest(plan)!=p["plan_hash"]:fail(409,"Knowledge plan changed")
            ident=plan["id"]
            values=(entry["title"],entry["body"],entry["kind"],entry["status"],canonical(entry["tags"]),int(plan["archived"]),time_now(),_search(entry))
            if plan["action"]=="create":
                if c.execute("SELECT count(*) FROM notes").fetchone()[0]>=MAX_RECORDS:fail(413,"Knowledge capacity reached")
                c.execute("INSERT INTO notes(id,title,body,kind,status,tags,archived,updated,search,version) VALUES(?,?,?,?,?,?,?,?,?,1)",(ident,*values))
            else:
                c.execute("UPDATE notes SET title=?,body=?,kind=?,status=?,tags=?,archived=?,updated=?,search=?,version=version+1 WHERE id=?",(*values,ident))
            self._bump(c)
            saved=self._row(c,ident)
            if digest({k:saved[k] for k in ("title","body","kind","status")}|{"tags":json.loads(saved["tags"])})!=plan["after_digest"]:fail(502,"Knowledge readback failed")
            result={**self._summary(saved),"operation":plan["action"],"verified":True}
        if self.audit:
            result["audit_event_id"]=self.audit("forge_knowledge",ident,"verified",{"operation":plan["action"],"title":entry["title"],"version":result["version"],"content_digest":plan["after_digest"]},durable=True)["event_id"]
        return result

    def _cleanup_plan(self,c,scope):
        # Only the local administrator channel calls this method. Restrict
        # permanent deletion to already archived entries.
        conditions={"archive_completed":"archived=0 AND status='completed'",
                    "archive_all":"archived=0","purge_archived":"archived=1"}
        if not isinstance(scope,str) or scope not in conditions:fail(422,"Invalid cleanup scope")
        condition=conditions[scope]
        rows=c.execute("SELECT id,version FROM notes WHERE "+condition+" ORDER BY id").fetchall()
        plan={"scope":scope,"revision":self._revision(c),"count":len(rows),
              "entries_digest":digest([[r[0],r[1]] for r in rows])}
        return plan,condition

    def cleanup_preview(self,p):
        if set(p)!={"scope"}:fail(422,"Invalid cleanup preview")
        with self.db() as c:
            plan,_=self._cleanup_plan(c,p["scope"])
            return {**plan,"plan_hash":digest(plan)}

    def cleanup_apply(self,p):
        if set(p)!={"scope","plan_hash"} or not isinstance(p["plan_hash"],str):fail(422,"Exact cleanup plan required")
        with self.db() as c:
            c.execute("BEGIN IMMEDIATE")
            plan,condition=self._cleanup_plan(c,p["scope"])
            if digest(plan)!=p["plan_hash"]:fail(409,"Knowledge changed; create a new cleanup preview")
            if plan["count"]:
                if p["scope"]=="purge_archived":
                    changed=c.execute("DELETE FROM notes WHERE "+condition).rowcount
                else:
                    changed=c.execute("UPDATE notes SET archived=1,version=version+1,updated=? WHERE "+condition,(time_now(),)).rowcount
                if changed!=plan["count"] or c.execute("SELECT count(*) FROM notes WHERE "+condition).fetchone()[0]:fail(502,"Knowledge cleanup verification failed")
                self._bump(c)
            result={"scope":p["scope"],"count":plan["count"],"revision":self._revision(c),"verified":True}
        if self.audit:
            result["audit_event_id"]=self.audit("forge_knowledge","bulk_cleanup","verified",result,durable=True)["event_id"]
        return result
