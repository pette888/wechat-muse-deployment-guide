"""Separate interactive Windows pairing, shared by V13 and V14."""
from pathlib import Path
import sys

if __name__ == "__main__":
    sys.path.insert(0,str(Path(__file__).resolve().parent))

import release_runtime as runtime

ROOT = runtime.ROOT.parent.parent / "Muse-Alpha-V13-Release" / "private"


def main(args):
    if args==["--prepare"]:
        runtime.secure_folder(ROOT,create=True)
        return
    if args not in (["--pair"],["--check"]):
        raise ValueError("choose an explicit action")
    import v6_pair
    runtime.secure_folder(ROOT)
    with runtime.exclusive(ROOT):
        store = runtime.Sealed(ROOT/"device.dpapi")
        if store.path.exists():
            raise ValueError("already paired")
        v6_pair.main(store,title="Alpha V14 · 独立正式设备")


if __name__=="__main__":
    try:
        main(sys.argv[1:])
    except Exception:
        print("PAIRING_BLOCKED")
        sys.exit(2)
