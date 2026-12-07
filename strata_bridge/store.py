# Strata Bridge, by Hex (github.com/hexsai), for Strata.
# Apache License 2.0: keep LICENSE and NOTICE with any copy that uses this code. See LEGAL.md.
"""The bridge's memory: Discord messages waiting to be read, shared notes, and a record
of everything each AI did. One SQLite file, nothing to install."""
from __future__ import annotations

import json
import re
import sqlite3
import threading
import time
from dataclasses import dataclass
from pathlib import Path

FILE_TAG = 0x686578          # SQLite application_id: marks the file as a bridge database
SCHEMA = 1


def now() -> int:
    return int(time.time())


@dataclass
class Message:
    id: str
    channel_id: str
    channel: str
    author_id: str
    author: str
    content: str
    created_at: int
    to_bot: bool
    reply_to: str | None = None
    attachments: tuple[str, ...] = ()
    seq: int = 0

    def public(self) -> dict:
        out = {"id": self.id, "channel_id": self.channel_id, "channel": self.channel,
               "author_id": self.author_id, "author": self.author, "text": self.content,
               "sent_at": self.created_at, "for_you": self.to_bot}
        if self.reply_to:
            out["reply_to"] = self.reply_to
        if self.attachments:
            out["attachments"] = list(self.attachments)
        return out


@dataclass
class Note:
    id: int
    by: str
    text: str
    tags: tuple[str, ...]
    created_at: int
    to: str | None = None
    read_at: int | None = None

    def public(self) -> dict:
        out = {"id": self.id, "by": self.by, "text": self.text, "saved_at": self.created_at}
        if self.tags:
            out["tags"] = list(self.tags)
        if self.to:
            out["to"] = self.to
        return out


def clean_tags(tags) -> tuple[str, ...]:
    if not tags:
        return ()
    if isinstance(tags, str):
        tags = re.split(r"[,\s]+", tags)
    seen = []
    for t in tags:
        t = re.sub(r"[^a-z0-9_-]", "", str(t).strip().lower().lstrip("#"))[:32]
        if t and t not in seen:
            seen.append(t)
    return tuple(seen[:12])


def search_terms(query: str) -> str | None:
    """Plain words for FTS5: every word must appear, and the last can be the start of a word."""
    words = re.findall(r"[\w']+", query.lower())[:12]
    if not words:
        return None
    return " ".join(f'"{w}"' for w in words[:-1]) + (" " if len(words) > 1 else "") + f'"{words[-1]}"*'


