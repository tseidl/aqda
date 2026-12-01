"""Database setup and connection management using aiosqlite."""

import aiosqlite
import os
import shutil
import sqlite3
import threading
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path

DATA_DIR = Path(os.environ.get("AQDA_DATA_DIR", Path.home() / ".aqda"))

_SCHEMA_TEMPLATE = """
CREATE TABLE IF NOT EXISTS project (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL,
    description TEXT DEFAULT '',
    created_at TEXT DEFAULT (datetime('now')),
    modified_at TEXT DEFAULT (datetime('now')),
    deleted_at TEXT DEFAULT NULL,
    lineage_id TEXT DEFAULT NULL,
    revision INTEGER NOT NULL DEFAULT 0,
    head_snapshot_id TEXT DEFAULT NULL,
    shared_folder TEXT DEFAULT NULL,
    shared_previous_folder TEXT DEFAULT NULL,
    shared_last_published_revision INTEGER DEFAULT NULL,
    shared_last_snapshot_id TEXT DEFAULT NULL,
    shared_last_sync_at TEXT DEFAULT NULL,
    shared_sync_error TEXT DEFAULT NULL
);

CREATE TABLE IF NOT EXISTS document (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    project_id INTEGER NOT NULL REFERENCES project(id) ON DELETE CASCADE,
    name TEXT NOT NULL,
    content TEXT NOT NULL,
    source_type TEXT DEFAULT 'text',
    transcript TEXT DEFAULT NULL,
    transcript_info TEXT DEFAULT NULL,
    label TEXT DEFAULT '',
    exclude_from_ai INTEGER DEFAULT 0,
    created_at TEXT DEFAULT (datetime('now')),
    modified_at TEXT DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS code (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    project_id INTEGER NOT NULL REFERENCES project(id) ON DELETE CASCADE,
    parent_id INTEGER REFERENCES code(id) ON DELETE CASCADE,
    name TEXT NOT NULL,
    description TEXT DEFAULT '',
    color TEXT DEFAULT '#6366f1',
    sort_order INTEGER DEFAULT 0,
    created_at TEXT DEFAULT (datetime('now')),
    deleted_at TEXT DEFAULT NULL,
    deletion_batch_id TEXT DEFAULT NULL
);

CREATE TABLE IF NOT EXISTS coding (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    document_id INTEGER NOT NULL REFERENCES document(id) ON DELETE CASCADE,
    code_id INTEGER NOT NULL REFERENCES code(id) ON DELETE CASCADE,
    start_pos INTEGER NOT NULL,
    end_pos INTEGER NOT NULL,
    selected_text TEXT NOT NULL,
    coder TEXT DEFAULT '',
    created_at TEXT DEFAULT (datetime('now')),
    deleted_at TEXT DEFAULT NULL,
    deletion_batch_id TEXT DEFAULT NULL,
    offset_unit TEXT NOT NULL DEFAULT 'codepoint',
    repair_status TEXT DEFAULT NULL,
    run_id INTEGER DEFAULT NULL REFERENCES coding_run(id),
    accepted_from_run_id INTEGER DEFAULT NULL REFERENCES coding_run(id)
);

CREATE TABLE IF NOT EXISTS memo (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    project_id INTEGER NOT NULL REFERENCES project(id) ON DELETE CASCADE,
    document_id INTEGER REFERENCES document(id) ON DELETE CASCADE,
    code_id INTEGER REFERENCES code(id) ON DELETE SET NULL,
    coding_id INTEGER REFERENCES coding(id) ON DELETE SET NULL,
    start_pos INTEGER DEFAULT NULL,
    end_pos INTEGER DEFAULT NULL,
    title TEXT DEFAULT '',
    content TEXT DEFAULT '',
    created_at TEXT DEFAULT (datetime('now')),
    modified_at TEXT DEFAULT (datetime('now')),
    offset_unit TEXT NOT NULL DEFAULT 'codepoint',
    repair_status TEXT DEFAULT NULL
);

CREATE TABLE IF NOT EXISTS document_variable (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    document_id INTEGER NOT NULL REFERENCES document(id) ON DELETE CASCADE,
    key TEXT NOT NULL,
    value TEXT DEFAULT '',
    UNIQUE(document_id, key)
);

CREATE TABLE IF NOT EXISTS setting (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

-- Default settings
INSERT OR IGNORE INTO setting (key, value) VALUES
    ('ollama_url', 'http://localhost:11434'),
    ('llm_model', ''),
    ('embedding_model', ''),
    ('chunk_size', '500'),
    ('chunk_overlap', '50'),
    ('filename_pattern', ''),
    ('filename_variables', ''),
    ('whisper_model', 'base'),
    ('coder_name', ''),
    ('shared_folder', ''),
    ('shared_folders', '[]'),
    ('device_id', ''),
    ('shared_update_backups', '10'),
    ('chunk_mode', 'fixed'),
    ('schema_version', '__SCHEMA_VERSION__');

CREATE TABLE IF NOT EXISTS project_snapshot (
    snapshot_id TEXT PRIMARY KEY,
    project_id INTEGER NOT NULL REFERENCES project(id) ON DELETE CASCADE,
    parent_snapshot_id TEXT DEFAULT NULL,
    revision INTEGER NOT NULL,
    created_at TEXT NOT NULL,
    created_by TEXT DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_snapshot_project ON project_snapshot(project_id, created_at);

CREATE TABLE IF NOT EXISTS code_deletion_batch (
    id TEXT PRIMARY KEY,
    project_id INTEGER NOT NULL REFERENCES project(id) ON DELETE CASCADE,
    root_code_id INTEGER NOT NULL,
    deleted_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS shared_ignored_head (
    project_id INTEGER NOT NULL REFERENCES project(id) ON DELETE CASCADE,
    snapshot_id TEXT NOT NULL,
    created_at TEXT DEFAULT (datetime('now')),
    PRIMARY KEY (project_id, snapshot_id)
);

CREATE TABLE IF NOT EXISTS shared_conflict_branch (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    project_id INTEGER NOT NULL REFERENCES project(id) ON DELETE CASCADE,
    source_lineage_id TEXT NOT NULL,
    anchor_snapshot_id TEXT NOT NULL,
    latest_snapshot_id TEXT NOT NULL,
    latest_snapshot_path TEXT NOT NULL,
    conflict_project_id INTEGER REFERENCES project(id) ON DELETE SET NULL,
    conflict_base_revision INTEGER DEFAULT NULL,
    status TEXT NOT NULL DEFAULT 'active',
    created_at TEXT DEFAULT (datetime('now')),
    updated_at TEXT DEFAULT (datetime('now')),
    UNIQUE(project_id, anchor_snapshot_id)
);

CREATE TABLE IF NOT EXISTS embedding_cache (
    id TEXT PRIMARY KEY,
    document_id INTEGER NOT NULL REFERENCES document(id) ON DELETE CASCADE,
    project_id INTEGER NOT NULL,
    model TEXT NOT NULL,
    start_pos INTEGER NOT NULL,
    end_pos INTEGER NOT NULL,
    chunk_text TEXT NOT NULL,
    embedding BLOB NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_embedding_project ON embedding_cache(project_id, model);
CREATE INDEX IF NOT EXISTS idx_embedding_document ON embedding_cache(document_id, model);
"""

