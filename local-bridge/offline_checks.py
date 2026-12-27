"""Run the regression suites with outbound sockets, DNS and public listeners denied."""
from pathlib import Path
import sys
import socket
import unittest

if __name__=="__main__":
    if not sys.flags.isolated or not sys.dont_write_bytecode:
        sys.exit("Use -I -B")
    here=Path(__file__).resolve().parent
    attempts=[]
    def offline(event,args):
        if event in ("socket.connect","socket.sendto","socket.getaddrinfo",
                     "socket.gethostbyname","socket.gethostbyaddr","socket.bind"):
            # Windows asyncio uses a local loopback socket pair to wake a waiting event loop.
            if event in ("socket.bind","socket.connect") and isinstance(args[1],tuple) and \
                  args[1][0]=="127.0.0.1" and sys._getframe(1).f_code is getattr(socket.socketpair,"__code__",None):
                if event=="socket.bind" and args[1][1]!=0:
                    raise RuntimeError("unexpected port")
                if event=="socket.connect" and args[1]!=sys._getframe(1).f_locals["lsock"].getsockname():
                    raise RuntimeError("unexpected peer")
                return
            attempts.append(event)
            raise RuntimeError("network forbidden")
    sys.addaudithook(offline)
    loader=unittest.TestLoader()
    sys.path.insert(0,str(here))
    if len(sys.argv)==1:
        suite=loader.discover(str(here))
    elif sys.argv[1:] == ["--sdk"]:
        suite=loader.loadTestsFromNames(["v6_sdk_checks","release_sdk_checks","v13_sdk_checks"])
    else:
        sys.exit(2)
    result=unittest.TextTestRunner(verbosity=1).run(suite)
    print("Offline audit blocked attempts:",len(attempts))
    sys.exit(int(not result.wasSuccessful() or bool(attempts)))
