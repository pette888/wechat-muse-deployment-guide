"""Explicit modes only. Run with isolated Python (-I -B)."""
from pathlib import Path
import asyncio
import sys


def main():
    if not sys.flags.isolated or not sys.dont_write_bytecode:
        return "USE_ISOLATED_PYTHON"
    sys.path.insert(0,str(Path(__file__).resolve().parent))
    from v6_direct import sample
    if sys.argv[1:]==["--simulate"]:
        sim=sample()
        sim.set_online(True)
        print(sim.invoke("alpha.alerts",{}))
        print(sim.invoke("alpha.daily",{}))
        sim.set_online(False)
        return "SIMULATED_OFFLINE"
    if sys.argv[1:]==["--test-muse"]:
        from v6_link import test_muse
        return asyncio.run(test_muse())
    return "USE_--simulate_OR_--test-muse"


if __name__=="__main__":
    try:
        status=main()
    except Exception:
        status="STOPPED_SAFELY"
    print(status)
    sys.exit(0 if status in {"QUERY_RETURNED","SIMULATED_OFFLINE"} else 2)