# Tables of schema version 12: model coding runs and coding fields. They are written once
# and used by both the fresh schema and migration 12, so both create identical objects.
# `coding.run_id` (NULL = coded by hand) is in the `coding` table above and added by the
# migration; its index is created after the migrations (see `_run_migrations`), because
# the fresh schema script also runs on older databases whose `coding` table lacks it.
_V12_STATEMENTS = [
    """CREATE TABLE IF NOT EXISTS coding_run (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    project_id INTEGER NOT NULL REFERENCES project(id) ON DELETE CASCADE,
    uuid TEXT NOT NULL,
    label TEXT NOT NULL DEFAULT '',
    model TEXT NOT NULL DEFAULT '',
    instructions TEXT NOT NULL DEFAULT '',
    settings TEXT NOT NULL DEFAULT '{}',
    codebook TEXT DEFAULT NULL,
    allow_new_codes INTEGER NOT NULL DEFAULT 0,
    proposed_parent_code_id INTEGER DEFAULT NULL REFERENCES code(id) ON DELETE SET NULL,
    status TEXT NOT NULL DEFAULT 'running',
    note TEXT NOT NULL DEFAULT '',
    started_at TEXT DEFAULT (datetime('now')),
    last_activity_at TEXT DEFAULT (datetime('now')),
    finished_at TEXT DEFAULT NULL,
    deleted_at TEXT DEFAULT NULL,
    UNIQUE(project_id, uuid)
)""",
    "CREATE INDEX IF NOT EXISTS idx_coding_run_uuid ON coding_run(uuid)",
    """CREATE TABLE IF NOT EXISTS coding_run_document (
    run_id INTEGER NOT NULL REFERENCES coding_run(id) ON DELETE CASCADE,
    document_id INTEGER NOT NULL REFERENCES document(id) ON DELETE CASCADE,
    text_hash TEXT DEFAULT NULL,
    processed_at TEXT DEFAULT (datetime('now')),
    submitted INTEGER NOT NULL DEFAULT 0,
    accepted INTEGER NOT NULL DEFAULT 0,
    refused TEXT NOT NULL DEFAULT '[]',
    raw_response TEXT DEFAULT NULL,
    UNIQUE(run_id, document_id)
)""",
    "CREATE INDEX IF NOT EXISTS idx_coding_run_document_document "
    "ON coding_run_document(document_id)",
    """CREATE TABLE IF NOT EXISTS coding_field (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    project_id INTEGER NOT NULL REFERENCES project(id) ON DELETE CASCADE,
    name TEXT NOT NULL,
    kind TEXT NOT NULL DEFAULT 'text',
    sort_order INTEGER NOT NULL DEFAULT 0,
    created_at TEXT DEFAULT (datetime('now')),
    UNIQUE(project_id, name)
)""",
    """CREATE TABLE IF NOT EXISTS coding_field_value (
    coding_id INTEGER NOT NULL REFERENCES coding(id) ON DELETE CASCADE,
    field_id INTEGER NOT NULL REFERENCES coding_field(id) ON DELETE CASCADE,
    value TEXT NOT NULL,
    UNIQUE(coding_id, field_id)
)""",
    "CREATE INDEX IF NOT EXISTS idx_coding_field_value_field ON coding_field_value(field_id)",
]
_SCHEMA_TEMPLATE += "".join(f"\n{statement};\n" for statement in _V12_STATEMENTS)
_POST_MIGRATION_INDEXES = [
    "CREATE INDEX IF NOT EXISTS idx_coding_run_id ON coding(run_id)",
]

