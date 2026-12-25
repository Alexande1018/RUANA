"""Protecciones contra peticiones colgadas por la BD (timeouts de Cloud Run)."""

from __future__ import annotations

import logging

from flask import Flask

from core import db_timeouts, postgres_compat, request_timing, schema_lock

# conftest sustituye _default_connect en cada test: se guarda el real al importar.
_CONNECT_REAL = schema_lock._default_connect


class _Info:
    def __init__(self):
        self.transaction_status = 0  # IDLE


class _Cursor:
    description = None
    rowcount = 0

    def __init__(self, raw):
        self.raw = raw

    def execute(self, sql, params=()):
        self.raw.execute(sql)

    def fetchall(self):
        return []

    def fetchone(self):
        return None


class _Raw:
    def __init__(self):
        self.info = _Info()
        self.sql = []

    def execute(self, sql, params=None):
        self.sql.append(sql)
        self.info.transaction_status = 2  # INTRANS

    def cursor(self):
        return _Cursor(self)

    def commit(self):
        self.info.transaction_status = 0

    rollback = commit


def _con_limites(sql):
    return [s for s in sql if "statement_timeout" in s]


def test_limites_solo_al_abrir_cada_transaccion():
    raw = _Raw()
    conn = postgres_compat.PostgresCompatConnection(raw_conn=raw)
    cur = conn.cursor()
    cur.execute("SELECT 1")
    cur.execute("SELECT 2")
    assert len(_con_limites(raw.sql)) == 1
    assert raw.sql[0].startswith("SET LOCAL statement_timeout = 30000; ")
    assert "SET LOCAL lock_timeout = 10000" in raw.sql[0]
    assert "SAVEPOINT ruana_stmt_1" in raw.sql[0]
    conn.commit()
    cur.execute("SELECT 3")
    assert len(_con_limites(raw.sql)) == 2


def test_limites_con_savepoint_aislado_como_primera_sentencia():
    raw = _Raw()
    conn = postgres_compat.PostgresCompatConnection(raw_conn=raw)
    cur = conn.cursor()
    with postgres_compat.savepoint_aislado(cur):
        cur.execute("SELECT 1")
    assert len(_con_limites(raw.sql)) == 1
    assert _con_limites(raw.sql)[0] == raw.sql[0]


def test_limites_en_consultas_sin_savepoint():
    for sql in ("PRAGMA table_info(aliados)", "SELECT name FROM sqlite_master WHERE type='table' AND name='x'"):
        raw = _Raw()
        postgres_compat.PostgresCompatConnection(raw_conn=raw).cursor().execute(sql)
        assert raw.sql[0].startswith("SET LOCAL statement_timeout")


def test_limites_se_pueden_desactivar(monkeypatch):
    for name in ("STATEMENT", "LOCK", "IDLE_TX"):
        monkeypatch.setenv(f"RUANA_DB_{name}_TIMEOUT_MS", "0")
    raw = _Raw()
    postgres_compat.PostgresCompatConnection(raw_conn=raw).cursor().execute("SELECT 1")
    assert not _con_limites(raw.sql)


def test_pool_y_conexiones_llevan_timeouts(monkeypatch):
    vistos = {}

    class _Pool:
        closed = False

        def __init__(self, **kwargs):
            vistos["pool"] = kwargs

        def open(self, wait=True):
            pass

    monkeypatch.setattr(postgres_compat, "ConnectionPool", _Pool)
    monkeypatch.setattr(postgres_compat, "_pools", {})
    postgres_compat.get_connection_pool("postgresql://fake/db")
    assert vistos["pool"]["timeout"] == 10
    for clave, valor in db_timeouts.parametros_conexion().items():
        assert vistos["pool"]["kwargs"][clave] == valor

    import psycopg

    monkeypatch.setattr(psycopg, "connect", lambda url, **kw: vistos.setdefault("lock", kw))
    _CONNECT_REAL("postgresql://fake/db")
    assert vistos["lock"]["connect_timeout"] == 10
    assert vistos["lock"]["tcp_user_timeout"] == 30000


def test_peticion_lenta_se_registra_sin_tokens(monkeypatch, caplog):
    monkeypatch.setattr(request_timing, "SLOW_REQUEST_MS", 0.0)
    app = Flask(__name__)
    request_timing.register_request_timing(app)
    app.add_url_rule("/api/apelacion/<token>", "a", lambda token: "ok")
    with caplog.at_level(logging.WARNING, logger="ruana.timing"):
        app.test_client().get("/api/apelacion/secreto-123")
    assert "ruta=/api/apelacion/<token>" in caplog.text
    assert "secreto-123" not in caplog.text
