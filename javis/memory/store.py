"""状态库（SQLite）：观察时间线 + 主动建议/反馈 + 会话消息（FTS5 全文检索）+ 日报 + KV。

会话检索沿用 Hermes 的做法：所有对话原文存进 SQLite，用 FTS5 检索、返回原始消息，
可以在命中的会话里前后翻看，不调用 LLM。中文用 trigram 分词（≥3 字），更短的词退回 LIKE。
"""
from __future__ import annotations

import json
import sqlite3
import threading
import time
from pathlib import Path

from .activity import Activity

_SCHEMA = """
CREATE TABLE IF NOT EXISTS activities (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    app TEXT, title TEXT, start REAL, end REAL,
    blocked INTEGER DEFAULT 0, screenshots TEXT, screen_text TEXT, summary TEXT
);
CREATE INDEX IF NOT EXISTS idx_act_start ON activities(start);
CREATE TABLE IF NOT EXISTS suggestions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts REAL, trigger TEXT, message TEXT, score REAL,
    delivered INTEGER, feedback INTEGER   -- feedback: 1 有用 / -1 没用 / NULL 未反馈
);
CREATE TABLE IF NOT EXISTS sessions (
    id TEXT PRIMARY KEY, channel TEXT, started REAL, title TEXT
);
CREATE TABLE IF NOT EXISTS messages (
    id INTEGER PRIMARY KEY AUTOINCREMENT, session_id TEXT, ts REAL, role TEXT, content TEXT
);
CREATE INDEX IF NOT EXISTS idx_msg_session ON messages(session_id, id);
CREATE VIRTUAL TABLE IF NOT EXISTS messages_fts USING fts5(
    content, content='messages', content_rowid='id', tokenize='trigram'
);
CREATE TRIGGER IF NOT EXISTS messages_ai AFTER INSERT ON messages BEGIN
    INSERT INTO messages_fts(rowid, content) VALUES (new.id, new.content);
END;
CREATE TABLE IF NOT EXISTS daily_summary (day TEXT PRIMARY KEY, content TEXT, ts REAL);
CREATE TABLE IF NOT EXISTS kv (key TEXT PRIMARY KEY, value TEXT);
"""


def _fmt(ts: float) -> str:
    return time.strftime("%Y-%m-%d %H:%M", time.localtime(ts))


