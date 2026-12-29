"""V13 composition. No automatic startup, port, configuration lookup or credential discovery."""
import asyncio
import threading
import time

import release_runtime as runtime
from release_policy import key
from v13_feed import Feed, Journal
from v13_tools import Tools, Queries


class Connector:
    """Inject a dedicated account, journal and explicitly selected command list."""
    def __init__(self, client, verify, db, *, account, rooms, bot, enabled=("status",),
                 options=None, approve=None, clock=time.time):
        if client.account != account or not callable(verify):
            raise ValueError("account")
        journal, tools = Journal, Tools
        if options and "auto_rooms" in options:
            from v13_review import ReviewJournal, ReviewTools
            journal, tools = ReviewJournal, ReviewTools
        self.desk = journal(account, rooms, bot, db, clock, options=options)
        self.feed = Feed(self.desk, client, verify, recover=self.desk.options.get("recover",False))
        self.tools = tools(Queries(self.feed), enabled, approve)

    def close(self):
        self.tools.online.clear()
        self.feed.stop.set()
        with self.desk.lock:
            if hasattr(self.desk, "lease"):
                self.desk.lease = None
        self.tools.reader.media.close()

    async def serve(self, identity, *, owner):
        """Integration boundary for a separately provisioned Gadget. No default identity."""
        class Pinned:
            def validate(inner, record):
                runtime.device(record)
                if owner != key(record["node"],record["session"],record["vm"]):
                    raise ValueError("wrong device")
                if self.desk.options.get("notify") and record["session"] != self.desk.options["target"]:
                    raise ValueError("wrong session")
                return record

            def load(inner):
                return inner.validate(identity.load())

            def save(inner, value):
                if not (value.get("rotating") or value.get("revoked")):
                    inner.validate(value)
                identity.save(value)

        if "auto_rooms" in self.desk.options and self.desk.pipeline is None:
            raise ValueError("automatic review requires Magpie")
        pinned = Pinned()
        pinned.load()
        self.feed.check()
        workers = [threading.Thread(target=job,daemon=True) for job in (self.feed.run,self.feed.maintain)]
        try:
            for worker in workers:
                worker.start()
            self.workers = tuple(workers)
            await runtime.supervise(self.feed,pinned,self.desk.options.get("notify",False),
                                    None,tools=self.tools)
            if self.feed.changed or self.desk.failed:
                raise RuntimeError("policy or storage needs review")
        finally:
            self.close()
            for worker in workers:
                if worker.ident is not None:
                    await asyncio.to_thread(worker.join, 2)