# Version of the project content carried by `.aqda` snapshots, independent of
# `schema_version`. Raise it only when project content tables change, so an older AQDA can
# tell that it would drop content. 2 = model coding runs and coding fields. A snapshot
# without the setting was written by an older AQDA (format 1).
SNAPSHOT_FORMAT = 2


def _format_from_parts(setting_value: str | None, tables: set[str]) -> int:
    """Decide a snapshot's format from its setting row and its tables."""
    if setting_value is None:
        # Older AQDA versions never wrote the setting. A full AQDA database (not a
        # snapshot) has no setting either, but it carries the new tables when it can.
        return 2 if {"coding_run", "coding_field"} <= tables else 1
    try:
        return int(setting_value)
    except ValueError:
        # An unreadable marker is treated as unknown and newer, so nothing is imported.
        return SNAPSHOT_FORMAT + 1


def read_snapshot_format(connection: sqlite3.Connection) -> int:
    """Return the snapshot format of an open (synchronous) SQLite snapshot file."""
    tables = {
        row[0] for row in connection.execute("SELECT name FROM sqlite_master WHERE type='table'")
    }
    value = None
    if "setting" in tables:
        row = connection.execute(
            "SELECT value FROM setting WHERE key='snapshot_format'"
        ).fetchone()
        value = row[0] if row else None
    return _format_from_parts(value, tables)