class Store:
    def __init__(self, path: Path):
        path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self.db = sqlite3.connect(str(path), check_same_thread=False)
        self.db.row_factory = sqlite3.Row
        self.db.executescript(_SCHEMA)

    def _exec(self, sql: str, args: tuple = ()) -> sqlite3.Cursor:
        with self._lock:
            cur = self.db.execute(sql, args)
            self.db.commit()
            return cur

    def _query(self, sql: str, args: tuple = ()) -> list[sqlite3.Row]:
        with self._lock:
            return self.db.execute(sql, args).fetchall()

    # ---- activities -------------------------------------------------------
    def add_activity(self, a: Activity) -> int:
        cur = self._exec(
            "INSERT INTO activities(app,title,start,end,blocked,screenshots,screen_text) VALUES (?,?,?,?,?,?,?)",
            (a.app, a.title, a.start, a.end, int(a.blocked), json.dumps(a.screenshots), a.screen_text))
        a.id = cur.lastrowid
        return a.id

    @staticmethod
    def _row_to_activity(r: sqlite3.Row) -> Activity:
        return Activity(r["app"], r["title"], r["start"], r["end"], bool(r["blocked"]),
                        json.loads(r["screenshots"] or "[]"), r["screen_text"] or "", r["id"])

    def recent_activities(self, seconds: float, now: float | None = None) -> list[Activity]:
        now = now or time.time()
        return self.activities_between(now - seconds, now)

    def activities_between(self, start: float, end: float, keyword: str = "") -> list[Activity]:
        sql = "SELECT * FROM activities WHERE end >= ? AND start <= ?"
        args: list = [start, end]
        if keyword:
            sql += " AND blocked = 0 AND (app LIKE ? OR title LIKE ? OR screen_text LIKE ?)"
            args += [f"%{keyword}%"] * 3
        return [self._row_to_activity(r) for r in self._query(sql + " ORDER BY start", tuple(args))]

    # ---- suggestions & feedback ------------------------------------------
    def add_suggestion(self, trigger: str, message: str, score: float, delivered: bool) -> int:
        return self._exec("INSERT INTO suggestions(ts,trigger,message,score,delivered) VALUES (?,?,?,?,?)",
                          (time.time(), trigger, message, score, int(delivered))).lastrowid

    def last_delivered(self) -> sqlite3.Row | None:
        rows = self._query("SELECT * FROM suggestions WHERE delivered=1 ORDER BY ts DESC LIMIT 1")
        return rows[0] if rows else None

    def set_feedback(self, suggestion_id: int, value: int) -> None:
        self._exec("UPDATE suggestions SET feedback=? WHERE id=?", (value, suggestion_id))

    def feedback_stats(self) -> dict[str, tuple[int, int]]:
        """每个触发器的 (有用数, 没用数)，供决策层自适应调整权重。"""
        rows = self._query("SELECT trigger, SUM(feedback=1) up, SUM(feedback=-1) down"
                           " FROM suggestions WHERE feedback IS NOT NULL GROUP BY trigger")
        return {r["trigger"]: (r["up"] or 0, r["down"] or 0) for r in rows}

    def delivered_since(self, since: float) -> list[sqlite3.Row]:
        return self._query("SELECT * FROM suggestions WHERE delivered=1 AND ts>=? ORDER BY ts", (since,))

    # ---- sessions & messages ------------------------------------------------
    def create_session(self, session_id: str, channel: str, title: str = "") -> None:
        self._exec("INSERT OR IGNORE INTO sessions(id,channel,started,title) VALUES (?,?,?,?)",
                   (session_id, channel, time.time(), title))

    def add_message(self, session_id: str, role: str, content: str) -> int:
        return self._exec("INSERT INTO messages(session_id,ts,role,content) VALUES (?,?,?,?)",
                          (session_id, time.time(), role, content)).lastrowid

    def session_transcript(self, session_id: str, limit: int = 40) -> list[dict]:
        rows = self._query("SELECT id, ts, role, content FROM messages WHERE session_id=? ORDER BY id DESC LIMIT ?",
                           (session_id, limit))
        return [dict(r) for r in reversed(rows)]

    def search_messages(self, query: str, limit: int = 10, exclude_session: str | None = None) -> list[dict]:
        q = query.strip()
        if not q:
            return []
        if len(q) >= 3:
            sql = ("SELECT m.id, m.session_id, m.ts, m.role,"
                   " snippet(messages_fts, 0, '【', '】', '…', 24) AS snippet"
                   " FROM messages_fts JOIN messages m ON m.id = messages_fts.rowid"
                   " WHERE messages_fts MATCH ?")
            args: list = ['"' + q.replace('"', '""') + '"']
        else:  # trigram 至少需要 3 个字符，短词退回 LIKE
            sql = ("SELECT id, session_id, ts, role, substr(content, max(1, instr(content, ?) - 40), 120) AS snippet"
                   " FROM messages m WHERE content LIKE ?")
            args = [q, f"%{q}%"]
        if exclude_session:
            sql += " AND m.session_id != ?"
            args.append(exclude_session)
        sql += " ORDER BY m.ts DESC LIMIT ?"
        args.append(limit)
        return [{**dict(r), "time": _fmt(r["ts"])} for r in self._query(sql, tuple(args))]

    def scroll_session(self, session_id: str, around_id: int | None = None, before: int = 4,
                       after: int = 4) -> list[dict]:
        if around_id is None:
            rows = self._query("SELECT id, ts, role, content FROM messages WHERE session_id=? ORDER BY id LIMIT ?",
                               (session_id, before + after + 1))
        else:
            rows = self._query(
                "SELECT * FROM (SELECT id, ts, role, content FROM messages WHERE session_id=? AND id<?"
                " ORDER BY id DESC LIMIT ?) UNION ALL"
                " SELECT id, ts, role, content FROM (SELECT id, ts, role, content FROM messages"
                " WHERE session_id=? AND id>=? ORDER BY id LIMIT ?) ORDER BY id",
                (session_id, around_id, before, session_id, around_id, after + 1))
        return [{"id": r["id"], "time": _fmt(r["ts"]), "role": r["role"], "content": r["content"]} for r in rows]

    # ---- daily summary & kv ---------------------------------------------------
    def save_summary(self, day: str, content: str) -> None:
        self._exec("INSERT OR REPLACE INTO daily_summary VALUES (?,?,?)", (day, content, time.time()))

    def kv_get(self, key: str, default: str | None = None) -> str | None:
        rows = self._query("SELECT value FROM kv WHERE key=?", (key,))
        return rows[0]["value"] if rows else default

    def kv_set(self, key: str, value: str) -> None:
        self._exec("INSERT OR REPLACE INTO kv VALUES (?,?)", (key, value))
