"""Atomic private JSON persistence shared by native adapters."""
import json,os,tempfile
from pathlib import Path

def _atomic_json(path,value):
    path.parent.mkdir(parents=True,exist_ok=True)
    fd,tmp=tempfile.mkstemp(prefix=".forge-",dir=path.parent)
    try:
        with os.fdopen(fd,"w") as f:
            json.dump(value,f,separators=(",",":"));f.flush();os.fsync(f.fileno())
        os.replace(tmp,path)
        fd=os.open(path.parent,os.O_DIRECTORY)
        try:os.fsync(fd)
        finally:os.close(fd)
    finally:Path(tmp).unlink(missing_ok=True)