async def read_snapshot_format_async(connection: aiosqlite.Connection) -> int:
    """Return the snapshot format of an open aiosqlite snapshot file."""
    cursor = await connection.execute("SELECT name FROM sqlite_master WHERE type='table'")
    tables = {row[0] for row in await cursor.fetchall()}
    value = None
    if "setting" in tables:
        row = await (
            await connection.execute("SELECT value FROM setting WHERE key='snapshot_format'")
        ).fetchone()
        value = row[0] if row else None
    return _format_from_parts(value, tables)


# Migrations keyed by target version. Each runs if schema_version < target.
MIGRATIONS = {
    2: [
        "ALTER TABLE code ADD COLUMN deleted_at TEXT DEFAULT NULL",
        "ALTER TABLE coding ADD COLUMN deleted_at TEXT DEFAULT NULL",
    ],
    3: [
        """CREATE TABLE IF NOT EXISTS embedding_cache (
            id TEXT PRIMARY KEY,
            document_id INTEGER NOT NULL REFERENCES document(id) ON DELETE CASCADE,
            project_id INTEGER NOT NULL,
            model TEXT NOT NULL,
            start_pos INTEGER NOT NULL,
            end_pos INTEGER NOT NULL,
            chunk_text TEXT NOT NULL,
            embedding BLOB NOT NULL
        )""",
        "CREATE INDEX IF NOT EXISTS idx_embedding_project ON embedding_cache(project_id, model)",
        "CREATE INDEX IF NOT EXISTS idx_embedding_document ON embedding_cache(document_id, model)",
    ],
    4: [
        "ALTER TABLE project ADD COLUMN deleted_at TEXT DEFAULT NULL",
    ],
    5: [
        "ALTER TABLE document ADD COLUMN transcript TEXT DEFAULT NULL",
    ],
    6: [
        "ALTER TABLE document ADD COLUMN label TEXT DEFAULT ''",
        "ALTER TABLE document ADD COLUMN exclude_from_ai INTEGER DEFAULT 0",
        "ALTER TABLE memo ADD COLUMN start_pos INTEGER DEFAULT NULL",
        "ALTER TABLE memo ADD COLUMN end_pos INTEGER DEFAULT NULL",
        "INSERT OR IGNORE INTO setting (key, value) VALUES ('coder_name', '')",
    ],
    7: [
        "ALTER TABLE coding ADD COLUMN coder TEXT DEFAULT ''",
    ],
    8: [
        "ALTER TABLE project ADD COLUMN lineage_id TEXT DEFAULT NULL",
        "ALTER TABLE project ADD COLUMN revision INTEGER NOT NULL DEFAULT 0",
        "ALTER TABLE project ADD COLUMN head_snapshot_id TEXT DEFAULT NULL",
        """CREATE TABLE IF NOT EXISTS project_snapshot (
            snapshot_id TEXT PRIMARY KEY,
            project_id INTEGER NOT NULL REFERENCES project(id) ON DELETE CASCADE,
            parent_snapshot_id TEXT DEFAULT NULL,
            revision INTEGER NOT NULL,
            created_at TEXT NOT NULL,
            created_by TEXT DEFAULT ''
        )""",
        "CREATE INDEX IF NOT EXISTS idx_snapshot_project ON project_snapshot(project_id, created_at)",
    ],
    9: [
        "ALTER TABLE project ADD COLUMN shared_folder TEXT DEFAULT NULL",
        "ALTER TABLE project ADD COLUMN shared_last_published_revision INTEGER DEFAULT NULL",
        "ALTER TABLE project ADD COLUMN shared_last_snapshot_id TEXT DEFAULT NULL",
        "ALTER TABLE project ADD COLUMN shared_last_sync_at TEXT DEFAULT NULL",
        "ALTER TABLE project ADD COLUMN shared_sync_error TEXT DEFAULT NULL",
        "ALTER TABLE code ADD COLUMN deletion_batch_id TEXT DEFAULT NULL",
        "ALTER TABLE coding ADD COLUMN deletion_batch_id TEXT DEFAULT NULL",
        "ALTER TABLE coding ADD COLUMN offset_unit TEXT NOT NULL DEFAULT 'legacy_utf16'",
        "ALTER TABLE coding ADD COLUMN repair_status TEXT DEFAULT NULL",
        "ALTER TABLE memo ADD COLUMN offset_unit TEXT NOT NULL DEFAULT 'legacy_utf16'",
        "ALTER TABLE memo ADD COLUMN repair_status TEXT DEFAULT NULL",
        "INSERT OR IGNORE INTO setting (key, value) VALUES ('shared_folder', '')",
        "INSERT OR IGNORE INTO setting (key, value) VALUES ('device_id', '')",
        """CREATE TABLE IF NOT EXISTS code_deletion_batch (
            id TEXT PRIMARY KEY,
            project_id INTEGER NOT NULL REFERENCES project(id) ON DELETE CASCADE,
            root_code_id INTEGER NOT NULL,
            deleted_at TEXT NOT NULL
        )""",
        """CREATE TABLE IF NOT EXISTS shared_ignored_head (
            project_id INTEGER NOT NULL REFERENCES project(id) ON DELETE CASCADE,
            snapshot_id TEXT NOT NULL,
            created_at TEXT DEFAULT (datetime('now')),
            PRIMARY KEY (project_id, snapshot_id)
        )""",
    ],
    10: [
        """CREATE TABLE IF NOT EXISTS shared_conflict_branch (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            project_id INTEGER NOT NULL REFERENCES project(id) ON DELETE CASCADE,
            source_lineage_id TEXT NOT NULL,
            anchor_snapshot_id TEXT NOT NULL,
            latest_snapshot_id TEXT NOT NULL,
            latest_snapshot_path TEXT NOT NULL,
            conflict_project_id INTEGER REFERENCES project(id) ON DELETE SET NULL,
            conflict_base_revision INTEGER DEFAULT NULL,
            status TEXT NOT NULL DEFAULT 'active',
            created_at TEXT DEFAULT (datetime('now')),
            updated_at TEXT DEFAULT (datetime('now')),
            UNIQUE(project_id, anchor_snapshot_id)
        )""",
    ],
    11: [
        "ALTER TABLE project ADD COLUMN shared_previous_folder TEXT DEFAULT NULL",
        "INSERT OR IGNORE INTO setting (key, value) VALUES ('shared_folders', '[]')",
    ],
    12: [
        *_V12_STATEMENTS,
        "ALTER TABLE coding ADD COLUMN run_id INTEGER DEFAULT NULL REFERENCES coding_run(id)",
    ],
    # A model coding the researcher accepted becomes a hand coding (run_id NULL) that
    # remembers the run it came from.
    13: [
        "ALTER TABLE coding ADD COLUMN accepted_from_run_id INTEGER DEFAULT NULL "
        "REFERENCES coding_run(id)",
    ],
    # What is known about a transcript beside its text (JSON): the Whisper model, the
    # speakers' names, and each paragraph's place in the text, time span and speaker.
    # It refers to no other record, so snapshots copy it as it is.
    14: [
        "ALTER TABLE document ADD COLUMN transcript_info TEXT DEFAULT NULL",
    ],
}

