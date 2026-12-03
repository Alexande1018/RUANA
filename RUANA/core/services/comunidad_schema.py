"""Esquema idempotente de la comunidad «Entre aliados».

Se ejecuta una vez por proceso, en la primera petición a la comunidad. Usa
``CREATE TABLE IF NOT EXISTS`` con el dialecto del backend (SQLite o Postgres),
así que es seguro repetirlo y no depende del arranque pesado del esquema.
"""
from __future__ import annotations

import logging
import threading

_log = logging.getLogger("ruana.comunidad")

_LOCK = threading.Lock()
_READY = False

# id: autoincremental en SQLite, SERIAL en Postgres.
_TABLAS = """
CREATE TABLE IF NOT EXISTS ruana_community_config (
    id {id_type},
    enabled INTEGER NOT NULL DEFAULT 0,
    local_rooms_enabled INTEGER NOT NULL DEFAULT 0,
    filter_mode TEXT NOT NULL DEFAULT 'active',
    updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
)
{sep}
CREATE TABLE IF NOT EXISTS ruana_community_messages (
    id {id_type},
    room_key TEXT NOT NULL DEFAULT 'general',
    group_id INTEGER,
    author_codigo TEXT,
    author_type TEXT NOT NULL DEFAULT 'aliado',
    body TEXT NOT NULL,
    reply_to INTEGER,
    classification INTEGER NOT NULL DEFAULT 0,
    classifier_reason TEXT,
    edited_at TIMESTAMP,
    pinned INTEGER NOT NULL DEFAULT 0,
    deleted_at TIMESTAMP,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
)
{sep}
CREATE TABLE IF NOT EXISTS ruana_community_reactions (
    id {id_type},
    message_id INTEGER NOT NULL,
    aliado_codigo TEXT NOT NULL,
    reaction TEXT NOT NULL,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    UNIQUE(message_id, aliado_codigo, reaction)
)
{sep}
CREATE TABLE IF NOT EXISTS ruana_community_reports (
    id {id_type},
    message_id INTEGER NOT NULL,
    reporter_codigo TEXT NOT NULL,
    reason TEXT NOT NULL,
    details TEXT,
    status TEXT NOT NULL DEFAULT 'pendiente',
    reviewed_by TEXT,
    reviewed_at TIMESTAMP,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    UNIQUE(message_id, reporter_codigo)
)
{sep}
CREATE TABLE IF NOT EXISTS ruana_community_filter_reviews (
    id {id_type},
    message_id INTEGER,
    aliado_codigo TEXT NOT NULL,
    review_type TEXT NOT NULL,
    message_text TEXT,
    reason TEXT,
    status TEXT NOT NULL DEFAULT 'pendiente',
    reviewed_by TEXT,
    reviewed_at TIMESTAMP,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
)
{sep}
CREATE TABLE IF NOT EXISTS ruana_community_member_settings (
    aliado_codigo TEXT PRIMARY KEY,
    notification_mode TEXT NOT NULL DEFAULT 'mentions',
    last_read_general INTEGER NOT NULL DEFAULT 0,
    updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
)
{sep}
CREATE TABLE IF NOT EXISTS ruana_community_mentions (
    id {id_type},
    message_id INTEGER NOT NULL,
    aliado_codigo TEXT NOT NULL,
    token TEXT,
    notified_at TIMESTAMP,
    email_sent_at TIMESTAMP,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    UNIQUE(message_id, aliado_codigo)
)
{sep}
CREATE TABLE IF NOT EXISTS ruana_community_welcomes (
    aliado_codigo TEXT PRIMARY KEY,
    author_codigo TEXT,
    message_id INTEGER,
    template TEXT,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
)
"""

_INDICES = """
CREATE INDEX IF NOT EXISTS idx_community_messages_room
    ON ruana_community_messages(room_key, id)
{sep}
CREATE INDEX IF NOT EXISTS idx_community_reports_status
    ON ruana_community_reports(status)
{sep}
CREATE INDEX IF NOT EXISTS idx_community_reviews_status
    ON ruana_community_filter_reviews(status)
{sep}
CREATE INDEX IF NOT EXISTS idx_community_mentions_aliado
    ON ruana_community_mentions(aliado_codigo, id)
"""

# Columnas añadidas después de crear las tablas (bienvenida y tope de correo).
_COLUMNAS = (
    ("ruana_community_config", "welcome_enabled", "INTEGER NOT NULL DEFAULT 1"),
    ("ruana_community_config", "welcome_author_codigo", "TEXT DEFAULT '81366'"),
    ("ruana_community_member_settings", "last_mention_email_at", "TIMESTAMP"),
)

_SEMILLA = (
    "INSERT INTO ruana_community_config (id, enabled, local_rooms_enabled, filter_mode) "
    "VALUES (1, 0, 0, 'active') ON CONFLICT(id) DO NOTHING"
)


def _ddl(backend: str) -> list[str]:
    is_pg = backend == "postgres"
    id_type = "SERIAL PRIMARY KEY" if is_pg else "INTEGER PRIMARY KEY AUTOINCREMENT"
    sep = ";\n" if is_pg else ";\n"
    tablas = _TABLAS.format(id_type=id_type, sep=sep)
    indices = _INDICES.format(sep=sep)
    partes = [p.strip() for p in (tablas + ";\n" + indices).split(";") if p.strip()]
    return partes + [_SEMILLA]


def _columnas_existentes(cur, backend: str, tabla: str) -> set:
    if backend == "postgres":
        cur.execute(
            "SELECT column_name FROM information_schema.columns "
            "WHERE table_schema = 'public' AND table_name = ?",
            (tabla,),
        )
        return {str(r[0]) for r in cur.fetchall()}
    cur.execute(f"PRAGMA table_info({tabla})")
    return {str(r[1]) for r in cur.fetchall()}


def _asegurar_columnas(cur, backend: str) -> None:
    cache: dict = {}
    for tabla, columna, tipo in _COLUMNAS:
        if tabla not in cache:
            cache[tabla] = _columnas_existentes(cur, backend, tabla)
        if columna in cache[tabla]:
            continue
        extra = " IF NOT EXISTS" if backend == "postgres" else ""
        cur.execute(f"ALTER TABLE {tabla} ADD COLUMN{extra} {columna} {tipo}")


def asegurar_esquema_comunidad(db) -> None:
    """Crea las tablas de la comunidad si faltan. Silencioso si ya existen."""
    global _READY
    if _READY:
        return
    with _LOCK:
        if _READY:
            return
        backend = getattr(db, "backend", "sqlite")
        try:
            with db._lock:
                conn = db._connect()
                try:
                    cur = conn.cursor()
                    for stmt in _ddl(backend):
                        cur.execute(stmt)
                    _asegurar_columnas(cur, backend)
                    conn.commit()
                finally:
                    conn.close()
            _READY = True
        except Exception:  # pragma: no cover - se reintenta en la siguiente petición
            _log.warning("No se pudo preparar el esquema de Entre aliados", exc_info=True)
