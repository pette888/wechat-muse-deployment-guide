"""每个已选账号单独使用一个库。只索引收到的推送，不访问网络和微信文件。"""
from contextlib import contextmanager
from datetime import date, datetime
import hashlib
from pathlib import Path
import re
import sqlite3
import time

DAY = 86400
PRIVATE = re.compile(
    r"验证码|验证代码|动态口令|动态码|校验码|安全码|登录码|取件码|授权码|密码|密钥|"
    r"\b(?:otp|passcode|password|bearer|verification code|security code|login code|"
    r"access_token|api[_-]?key)\b|^\s*\d{4,8}\s*$", re.I)
RULES = [
    ("紧急", re.compile(r"紧急|尽快|务必|立刻|马上回复|请速|急需|urgent", re.I)),
    ("截止与提交", re.compile(r"截止|截至|提交|上交|交作业|交报告|报名|deadline|\bddl\b", re.I)),
    ("会议与安排", re.compile(r"开会|会议|组会|答辩|考试|上课|调课|停课|面试|预约|集合|改期|meeting", re.I)),
    ("待办与通知", re.compile(r"通知|请确认|请回复|记得|提醒|请于|别忘|待办|作业|@所有人|@全体成员")),
]


def _short(value, size=64):
    return " ".join(str(value or "").split())[:size]


def _number(num, low, high):
    if type(num) is not int or not low <= num <= high:
        raise ValueError("invalid_number")
    return num