LATEST_SCHEMA_VERSION = max(MIGRATIONS)
# A fresh database is created at the latest version; deriving it here keeps the
# migration table the single source of truth.
SCHEMA = _SCHEMA_TEMPLATE.replace("__SCHEMA_VERSION__", str(LATEST_SCHEMA_VERSION))

MAX_UPLOAD_BYTES = 50 * 1024 * 1024  # 50 MB
# Recordings may be larger: an hour of interview as MP3 exceeds 50 MB. A recording is kept
# inside the database, so it makes the database, its backups and every version of a shared
# project larger by its size; once transcribed it can be made smaller or removed.
MAX_RECORDING_BYTES = 200 * 1024 * 1024  # 200 MB
# Free space inside the database file below this is not worth compacting for.
COMPACT_WORTH_BYTES = 20 * 1024 * 1024
_compacting = threading.Lock()


# What became of an attempt to give free room in the database file back to the disk.
COMPACTED = "compacted"          # the file is smaller now
NOTHING_TO_COMPACT = "little"    # too little free room to be worth rewriting the file
COMPACT_NO_DISK_SPACE = "disk"   # the disk is too full for the rewrite
COMPACT_FAILED = "failed"        # it could not be done now (the database was in use)


def compact_database() -> str:
    """Give the space of deleted content back to the disk; returns what became of it.

    SQLite keeps the room of deleted content inside its file for later use. After something
    large has gone (a recording), the file is rewritten without that room. The rewrite
    needs free disk space of about twice what the database still holds, for a moment, and
    makes other saves wait while it runs. If it cannot run now, no data is affected: the
    room stays inside the file, is reused for new content, and the next attempt may free it.
    The caller tells the researcher when nothing was given back although much is free.
    """
    # One at a time: a second request finds the work under way and leaves it to the first.
    if not _compacting.acquire(blocking=False):
        return COMPACT_FAILED
    path = _db_path()
    connection = sqlite3.connect(path, timeout=15, isolation_level=None)
    try:
        page = connection.execute("PRAGMA page_size").fetchone()[0]
        free = connection.execute("PRAGMA freelist_count").fetchone()[0] * page
        if free < COMPACT_WORTH_BYTES:
            return NOTHING_TO_COMPACT
        # The rewrite makes one copy of the remaining content in a temporary file and
        # another in the write-ahead file. On a disk without room for both it would fail
        # halfway, and leave less room than before.
        remaining = connection.execute("PRAGMA page_count").fetchone()[0] * page - free
        if shutil.disk_usage(path.parent).free < 2 * remaining + 16 * 1024 * 1024:
            return COMPACT_NO_DISK_SPACE
        try:
            connection.execute("VACUUM")
        except sqlite3.Error as exc:
            # Whatever the attempt wrote so far is taken back again.
            _settle_write_ahead_file(connection)
            full = "full" in str(exc).lower()
            return COMPACT_NO_DISK_SPACE if full else COMPACT_FAILED
        # The file itself shrinks when the rewritten pages are moved into it, which waits
        # for requests that are reading at this moment. A few tries; otherwise SQLite does
        # it by itself with one of the next changes.
        _settle_write_ahead_file(connection)
        return COMPACTED
    except (sqlite3.Error, OSError):
        return COMPACT_FAILED
    finally:
        connection.close()
        _compacting.release()


