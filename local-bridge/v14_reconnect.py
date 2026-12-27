"""One reversible setting. No executing patches or values supplied by a sender."""
import threading
import time

from release_policy import key
from release_runtime import Sealed

DEFAULT=25
EXTENDED=40
PROFILE='reconnect-policy.json'


def encoded(seconds):
    if type(seconds) is not int or seconds not in (DEFAULT,EXTENDED):
        raise ValueError('bad profile')
    return ('{"muse_reconnect_seconds":'+str(seconds)+'}\n').encode('ascii')


def seconds(path):
    try:
        if (path.resolve()==path and path.is_file() and path.stat().st_nlink==1 and path.stat().st_size<100
                and path.read_bytes()==encoded(EXTENDED)):
            return EXTENDED
    except (OSError,ValueError):
        pass
    return DEFAULT


class Evidence:
    """Only the live tray records a confirmed same-grant reconnect just after a full timeout."""
    def __init__(self,root,clock=time.time):
        self.root=root
        self.profile=root.parent/'maintenance'/PROFILE
        self.clock=clock
        self.lock=threading.Lock()
        self.pending=None

    def allowed(self,pair):
        if (self.root/'maintenance.off').exists() or (self.root/'disabled').exists():
            return False
        try:
            record=Sealed(self.root/'reconnect-consent.dpapi').load()
            return record==dict(grant=key(pair[0]),binding=pair[1])
        except (ValueError,TypeError,KeyError,OSError):
            return False

    def limit(self,pair):
        return seconds(self.profile) if self.allowed(pair) else DEFAULT

    def timeout(self,pair,started,cap):
        with self.lock:
            end=int(self.clock())
            if cap==DEFAULT and DEFAULT-1<=end-started<=DEFAULT+1:
                self.pending=(key(pair[0]),pair[1],started,end)

    def recovered(self,pair,pulse):
        if self.pending is None:
            return
        with self.lock:
            if self.pending is None:
                return
            grant,binding,started,end=self.pending
            self.pending=None
        now=int(self.clock())
        if (type(pulse) is not int or not end<pulse<=now<=started+EXTENDED-1 or
                (key(pair[0]),pair[1])!=(grant,binding) or not self.allowed(pair)):
            return
        try:
            store=Sealed(self.root/'reconnect-observed.dpapi')
            data=store.load() or dict(grant=grant,binding=binding,events=[])
            if data.get('grant')==grant and data.get('binding')==binding:
                data['events']=(data['events']+[dict(started=started,expired=end,online=pulse)])[-12:]
                store.save(data)
        except (ValueError,TypeError,KeyError,OSError,AttributeError):
            return
