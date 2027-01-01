"""Load our canonical backend under an instance-private module namespace."""
import importlib
import importlib.util
import sys
import uuid
from pathlib import Path

class NativeBackend:
    def __init__(self,path,values):
        root=Path(path).resolve()
        if not (root/"__init__.py").is_file() or not (root/"app.py").is_file():raise ValueError("Incomplete Forge backend bundle")
        self.name="_ha_mcp_forge_instance_"+uuid.uuid4().hex
        self.module=None
        spec=importlib.util.spec_from_file_location(self.name,root/"__init__.py",submodule_search_locations=[str(root)])
        try:
            package=importlib.util.module_from_spec(spec);sys.modules[self.name]=package
            spec.loader.exec_module(package)
            importlib.import_module(self.name+".settings").configure_native(values)
            self.module=importlib.import_module(self.name+".app");self.app=self.module.app
            self.app.state.activate_critical_policy()
        except BaseException:
            self._remove()
            raise
    def _remove(self):
        for name in tuple(sys.modules):
            if name==self.name or name.startswith(self.name+"."):sys.modules.pop(name,None)
    def close(self):
        if self.module:self.module.close_native_runtime()
        self._remove();self.module=None