# Move what the write-ahead file holds into the database file and empty it.
def _settle_write_ahead_file(connection) -> None:
    try:
        for _ in range(10):
            if not connection.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()[0]:
                return
            time.sleep(0.2)
    except sqlite3.Error:
        pass


def _db_path(project_id: int | None = None) -> Path:
    """Get path to the main database."""
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    return DATA_DIR / "aqda.db"


async def get_db() -> aiosqlite.Connection:
    """Get a database connection."""
    db = await aiosqlite.connect(_db_path(), timeout=15)
    db.row_factory = aiosqlite.Row
    await db.execute("PRAGMA busy_timeout=15000")
    await db.execute("PRAGMA journal_mode=WAL")
    await db.execute("PRAGMA foreign_keys=ON")
    return db


async def _run_migrations(db: aiosqlite.Connection):
    """Apply pending schema migrations."""
    cursor = await db.execute(
        "SELECT value FROM setting WHERE key='schema_version'"
    )
    row = await cursor.fetchone()
    current = int(row["value"]) if row else 1

    for target in sorted(MIGRATIONS.keys()):
        if current >= target:
            continue
        for sql in MIGRATIONS[target]:
            try:
                await db.execute(sql)
            except Exception as e:
                # An ALTER that re-adds an existing column is expected (the fresh
                # schema already has it); anything else is a real failure we must
                # not hide, or we'd silently bump the version on a broken DB.
                if "duplicate column name" not in str(e).lower():
                    raise
        await db.execute(
            "INSERT OR REPLACE INTO setting (key, value) VALUES ('schema_version', ?)",
            (str(target),),
        )
        await db.commit()

    # Lineage IDs are application-generated UUIDs. Populate legacy rows after
    # migration 8 rather than relying on a SQLite expression as a column default.
    cursor = await db.execute("SELECT id FROM project WHERE lineage_id IS NULL OR lineage_id='' ")
    for row in await cursor.fetchall():
        await db.execute(
            "UPDATE project SET lineage_id=? WHERE id=?",
            (str(uuid.uuid4()), row["id"]),
        )
    await db.execute(
        "CREATE UNIQUE INDEX IF NOT EXISTS idx_project_lineage ON project(lineage_id)"
    )
    for sql in _POST_MIGRATION_INDEXES:
        await db.execute(sql)
    cursor = await db.execute("SELECT value FROM setting WHERE key='device_id'")
    device = await cursor.fetchone()
    if not device or not device["value"].strip():
        await db.execute(
            "INSERT OR REPLACE INTO setting (key, value) VALUES ('device_id', ?)",
            (str(uuid.uuid4()),),
        )
    await db.commit()


