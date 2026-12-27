"""Account-local ClawBot return path. No display names, text rules or credentials."""
import hashlib
import json
import re
from pathlib import Path
from bridge import read_small


def fingerprint(value):
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


class EchoFilter:
    def __init__(self, room_hash, raw_hash, lookup):
        if not all(isinstance(h,str) and re.fullmatch("[0-9a-f]{64}", h)
                   for h in (room_hash,raw_hash)):
            raise ValueError("invalid_echo_binding")
        self.room_hash = room_hash
        self.raw_hash = raw_hash
        self.lookup = lookup
        self.filtered = self.unresolved = 0

    @classmethod
    def load(cls, folder, client, verify):
        path = Path(folder) / "liuli-filter.json"
        if not path.exists():
            return None
        config = json.loads(read_small(path))
        # Bound lookup time without changing the main client's long-query timeout.
        from copy import copy
        local = copy(client)
        local.timeout = 3

        def lookup(room, ts):
            if verify() is False or local.account != client.account:
                return {}
            return local.query("messages", {"talker":room, "start":ts, "end":ts, "limit":50})
        return cls(config["roomHash"], config["rawHash"], lookup)

    def known(self, room, rawid):
        return (isinstance(room,str) and fingerprint(room) == self.room_hash
                and fingerprint(str(rawid)) == self.raw_hash)

    def skip(self, room, rawid, ts):
        if fingerprint(room) != self.room_hash:
            return False
        if self.known(room, rawid):
            self.filtered += 1
            return True
        try:
            data = self.lookup(room,ts)
            rows = data.get("items",data.get("messages"))
            if isinstance(rows,list):
                matches = [row for row in rows if isinstance(row,dict)
                           and row.get("server_id") is not None
                           and str(row["server_id"]) == rawid
                           and int(row["sent_at_unix_ms"]) // 1000 == ts]
                if len(matches) == 1:
                    sender = matches[0].get("sender_id")
                    if isinstance(sender,str) and sender.strip():
                        if sender != room:
                            return False
                        self.filtered += 1
                        return True
        except Exception:
            # A lookup failure must not break SSE or print an upstream error body.
            pass
        self.unresolved += 1
        return True
