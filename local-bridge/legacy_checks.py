"""Run synthetic cases against the operator-supplied, reviewed Git V20/V21 Python readers, never an app."""
from pathlib import Path
import re
import subprocess
import sys
from types import ModuleType
import unittest

if __name__!="__main__" or not sys.flags.isolated or not sys.dont_write_bytecode:
    raise SystemExit("Use python -I -B legacy_checks.py TRUSTED_REPO V20|V21 FULL_COMMIT")
sources = here
repo,version,pin = sys.argv[1:]
if version not in ("V20","V21") or not re.fullmatch("[0-9a-f]{40}",pin):
    raise SystemExit("Use a verified 40-digit commit for a local, trusted V20/V21 source tree")
def commit(*args):
    return subprocess.check_output(["git","--no-replace-objects","--no-optional-locks","-C",repo,*args])
if commit("rev-parse","--verify","refs/tags/"+version+"^{commit}").decode().strip()!=pin:
    raise SystemExit("Tag and reviewed source commit differ")
def read(name):
    return commit("cat-file","blob",pin+":"+name+".py")
old = {n:read(n) for n in ("digest","v13_scheduled","v13_local","v13_resident",
                            "v13_feed","v13_tools","v13_review","v13_connector",
                            "release_policy","release_source","release_runtime")}
denied = []
def audit(event,args):
    if (event.startswith("socket.") or event in ("subprocess.Popen","os.system","os.startfile")
            or event=="sqlite3.connect" and not args[0].startswith("file:")
            or event=="open" and isinstance(args[0],str)
            and (args[0].endswith((".dpapi",".bin",".db")) or "\\private\\" in args[0].lower())):
        denied.append(event)
        raise RuntimeError("offline only")
sys.addaudithook(audit)
sys.path[:0] = [str(here),str(Path(sources).resolve())]
import test_v14_rollback as tests
# Retain the V14 migration functions and fixtures. Load only old library modules
# under their usual names, so make and query exercise the exact historic code.
import v13_review, v13_local
def legacy(name):
    module = ModuleType(name)
    module.__file__ = version+"/"+name+".py"
    sys.modules[name] = module
    exec(compile(old[name],module.__file__,"exec"),module.__dict__)
    return module
v14_modules = {n:sys.modules[n] for n in old if n in sys.modules}
for name in ("digest","release_policy","release_source","release_runtime","v13_feed",
             "v13_tools","v13_review","v13_connector","v13_local","v13_resident","v13_scheduled"):
    legacy(name)
legacy_modules = {n:sys.modules[n] for n in old}
sys.modules.update(v14_modules)
def open_legacy(*a,**kw):
    sys.modules.update(legacy_modules)
    try:
        return legacy_modules["v13_resident"].make(*a,**kw)
    finally:
        sys.modules.update(v14_modules)
tests.RollbackCases.legacy_make = staticmethod(open_legacy)
tests.RollbackCases.legacy_reader = legacy_modules["v13_scheduled"].ScheduledDigest
suite = unittest.defaultTestLoader.loadTestsFromTestCase(tests.RollbackCases)
result = unittest.TextTestRunner(verbosity=1).run(suite)
print(version,pin[:9],"blocked attempts",len(denied))
sys.exit(int(not result.wasSuccessful() or bool(denied)))