async def touch_project(db: aiosqlite.Connection, project_id: int | None):
    """Record a substantive project change for ordering and snapshot conflict checks."""
    if project_id is None:
        return
    await db.execute(
        "UPDATE project SET revision=revision+1, modified_at=datetime('now') WHERE id=?",
        (project_id,),
    )


# SQLite takes a limited number of values in one statement (32,766 in common builds, 999
# in older ones). Lists of record IDs that can grow with a project, such as the documents
# of an imported table, are passed in pieces.
ID_CHUNK = 500


def id_chunks(ids):
    """Yield a list of IDs in pieces small enough for one SQL statement."""
    ids = list(ids)
    for start in range(0, len(ids), ID_CHUNK):
        yield ids[start:start + ID_CHUNK]


async def touch_projects(db: aiosqlite.Connection, project_ids):
    """Touch each distinct project ID once within the caller's transaction."""
    for project_id in sorted({pid for pid in project_ids if pid is not None}):
        await touch_project(db, project_id)


def create_backup(label: str = "backup") -> Path:
    """Create and verify a consistent backup of the live database.

    The SQLite backup API is safe while other connections are open. Backups use
    immutable timestamped names so cloud-sync tools never observe a half-replaced
    database file.
    """
    source_path = _db_path()
    if not source_path.exists():
        raise FileNotFoundError("AQDA database does not exist")

    backup_dir = DATA_DIR / "backups"
    backup_dir.mkdir(parents=True, exist_ok=True)
    safe_label = "".join(ch if ch.isalnum() or ch in "-_" else "-" for ch in label)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S.%fZ")
    backup_path = backup_dir / f"aqda-{safe_label}-{stamp}.db"

    source = sqlite3.connect(source_path, timeout=15)
    destination = sqlite3.connect(backup_path)
    try:
        source.backup(destination)
        result = destination.execute("PRAGMA integrity_check").fetchone()
        if not result or result[0] != "ok":
            raise RuntimeError(f"Backup integrity check failed: {result}")
    except Exception:
        destination.close()
        source.close()
        backup_path.unlink(missing_ok=True)
        raise
    else:
        destination.close()
        source.close()
    return backup_path


