"""Shared local knowledge, exact import, revisions and compact reads."""
from pathlib import Path
from tempfile import TemporaryDirectory
from fastapi import HTTPException
from knowledge_store import Knowledge,purge_knowledge
from copy import deepcopy

def reject(code,fn):
    try:fn()
    except HTTPException as e:assert e.status_code==code,(e.status_code,e.detail)
    else:raise AssertionError("Unexpected success")

with TemporaryDirectory() as work:
    root=Path(work);rows=[
        {"uid":"a","summary":"WISSEN – Geräteschutz "+"ä"*600,"description":"Lange technische Notiz "+"ä"*28000,"status":"needs_action","due":{"date":"2027-01-01"}},
        {"uid":"b","summary":"Früherer Vorgang","description":"Vollständig erledigt","status":"completed"}
    ];original=deepcopy(rows)
    store=Knowledge(root,audit=lambda *a,**k:{"event_id":"test"})
    assert store.status()["total"]==0
    # Fixture of a previously migrated database: the retired import code is
    # gone, but all existing rows and their provenance remain readable.
    import json
    from knowledge_store import digest,time_now
    with store.db() as c:
        for row in rows:
            ident=digest({"source":"todo.fixture_notes","uid":row["uid"]})
            c.execute("INSERT INTO notes(id,title,body,kind,status,tags,version,updated,search,source,source_uid,source_digest,original) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",(ident,row["summary"],row["description"],"knowledge",row["status"],"[]",1,time_now(),(row["summary"]+"\n"+row["description"]).casefold(),"todo.fixture_notes",row["uid"],digest(row),json.dumps(row,ensure_ascii=False)))
        store._bump(c)
    assert not hasattr(store,"import_preview") and not hasattr(store,"import_apply")
    assert store.list({"q":"fixture' OR 'x'='x"})["total"]==0
    assert store.status()["total"]==2
    found=store.list({"q":"geräteschutz technische"})
    assert found["total"]==1 and "body" not in found["items"][0]
    note=found["items"][0]
    assert store.get({"id":note["id"],"limit":262144,"original":True},local=True)["original"]==original[0]
    assert note["title"]==original[0]["summary"] and len(note["title"].encode())>1024
    reject(403,lambda:store.get({"id":note["id"],"original":True}))
    assert store.get({"id":note["id"],"limit":20})["next_offset"]==20
    # Second instance uses the same HA-local database (no double migration).
    other=Knowledge(root);assert other.status()["total"]==2
    entry={"title":"Neuer Test","body":"Eintrag","kind":"decision","status":"needs_action","tags":["test"]}
    req={"action":"create","entry":entry};plan=store.plan(req);made=store.apply({**req,"plan_hash":plan["plan_hash"]})
    assert other.get({"id":made["id"]})["body"]=="Eintrag"
    reject(409,lambda:store.apply({**req,"plan_hash":plan["plan_hash"]}))
    edit={"action":"update","id":made["id"],"expected_version":made["version"],"entry":{**entry,"body":"Geändert"}}
    p=store.plan(edit);updated=store.apply({**edit,"plan_hash":p["plan_hash"]})
    reject(409,lambda:store.apply({**edit,"plan_hash":p["plan_hash"]}))
    archive={"action":"archive","id":made["id"],"expected_version":updated["version"]};p=store.plan(archive);store.apply({**archive,"plan_hash":p["plan_hash"]})
    assert store.list({})["total"]==2 and store.list({"archived":True})["total"]==1
    reject(409,lambda:store.list({"revision":found["revision"]}))
    assert (root/".storage"/"ha_mcp_forge_knowledge"/"knowledge.sqlite3").stat().st_mode & 0o077==0
    plan=store.cleanup_preview({"scope":"archive_completed"})
    assert plan["count"]==1
    reject(409,lambda:store.cleanup_apply({"scope":"archive_all","plan_hash":plan["plan_hash"]}))
    assert store.cleanup_apply({"scope":"archive_completed","plan_hash":plan["plan_hash"]})["count"]==1
    assert store.list({})["total"]==1 and store.list({"archived":True})["total"]==2
    reject(409,lambda:store.cleanup_apply({"scope":"archive_completed","plan_hash":plan["plan_hash"]}))
    plan=store.cleanup_preview({"scope":"purge_archived"})
    assert plan["count"]==2 and store.cleanup_apply({"scope":"purge_archived","plan_hash":plan["plan_hash"]})["count"]==2
    assert store.status()["total"]==1 and store.list({})["total"]==1
    purge_knowledge(root);assert other.status()["total"]==0
    print("PASS: legacy rows preserved with original metadata and long bodies; importer removed; conflict protection, compact query, revisions, shared native/Docker storage and explicit purge")
