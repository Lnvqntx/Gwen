import os
import sqlite3
from contextlib import closing, contextmanager
from pathlib import Path

from .tool_data import untrusted_data

MAX_MEMORIES = 20
MAX_FACT_BYTES = 512
MAX_REMINDERS = 100
MAX_REMINDER_BYTES = 512

SCHEMA = """
CREATE TABLE IF NOT EXISTS memories (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    text TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS reminders (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    due INTEGER NOT NULL,
    text TEXT NOT NULL,
    delivered INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS reminders_due ON reminders (delivered, due, id);
CREATE TABLE IF NOT EXISTS state (
    name TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
"""


def database_path():
    return Path.home() / ".gwen" / "gwen.db"


@contextmanager
def database():
    path = database_path()
    path.parent.mkdir(mode=0o700, exist_ok=True)
    if path.parent.is_symlink():
        raise OSError("Gwen data directory must be a real directory.")
    fd = os.open(path, os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_WRONLY, 0o600)
    os.close(fd)
    if not path.is_file():
        raise OSError("Gwen database must be a regular file.")
    with closing(sqlite3.connect(path, timeout=5)) as connection, connection:
        connection.execute("PRAGMA journal_mode=DELETE")
        connection.executescript(SCHEMA)
        yield connection


def validate_text(text, limit):
    try:
        valid = (
            isinstance(text, str) and text.strip() and "\0" not in text
            and len(text.encode("utf-8")) <= limit
        )
    except UnicodeError:
        valid = False
    if not valid:
        raise ValueError(f"Provide non-empty text of at most {limit} UTF-8 bytes.")


def add_item(table, limit, text, *, due=None):
    # Table names and SQL come from fixed internal call sites.
    with database() as connection:
        connection.execute("BEGIN IMMEDIATE")
        if table == "memories":
            count_sql = "SELECT COUNT(*) FROM memories"
            insert_sql, params = "INSERT INTO memories (text) VALUES (?)", (text,)
        else:
            count_sql = "SELECT COUNT(*) FROM reminders WHERE delivered=0"
            insert_sql, params = "INSERT INTO reminders (due, text) VALUES (?, ?)", (due, text)
        if connection.execute(count_sql).fetchone()[0] >= limit:
            raise ValueError(f"The {table} limit of {limit} has been reached.")
        return connection.execute(insert_sql, params).lastrowid


def remember_fact(text):
    validate_text(text, MAX_FACT_BYTES)
    return f"Saved memory {add_item('memories', MAX_MEMORIES, text)}."


def memories():
    with database() as connection:
        return connection.execute("SELECT id, text FROM memories ORDER BY id").fetchall()


def format_memories(rows):
    return "\n".join(f"{item_id}: {text}" for item_id, text in rows) or "No saved memories."


def list_memories():
    return untrusted_data(format_memories(memories()))


def memory_prompt():
    if not database_path().exists():
        return ""
    rows = memories()
    return f"\n\n<memory>\n{untrusted_data(format_memories(rows))}\n</memory>" if rows else ""


def forget_memory(memory_id):
    validate_id(memory_id)
    with database() as connection:
        removed = connection.execute("DELETE FROM memories WHERE id=?", (memory_id,)).rowcount
    return "Memory forgotten." if removed else "No memory with that ID."


def validate_id(item_id):
    if type(item_id) is not int or not 0 < item_id < 2**63:
        raise ValueError("Provide a positive numeric ID.")


def reminders(*, before=None, limit=MAX_REMINDERS):
    with database() as connection:
        if before is None:
            return connection.execute(
                "SELECT id, due, text FROM reminders WHERE delivered=0 ORDER BY due, id LIMIT ?", (limit,)
            ).fetchall()
        return connection.execute(
            "SELECT id, due, text FROM reminders WHERE delivered=0 AND due <= ? ORDER BY due, id LIMIT ?",
            (before, limit),
        ).fetchall()


def pending_count():
    with database() as connection:
        return connection.execute("SELECT COUNT(*) FROM reminders WHERE delivered=0").fetchone()[0]


def remove_reminder(reminder_id):
    with database() as connection:
        return connection.execute("DELETE FROM reminders WHERE id=? AND delivered=0", (reminder_id,)).rowcount


def cancel_reminder(reminder_id):
    validate_id(reminder_id)
    return "Reminder canceled." if remove_reminder(reminder_id) else "No pending reminder with that ID."


def reminders_today(start, end):
    with database() as connection:
        return connection.execute(
            "SELECT id, due, text, delivered FROM reminders WHERE due >= ? AND due < ? ORDER BY due, id",
            (start, end),
        ).fetchall()


def mark_delivered(reminder_id):
    with database() as connection:
        connection.execute("UPDATE reminders SET delivered=1 WHERE id=?", (reminder_id,))
        connection.execute(
            "DELETE FROM reminders WHERE id IN ("
            "SELECT id FROM reminders WHERE delivered=1 ORDER BY due DESC, id DESC LIMIT -1 OFFSET ?)",
            (MAX_REMINDERS,),
        )


def get_state(name):
    with database() as connection:
        row = connection.execute("SELECT value FROM state WHERE name=?", (name,)).fetchone()
        return row[0] if row else None


def set_state(name, value):
    with database() as connection:
        connection.execute(
            "INSERT INTO state (name, value) VALUES (?, ?) "
            "ON CONFLICT(name) DO UPDATE SET value=excluded.value", (name, value)
        )