# What an AQDA project file never contains. A file that does is not one AQDA wrote: a view,
# trigger or virtual table named like a table could make reading it run arbitrary queries
# (for example one that never ends). Run it after PRAGMA trusted_schema=OFF, which has to be
# the first statement on a connection to a file from outside.
UNSAFE_PACKAGE_SQL = (
    "SELECT COUNT(*) FROM sqlite_master WHERE type IN ('view', 'trigger') "
    "OR (type='table' AND sql LIKE 'CREATE VIRTUAL%')"
)


def _existing_schema_version(path: Path) -> int | None:
    """Read a database version without creating or migrating the database."""
    if not path.exists() or path.stat().st_size == 0:
        return None
    # as_uri escapes characters such as "#" and "?" in the folder's name.
    connection = sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro", uri=True)
    try:
        row = connection.execute(
            "SELECT value FROM setting WHERE key='schema_version'"
        ).fetchone()
        return int(row[0]) if row else 1
    except sqlite3.DatabaseError:
        return 1
    finally:
        connection.close()


def _prune_backups(prefix: str, keep: int) -> None:
    backup_dir = DATA_DIR / "backups"
    if not backup_dir.exists():
        return
    matches = sorted(backup_dir.glob(f"aqda-{prefix}-*.db"), reverse=True)
    for stale in matches[keep:]:
        stale.unlink(missing_ok=True)


def create_shared_update_backup(keep: int) -> Path:
    """Back up before a collaborator snapshot replaces local data, keeping the newest ``keep``.

    Active collaboration can fast-forward the local project many times a day, and
    each backup is a full copy of the database, so these are pruned like the daily ones.
    """
    path = create_backup("before-shared-update")
    _prune_backups("before-shared-update", keep=max(1, keep))
    return path


# How many backups taken before merging codes are kept.
MERGE_BACKUPS_KEPT = 10


def create_merge_backup() -> Path:
    """Back up before merging codes (no undo in the app), keeping the newest ten."""
    path = create_backup("before-merge")
    _prune_backups("before-merge", keep=MERGE_BACKUPS_KEPT)
    return path


# How many backups taken before replacing a transcript that has codings or memos are kept.
TRANSCRIPT_BACKUPS_KEPT = 10


def create_transcript_backup() -> Path:
    """Back up before a new transcript removes the codings on the old one (no undo in the app)."""
    path = create_backup("before-new-transcript")
    _prune_backups("before-new-transcript", keep=TRANSCRIPT_BACKUPS_KEPT)
    return path


def create_daily_backup() -> Path | None:
    """Create at most one verified rolling backup per UTC day."""
    backup_dir = DATA_DIR / "backups"
    day = datetime.now(timezone.utc).strftime("%Y%m%d")
    already_created = (
        any(backup_dir.glob(f"aqda-daily-{day}T*.db"))
        if backup_dir.exists()
        else False
    )
    if already_created:
        return None
    path = create_backup("daily")
    _prune_backups("daily", keep=7)
    return path


async def init_db():
    """Initialize the database schema and run migrations."""
    path = _db_path()
    existing_version = _existing_schema_version(path)
    if existing_version is not None and existing_version < LATEST_SCHEMA_VERSION:
        create_backup(f"before-migration-v{LATEST_SCHEMA_VERSION}")
    db = await get_db()
    try:
        await db.executescript(SCHEMA)
        await db.commit()
        await _run_migrations(db)
        from aqda.services.offsets import repair_legacy_offsets

        await repair_legacy_offsets(db)
        await db.commit()
    finally:
        await db.close()
    if existing_version is not None:
        create_daily_backup()