class Digest:
    @staticmethod
    def _review_id(room,rawid):
        # A reserved prefix outside Alpha's server-ID alphabet. Also derivable
        # from a revoke when the resident or its heartbeat is unavailable.
        return "~"+hashlib.sha256((room+"\0"+rawid).encode()).hexdigest()

    def __init__(self, path: Path, echo=None):
        self.path = Path(path)
        self.echo = echo
        self.hidden_id = 0
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self._db() as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS notes (
                    id INTEGER PRIMARY KEY AUTOINCREMENT, rawid TEXT NOT NULL UNIQUE,
                    talker TEXT, name TEXT, sender TEXT, timestamp INTEGER NOT NULL,
                    day TEXT, text TEXT, category TEXT NOT NULL, expiry INTEGER NOT NULL);
                CREATE INDEX IF NOT EXISTS day_index ON notes(day, timestamp);
                CREATE INDEX IF NOT EXISTS expiry_index ON notes(expiry);
                CREATE TABLE IF NOT EXISTS withdrawn (rawid TEXT PRIMARY KEY, expiry INTEGER);
                CREATE INDEX IF NOT EXISTS withdrawn_index ON withdrawn(expiry);
            """)
            self._expire(db, int(time.time()))
            # Hide the confirmed pre-upgrade loopback without rewriting any row.
            # AUTOINCREMENT keeps this id stable across normal expiry/revocation.
            if echo is not None:
                for row in db.execute("SELECT id,talker,rawid FROM notes"):
                    if echo.known(row["talker"], row["rawid"]):
                        self.hidden_id = row["id"]
                        break

    @contextmanager
    def _db(self):
        db = sqlite3.connect(self.path, timeout=5)
        try:
            db.row_factory = sqlite3.Row
            db.execute("PRAGMA secure_delete = ON")
            with db:
                yield db
        finally:
            db.close()

    @staticmethod
    def _expire(db, now):
        db.execute("DELETE FROM notes WHERE expiry<=?", (now,))
        db.execute("DELETE FROM withdrawn WHERE expiry<=?", (now,))

    rules = RULES

    def prepare(self, db, op):
        """Install a per-query projection after expiry and before pagination."""
        return {}

    def ingest(self, event: dict) -> bool:
        """调用方选择账号。只有首次收到重要消息时才要求发出提醒。"""
        kind = event.get("event")
        rawid = str(event.get("rawid") or "").strip()
        if not rawid or len(rawid) > 256 or kind not in ("message.new", "message.revoke"):
            return False
        now = int(time.time())
        if kind == "message.revoke":
            with self._db() as db:
                self._expire(db, now)
                db.execute("DELETE FROM notes WHERE rawid=?", (rawid,))
                if isinstance(event.get("sessionId"),str):
                    db.execute("DELETE FROM notes WHERE rawid=?", (self._review_id(event["sessionId"],rawid),))
                # 与原始消息乱序抵达时，保留无正文的撤回标记，防止重放复活。
                db.execute("INSERT OR IGNORE INTO withdrawn VALUES (?,?)", (rawid, now + 90 * DAY))
            return False
        value = event.get("content")
        room = event.get("sessionId")
        if not isinstance(value, str) or not isinstance(room, str) or not 0 < len(room) <= 256:
            return False
        try:
            ts = int(event.get("timestamp"))
        except (TypeError, ValueError, OverflowError):
            return False
        if ts < now - 90 * DAY or ts > now + 300 or not value.strip() or PRIVATE.search(value):
            return False
        if self.echo is not None and self.echo.skip(room, rawid, ts):
            return False
        body = " ".join(re.sub(r"https?://\S+", "[链接]", value, flags=re.I).split())
        category, start = "", 0
        for label, pattern in self.rules:
            matched = pattern.search(body)
            if matched:
                category, start = label, max(0, matched.start() - 60)
                break
        expiry = ts + (90 if category else 7) * DAY
        if expiry <= now:
            return False
        excerpt = ("…" if start else "") + body[start:start+180]
        if len(body) > start + 180:
            excerpt += "…"
        day = datetime.fromtimestamp(ts).date().isoformat()
        sender = _short(event.get("sourceName"))
        name = _short(event.get("groupName")) or (room if event.get("sessionType") == "group" else sender or room)
        with self._db() as db:
            self._expire(db, now)
            if db.execute("SELECT 1 FROM withdrawn WHERE rawid IN (?,?)",
                          (rawid,self._review_id(room,rawid))).fetchone():
                return False
            cur = db.execute("""
                INSERT OR IGNORE INTO notes(rawid,talker,name,sender,timestamp,day,text,category,expiry)
                VALUES(?,?,?,?,?,?,?,?,?)
            """, (rawid, room, name, sender, ts, day, excerpt, category, expiry))
            return bool(category) and cur.rowcount == 1

    def _review_page(self, tokens, rawids):
        """Indexed audit of one bounded page. Never use note text as source material."""
        ids = tokens+rawids
        with self._db() as db:
            revoked = {r[0] for r in db.execute(
                "SELECT rawid FROM withdrawn WHERE rawid IN ("+",".join("?"*len(rawids))+")",rawids)}
            notes = {r["rawid"]:r for r in db.execute(
                """SELECT id,rawid,talker,name,sender,timestamp,day,expiry,
                          (typeof(text)='text' AND length(trim(text))>0) AS has_body,
                          CASE WHEN substr(rawid,1,1)='~' AND length(text)<=181 THEN text END AS text
                   FROM notes WHERE rawid IN ("""+",".join("?"*len(ids))+")",ids)}
        return notes,revoked

    @staticmethod
    def _review_excerpt(text):
        body = " ".join(re.sub(r"https?://\S+", "[链接]", text, flags=re.I).split())
        return body[:180]+("…" if len(body)>180 else "")

    def _withdraw_review(self,room,rawid,ts,alias,current):
        # A history replacement proves withdrawal only inside this room.
        # The unsalted raw ID alone must never suppress another conversation.
        token = self._review_id(room,rawid)
        with self._db() as db:
            db.execute("""DELETE FROM notes WHERE timestamp=? AND
                         ((rawid=? AND talker=? AND name=?) OR (rawid=? AND talker=?))""",
                       (ts,token,alias,alias,rawid,room))
            db.execute("INSERT OR IGNORE INTO withdrawn VALUES (?,?)",(token,ts+90*DAY))
            current()

    def _store_review(self, room, rawid, ts, alias, sender, text, current, *, restore_id=None):
        """Local resident only. Never accept an event flag or caller-supplied display name."""
        now = int(time.time())
        if (not re.fullmatch(r"r[1-9][0-9]*",alias) or sender and not re.fullmatch("[0-9a-f]{16}",sender)
                or not re.fullmatch("[a-zA-Z0-9_-]{1,128}",rawid)
                or not now-7*DAY<ts<=now+60 or type(text) is not str):
            raise ValueError("invalid review")
        excerpt = self._review_excerpt(text)
        idx = None
        day = datetime.fromtimestamp(ts).date().isoformat()
        token = self._review_id(room,rawid)
        with self._db() as db:
            self._expire(db,now)
            if db.execute("SELECT 1 FROM withdrawn WHERE rawid IN (?,?)",(rawid,token)).fetchone():
                raise ValueError("withdrawn")
            if excerpt:
                # Keep the original cursor if the tray indexed this row before the upgrade.
                db.execute("UPDATE notes SET rawid=?,talker=? WHERE rawid=? AND talker=? AND timestamp=?",
                           (token,alias,rawid,room,ts))
                cur = db.execute("""
                    INSERT INTO notes(id,rawid,talker,name,sender,timestamp,day,text,category,expiry)
                    VALUES(?,?,?,?,?,?,?,?,'',?)
                    ON CONFLICT(rawid) DO UPDATE SET talker=excluded.talker,name=excluded.name,
                        sender=excluded.sender,timestamp=excluded.timestamp,day=excluded.day,
                        text=excluded.text,category='',expiry=excluded.expiry
                    WHERE (notes.talker=excluded.talker AND notes.timestamp=excluded.timestamp AND ? IS NULL)
                       OR notes.id=?
                """,(restore_id,token,alias,alias,sender,ts,day,excerpt,ts+7*DAY,restore_id,restore_id))
                if cur.rowcount!=1:
                    raise ValueError("conflicting message")
                idx = db.execute("SELECT id FROM notes WHERE rawid=?",(token,)).fetchone()[0]
            else:
                db.execute("DELETE FROM notes WHERE (rawid=? AND talker=? AND timestamp=?) OR rawid=?",
                           (rawid,room,ts,token))
            current()  # Abort the transaction on a concurrent revoke or grant change.
        return excerpt,idx

    def query(self, op: str, params: dict) -> dict:
        keys = {"alerts": {"after"}, "recent": {"after"}, "daily": {"date", "offset"},
                "memory": {"keyword", "offset"}}
        if op not in keys or not isinstance(params, dict) or set(params) - keys[op] - {"limit"}:
            raise ValueError("invalid_query")
        limit = _number(params.get("limit", 20), 1, 50)
        after = _number(params.get("after", 0), 0, 2**63 - 1)
        offset = _number(params.get("offset", 0), 0, 2**31 - 1)
        extra = {}
        order = "timestamp DESC, id DESC"
        if op in ("alerts", "recent"):
            where, args, order = "id>?", (after,), "id ASC"
            if op == "alerts":
                where += " AND category<>''"
        elif op == "memory":
            word = params.get("keyword", "")
            if not isinstance(word, str) or len(word) > 128:
                raise ValueError("invalid_keyword")
            where = "category<>'' AND instr(lower(text||' '||name||' '||sender||' '||category),lower(?))>0"
            args = (word.strip(),)
        else:
            day = params.get("date", date.today().isoformat())
            if not isinstance(day, str) or date.fromisoformat(day).isoformat() != day:
                raise ValueError("invalid_date")
            where, args = "day=?", (day,)
            order = "(category<>'') DESC, timestamp DESC, id DESC"
        if self.hidden_id:
            where += " AND id<>?"
            args += (self.hidden_id,)
        with self._db() as db:
            self._expire(db, int(time.time()))
            extra.update(self.prepare(db,op))
            if op == "daily":
                verified = getattr(self,"verified_only",False)
                own = "coalesce(sum(owner_row),0)" if verified else "0"
                total, rooms, mine = db.execute(
                    f"SELECT count(*),count(DISTINCT talker),{own} FROM notes WHERE {where}", args).fetchone()
                if verified:
                    # Keep the actionable prefix intact even on a page full of group traffic.
                    order = "(category<>'') DESC, owner_row DESC, timestamp DESC, id DESC"
                    extra["selfCount"] = mine
                cats = dict(db.execute(f"""SELECT category,count(*) FROM notes
                    WHERE {where} AND category<>'' GROUP BY category ORDER BY count(*) DESC""", args))
                important = sum(cats.values())
                summary = f"{day} 收录 {rooms} 个会话的 {total} 条摘录，标出 {important} 条待核实事项。"
                if cats:
                    summary += "、".join(f"{c} {n} 条" for c, n in cats.items()) + "。"
                extra.update(date=day, total=total, important=important, conversations=rooms,
                             categories=cats, summary=summary)
            # SQL 片段仅由以上固定分支提供，所有外部值都以参数绑定。
            rows = db.execute(f"""SELECT id, rawid, talker, name, sender, timestamp, text, category
                FROM notes WHERE {where} ORDER BY {order} LIMIT ? OFFSET ?""",
                              (*args, limit + 1, offset)).fetchall()
        items = [dict(row) for row in rows[:limit]]
        if op in ("alerts", "recent"):
            extra["nextAfter"] = items[-1]["id"] if items else after
            if len(rows) <= limit:
                extra["nextAfter"] = max(extra["nextAfter"], self.hidden_id)
        else:
            extra["nextOffset"] = offset + len(items)
        return dict(items=items, count=len(items), hasMore=len(rows) > limit,
                    coverage="仅统计启动订阅后实际收到且保留的文字摘录。过滤及断线可能遗漏。"
                             "普通摘录保留 7 天，规则命中项保留 90 天。仅作线索，需核实原文。",
                    **extra)
