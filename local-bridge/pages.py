"""Large results are split after sanitization. No persisted server cache."""
from collections import OrderedDict
import json
import secrets
import time

from alpha_client import AlphaError

CHARS=15000
MAX_SIZE=32*1024*1024

class Pages:
    def __init__(self):
        self.entries=OrderedDict()

    def prune(self):
        now=time.monotonic()
        for key,(_,expires,_) in list(self.entries.items()):
            if expires<=now:
                del self.entries[key]

    def encode(self,obj,chunked):
        text=json.dumps(obj,ensure_ascii=False,allow_nan=False,separators=(",",":"))
        size=len(text.encode())
        if size<=100000:
            return obj
        if not chunked:
            raise AlphaError("REDUCE_LIMIT")
        if size>MAX_SIZE:
            raise AlphaError("TOO_LARGE")
        self.prune()
        while self.entries and (len(self.entries)>=6 or
                sum(s for _,_,s in self.entries.values())+size>MAX_SIZE*2):
            self.entries.popitem(last=False)
        key=secrets.token_hex(16)
        self.entries[key]=(text,time.monotonic()+900,size)
        return self.read({"ref":key})

    def read(self,p):
        if set(p)-{"ref","offset"}:
            raise ValueError()
        self.prune()
        key,offset=p.get("ref"),p.get("offset",0)
        if not isinstance(key,str) or key not in self.entries:
            raise AlphaError("PAGE_EXPIRED")
        text,_,size=self.entries[key]
        if type(offset)!=int or not 0<=offset<len(text):
            raise ValueError()
        end=min(offset+CHARS,len(text))
        self.entries[key]=(text,time.monotonic()+900,size)
        self.entries.move_to_end(key)
        return dict(encoding="json-part",ref=key,offset=offset,total=len(text),
                    nextOffset=end,hasMore=end<len(text),text=text[offset:end])