class Store:
    def __init__(self, path: str | Path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.lock = threading.Lock()
        self.db = sqlite3.connect(self.path, check_same_thread=False, isolation_level=None)
        self.db.row_factory = sqlite3.Row
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.execute("PRAGMA synchronous=NORMAL")
        self.db.execute("PRAGMA foreign_keys=ON")
        self.fts = self._has_fts()
        self.me = ""            # the bot's own user id, once it's on Discord: its own replies aren't news
        self._setup()

    def _has_fts(self) -> bool:
        try:
            self.db.execute("CREATE VIRTUAL TABLE IF NOT EXISTS temp._probe USING fts5(x)")
            self.db.execute("DROP TABLE temp._probe")
            return True
        except sqlite3.OperationalError:
            return False

    def _setup(self) -> None:
        tag = self.db.execute("PRAGMA application_id").fetchone()[0]
        if tag not in (0, FILE_TAG):
            raise RuntimeError(f"{self.path} belongs to some other program; pick another `database` file")
        with self.lock:
            self.db.executescript(f"""
                PRAGMA application_id = {FILE_TAG};
                CREATE TABLE IF NOT EXISTS messages (
                    seq INTEGER PRIMARY KEY AUTOINCREMENT,
                    id TEXT NOT NULL UNIQUE,
                    channel_id TEXT NOT NULL, channel TEXT NOT NULL DEFAULT '',
                    author_id TEXT NOT NULL, author TEXT NOT NULL DEFAULT '',
                    content TEXT NOT NULL DEFAULT '', created_at INTEGER NOT NULL,
                    to_bot INTEGER NOT NULL DEFAULT 0, reply_to TEXT, attachments TEXT NOT NULL DEFAULT '[]'
                );
                CREATE INDEX IF NOT EXISTS messages_created ON messages (created_at);
                CREATE TABLE IF NOT EXISTS cursors (client TEXT PRIMARY KEY, seq INTEGER NOT NULL);
                CREATE TABLE IF NOT EXISTS notes (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    by TEXT NOT NULL, text TEXT NOT NULL, tags TEXT NOT NULL DEFAULT '',
                    created_at INTEGER NOT NULL, to_client TEXT, read_at INTEGER, forgotten_at INTEGER
                );
                CREATE INDEX IF NOT EXISTS notes_to ON notes (to_client, read_at);
                CREATE TABLE IF NOT EXISTS actions (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    client TEXT NOT NULL, kind TEXT NOT NULL, detail TEXT NOT NULL DEFAULT '', at INTEGER NOT NULL
                );
                CREATE INDEX IF NOT EXISTS actions_client ON actions (client, kind, at);
                PRAGMA user_version = {SCHEMA};
            """)
            if self.fts:
                self.db.executescript("""
                    CREATE VIRTUAL TABLE IF NOT EXISTS notes_fts USING fts5(text, tags, content='notes', content_rowid='id');
                    CREATE TRIGGER IF NOT EXISTS notes_ai AFTER INSERT ON notes BEGIN
                        INSERT INTO notes_fts(rowid, text, tags) VALUES (new.id, new.text, new.tags);
                    END;
                    CREATE TRIGGER IF NOT EXISTS notes_ad AFTER DELETE ON notes BEGIN
                        INSERT INTO notes_fts(notes_fts, rowid, text, tags) VALUES ('delete', old.id, old.text, old.tags);
                    END;
                """)

    def close(self) -> None:
        self.db.close()

    def _rows(self, sql: str, args=()) -> list[sqlite3.Row]:
        with self.lock:
            return self.db.execute(sql, args).fetchall()

    def _run(self, sql: str, args=()) -> sqlite3.Cursor:
        with self.lock:
            return self.db.execute(sql, args)

    # ---- Discord messages ------------------------------------------------------ #

    def add_message(self, m: Message) -> bool:
        cur = self._run(
            """INSERT OR IGNORE INTO messages (id, channel_id, channel, author_id, author, content, created_at,
                                               to_bot, reply_to, attachments)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (m.id, m.channel_id, m.channel, m.author_id, m.author, m.content, m.created_at, int(m.to_bot),
             m.reply_to, json.dumps(list(m.attachments))))
        return cur.rowcount == 1

    def edit_message(self, message_id: str, content: str) -> None:
        self._run("UPDATE messages SET content = ? WHERE id = ?", (content, message_id))

    @staticmethod
    def _message(r: sqlite3.Row) -> Message:
        return Message(id=r["id"], channel_id=r["channel_id"], channel=r["channel"], author_id=r["author_id"],
                       author=r["author"], content=r["content"], created_at=r["created_at"],
                       to_bot=bool(r["to_bot"]), reply_to=r["reply_to"],
                       attachments=tuple(json.loads(r["attachments"] or "[]")), seq=r["seq"])

    def cursor(self, client: str) -> int:
        rows = self._rows("SELECT seq FROM cursors WHERE client = ?", (client,))
        if rows:
            return rows[0]["seq"]
        # A new AI starts at "now", not at the whole backlog.
        top = self._rows("SELECT COALESCE(MAX(seq), 0) AS top FROM messages")[0]["top"]
        self.set_cursor(client, top)
        return top

    def set_cursor(self, client: str, seq: int) -> None:
        self._run("INSERT INTO cursors (client, seq) VALUES (?, ?) "
                  "ON CONFLICT (client) DO UPDATE SET seq = MAX(seq, excluded.seq)", (client, seq))

    def unread(self, client: str, *, everything: bool = False, limit: int = 50) -> tuple[list[Message], int]:
        """Messages since this AI last looked. Returns them and how many more are waiting."""
        start = self.cursor(client)
        where = "seq > ? AND author_id != ?" + ("" if everything else " AND to_bot = 1")
        rows = self._rows(f"SELECT * FROM messages WHERE {where} ORDER BY seq LIMIT ?", (start, self.me, limit + 1))
        more = max(0, len(rows) - limit)
        return [self._message(r) for r in rows[:limit]], more

    def mark_read(self, client: str, upto_seq: int) -> None:
        self.set_cursor(client, upto_seq)

    def count_unread(self, client: str) -> int:
        start = self.cursor(client)
        return self._rows("SELECT COUNT(*) AS n FROM messages WHERE seq > ? AND to_bot = 1", (start,))[0]["n"]

    def latest_seq(self) -> int:
        return self._rows("SELECT COALESCE(MAX(seq), 0) AS top FROM messages")[0]["top"]

    def dm_history(self, user_id: str, limit: int, before: str | None = None) -> list[Message]:
        """The newest `limit` messages in a DM (both sides), or the ones just older than `before`."""
        sql, args = "SELECT * FROM messages WHERE channel_id = ?", [f"dm:{user_id}"]
        if before and before.isdigit():
            sql, args = sql + " AND CAST(id AS INTEGER) < ?", args + [int(before)]
        rows = self._rows(sql + " ORDER BY CAST(id AS INTEGER) DESC LIMIT ?", (*args, limit))
        return [self._message(r) for r in reversed(rows)]

    # ---- shared notes ---------------------------------------------------------- #

    def save_note(self, by: str, text: str, tags=(), to: str | None = None) -> int:
        cur = self._run("INSERT INTO notes (by, text, tags, created_at, to_client) VALUES (?, ?, ?, ?, ?)",
                        (by, text, " ".join(clean_tags(tags)), now(), to))
        return cur.lastrowid

    @staticmethod
    def _note(r: sqlite3.Row) -> Note:
        return Note(id=r["id"], by=r["by"], text=r["text"], tags=tuple(t for t in r["tags"].split() if t),
                    created_at=r["created_at"], to=r["to_client"], read_at=r["read_at"])

    def search_notes(self, query: str, limit: int = 10, by: str | None = None) -> list[Note]:
        extra, args = ("AND n.by = ?", [by]) if by else ("", [])
        terms = search_terms(query)
        if terms is None:
            return self.recent_notes(limit, by)
        if self.fts:
            rows = self._rows(
                f"""SELECT n.* FROM notes_fts f JOIN notes n ON n.id = f.rowid
                    WHERE notes_fts MATCH ? AND n.to_client IS NULL AND n.forgotten_at IS NULL {extra}
                    ORDER BY bm25(notes_fts), n.id DESC LIMIT ?""", [terms, *args, limit])
        else:
            words = re.findall(r"[\w']+", query.lower())
            like = " AND ".join("(lower(n.text) LIKE ? OR n.tags LIKE ?)" for _ in words)
            wargs = [x for w in words for x in (f"%{w}%", f"%{w}%")]
            rows = self._rows(f"""SELECT n.* FROM notes n WHERE {like} AND n.to_client IS NULL
                                  AND n.forgotten_at IS NULL {extra} ORDER BY n.id DESC LIMIT ?""",
                              [*wargs, *args, limit])
        return [self._note(r) for r in rows]

    def recent_notes(self, limit: int = 10, by: str | None = None, tag: str | None = None) -> list[Note]:
        sql, args = "SELECT * FROM notes WHERE to_client IS NULL AND forgotten_at IS NULL", []
        if by:
            sql, args = sql + " AND by = ?", [*args, by]
        if tag:
            sql, args = sql + " AND (' ' || tags || ' ') LIKE ?", [*args, f"% {clean_tags([tag])[0] if clean_tags([tag]) else tag} %"]
        return [self._note(r) for r in self._rows(sql + " ORDER BY id DESC LIMIT ?", [*args, limit])]

    def forget_note(self, note_id: int, by: str) -> bool:
        """Only the AI that saved a note can forget it. Kept in the file, hidden from search."""
        cur = self._run("UPDATE notes SET forgotten_at = ? WHERE id = ? AND by = ? AND forgotten_at IS NULL",
                        (now(), note_id, by))
        return cur.rowcount == 1

    def take_letters(self, client: str, limit: int = 20) -> list[Note]:
        """Unread notes addressed to this AI (or to everyone). Marks them read."""
        with self.lock:
            rows = self.db.execute(
                """SELECT * FROM notes WHERE read_at IS NULL AND forgotten_at IS NULL
                   AND (to_client = ? OR (to_client = 'all' AND by != ? AND CAST(id AS TEXT) NOT IN
                        (SELECT detail FROM actions WHERE client = ? AND kind = 'read_letter')))
                   ORDER BY id LIMIT ?""",
                (client, client, client, limit)).fetchall()
            for r in rows:
                if r["to_client"] == client:
                    self.db.execute("UPDATE notes SET read_at = ? WHERE id = ?", (now(), r["id"]))
                else:   # a letter to all: remember who read it, so each AI sees it once
                    self.db.execute("INSERT INTO actions (client, kind, detail, at) VALUES (?, 'read_letter', ?, ?)",
                                    (client, str(r["id"]), now()))
        letters = [self._note(r) for r in rows]
        return letters

    def letters_waiting(self, client: str) -> int:
        return self._rows(
            """SELECT COUNT(*) AS n FROM notes WHERE read_at IS NULL AND forgotten_at IS NULL
               AND (to_client = ? OR (to_client = 'all' AND by != ? AND CAST(id AS TEXT) NOT IN
                    (SELECT detail FROM actions WHERE client = ? AND kind = 'read_letter')))""",
            (client, client, client))[0]["n"]

    # ---- what each AI did ------------------------------------------------------ #

    def log(self, client: str, kind: str, detail: str = "") -> None:
        self._run("INSERT INTO actions (client, kind, detail, at) VALUES (?, ?, ?, ?)",
                  (client, kind, detail[:1000], now()))

    def count_actions(self, client: str, kind: str, since: int) -> int:
        return self._rows("SELECT COUNT(*) AS n FROM actions WHERE client = ? AND kind = ? AND at >= ?",
                          (client, kind, since))[0]["n"]

    def history(self, limit: int = 50, client: str | None = None) -> list[dict]:
        sql, args = "SELECT * FROM actions WHERE kind != 'read_letter'", []
        if client:
            sql, args = sql + " AND client = ?", [client]
        return [dict(r) for r in self._rows(sql + " ORDER BY id DESC LIMIT ?", [*args, limit])]

    def prune(self, keep_days: int) -> int:
        """Forget Discord messages older than keep_days. Notes are kept until forgotten."""
        cutoff = now() - keep_days * 86400
        cur = self._run("DELETE FROM messages WHERE created_at < ?", (cutoff,))
        self._run("DELETE FROM actions WHERE at < ? AND kind IN ('read', 'inbox')", (cutoff,))
        return cur.rowcount
