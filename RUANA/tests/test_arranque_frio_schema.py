"""Arranque en frío sin ~60 s de init de esquema (30 nov 2026).

Cada worker de gunicorn ejecutaba ~317 sentencias de esquema contra el pooler en
su primera petición con BD (~60 s → 502 de Hosting). Ahora:
- marca de versión al día → 1 consulta y sin init (``schema_init fast_path``);
- versión distinta / sin marca / error al leerla → init completo con lock;
- el init usa SET LOCAL lock_timeout/statement_timeout;
- si falla, el worker sigue y se reintenta en segundo plano.
"""
from __future__ import annotations

import logging
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

import core.schema_lock as schema_lock
from core.services import schema_service

ROOT = Path(__file__).resolve().parents[1]


# --------------------------------------------------------------- fakes
class _RawCursor:
    def __init__(self, owner):
        self.owner = owner
        self._row = None

    def execute(self, sql, params=None):
        self.owner.queries.append(" ".join(sql.split()))
        if self.owner.error is not None:
            raise self.owner.error
        self._row = (self.owner.marker,) if self.owner.marker is not None else None

    def fetchone(self):
        return self._row


class _RawConn:
    def __init__(self, marker=None, error=None):
        self.marker = marker
        self.error = error
        self.queries = []

    def cursor(self):
        return _RawCursor(self)


class _PoolConn:
    """Imita PostgresCompatConnection (expone ``_conn`` crudo)."""

    def __init__(self, raw):
        self._conn = raw
        self.closed = False

    def cursor(self):  # pragma: no cover - el camino rápido usa el crudo
        raise AssertionError("el camino rápido no debe usar el cursor compat (SAVEPOINT por sentencia)")

    def close(self):
        self.closed = True


def _db(raw, url="postgresql://fake/fast"):
    conns = []

    def _connect():
        c = _PoolConn(raw)
        conns.append(c)
        return c

    return SimpleNamespace(settings=SimpleNamespace(database_url=url), _connect=_connect, conns=conns)


@pytest.fixture(autouse=True)
def _limpio(monkeypatch):
    schema_service._SCHEMA_OK_PROCESO.clear()
    monkeypatch.delenv("RUANA_SCHEMA_FORCE_FULL_INIT", raising=False)
    backfills = []
    monkeypatch.setattr(schema_service, "_lanzar_backfills_recurrentes", lambda db: backfills.append(db))
    yield backfills
    schema_service._SCHEMA_OK_PROCESO.clear()


def _no_full(monkeypatch):
    def boom(*_a, **_k):
        raise AssertionError("no debe hacer el init completo")

    monkeypatch.setattr(schema_lock, "run_with_schema_lock", boom)
    monkeypatch.setattr(schema_service, "_init_postgres_schema_unlocked", boom)


def _full_spy(monkeypatch, result="migrated"):
    calls = []

    def fake_run(url, migrate, **kw):
        calls.append(kw.get("version"))
        return result

    monkeypatch.setattr(schema_lock, "run_with_schema_lock", fake_run)
    return calls


# --------------------------------------------------------------- camino rápido
def test_marca_igual_una_consulta_y_sin_init_completo(monkeypatch, caplog, _limpio):
    _no_full(monkeypatch)
    raw = _RawConn(marker=schema_lock.schema_version())
    db = _db(raw)
    caplog.set_level(logging.INFO, logger="ruana.db.schema")

    assert schema_service._init_postgres_schema(db) == "fast_path"
    assert raw.queries == ["SELECT version FROM ruana_schema_init_marker WHERE id = 1"]
    assert all(c.closed for c in db.conns)  # la conexión vuelve al pool
    assert "schema_init fast_path" in caplog.text
    assert _limpio == [db]  # backfills idempotentes en segundo plano


def test_memo_por_proceso_no_repite_la_consulta(monkeypatch):
    _no_full(monkeypatch)
    raw = _RawConn(marker=schema_lock.schema_version())
    db = _db(raw)
    assert schema_service._init_postgres_schema(db) == "fast_path"
    assert schema_service._init_postgres_schema(db) == "fast_path"
    assert len(raw.queries) == 1


def test_marca_distinta_hace_init_completo(monkeypatch, caplog):
    calls = _full_spy(monkeypatch)
    raw = _RawConn(marker="version-vieja")
    caplog.set_level(logging.INFO, logger="ruana.db.schema")
    assert schema_service._init_postgres_schema(_db(raw)) == "migrated"
    assert calls == [schema_lock.schema_version()]
    assert "schema_init full" in caplog.text
    assert "motivo=version_distinta" in caplog.text


def test_sin_marca_hace_init_completo(monkeypatch):
    calls = _full_spy(monkeypatch)
    assert schema_service._init_postgres_schema(_db(_RawConn(marker=None))) == "migrated"
    assert len(calls) == 1


def test_error_al_leer_marca_cae_al_init_completo(monkeypatch, caplog):
    calls = _full_spy(monkeypatch)
    raw = _RawConn(error=RuntimeError('relation "ruana_schema_init_marker" does not exist'))
    caplog.set_level(logging.WARNING, logger="ruana.db.schema")
    assert schema_service._init_postgres_schema(_db(raw)) == "migrated"
    assert len(calls) == 1
    assert "schema_init marker_check_failed" in caplog.text


def test_forzar_init_completo_por_env(monkeypatch):
    calls = _full_spy(monkeypatch)
    monkeypatch.setenv("RUANA_SCHEMA_FORCE_FULL_INIT", "1")
    raw = _RawConn(marker=schema_lock.schema_version())
    assert schema_service._init_postgres_schema(_db(raw)) == "migrated"
    assert raw.queries == [] and len(calls) == 1


def test_init_fallido_no_se_memoriza(monkeypatch):
    calls = _full_spy(monkeypatch, result="failed")
    db = _db(_RawConn(marker=None))
    assert schema_service._init_postgres_schema(db) == "failed"
    assert schema_service._init_postgres_schema(db) == "failed"
    assert len(calls) == 2  # el siguiente intento vuelve a probar


# ------------------------------------------------- marca con el lock real (FakeServer)
from tests.test_schema_lock_y_cierre_pool import FakeServer  # noqa: E402

_REAL_RUN_WITH_SCHEMA_LOCK = schema_lock.run_with_schema_lock


def _run_real_lock(monkeypatch, server, migrate_result):
    real = _REAL_RUN_WITH_SCHEMA_LOCK

    def run(url, migrate, **kw):
        return real(url, migrate, connect=server.connect, timeout_s=1, poll_s=0.01, **kw)

    monkeypatch.setattr(schema_lock, "run_with_schema_lock", run)
    monkeypatch.setattr(schema_service, "_init_postgres_schema_unlocked", lambda db: migrate_result)


def test_init_completo_ok_actualiza_la_marca(monkeypatch):
    server = FakeServer()
    _run_real_lock(monkeypatch, server, True)
    assert schema_service._init_postgres_schema(_db(_RawConn(marker="vieja"))) == "migrated"
    assert server.marker[0] == schema_lock.schema_version()
    # La sesión del lock también lleva sus timeouts con SET LOCAL.
    sets = [s for c in server.connections for s in c.set_locals]
    assert "SET LOCAL lock_timeout = '5s'" in sets
    assert "SET LOCAL statement_timeout = '30s'" in sets


def test_init_parcial_o_fallido_no_graba_marca(monkeypatch):
    for res, esperado in (("partial", "partial"), (False, "failed")):
        schema_service._SCHEMA_OK_PROCESO.clear()
        server = FakeServer()
        _run_real_lock(monkeypatch, server, res)
        assert schema_service._init_postgres_schema(_db(_RawConn(marker="vieja"))) == esperado
        assert server.marker is None


def test_migrado_sin_lock_graba_marca_despues(monkeypatch):
    server = FakeServer()
    server.lock_owner = object()  # otro proceso tiene el lock → se agota la espera
    _run_real_lock(monkeypatch, server, True)
    assert schema_service._init_postgres_schema(_db(_RawConn(marker=None))) == "migrated_without_lock"
    assert server.marker and server.marker[0] == schema_lock.schema_version()


# --------------------------------------------------------------- versión automática
def test_version_es_huella_automatica_de_los_ficheros_de_esquema(tmp_path):
    base = Path(schema_lock.__file__).resolve().parent
    for rel in schema_lock.SCHEMA_SOURCE_FILES:
        assert (base / rel).is_file(), rel
    assert "services/schema_service.py" in schema_lock.SCHEMA_SOURCE_FILES
    a, b = tmp_path / "schema_service.py", tmp_path / "schema_repo.py"
    a.write_text("CREATE TABLE x (id INT)")
    b.write_text("helpers")
    v1 = schema_lock.schema_version([a, b])
    b.write_text("helpers 2")
    assert schema_lock.schema_version([a, b]) != v1
    assert schema_lock.schema_version() == schema_lock.schema_version()  # estable


def test_version_con_fichero_ilegible_nunca_coincide(tmp_path):
    falta = tmp_path / "no_existe.py"
    assert schema_lock.schema_version([falta]) != schema_lock.schema_version([falta])


# --------------------------------------------------------------- SET LOCAL
class _RawExecConn:
    def __init__(self):
        self.sql = []

    def execute(self, sql, params=None):
        self.sql.append(sql)


class _CompatConn:
    def __init__(self):
        self._conn = _RawExecConn()
        self.log = []

    def cursor(self):
        log = self.log

        class C:
            def execute(self, sql, params=None):
                log.append(sql)

        return C()

    def commit(self):
        self.log.append("COMMIT")

    def rollback(self):
        self.log.append("ROLLBACK")

    def close(self):
        self.log.append("CLOSE")


def test_timeouts_con_set_local_en_cada_transaccion():
    inner = _CompatConn()
    conn = schema_service._ConexionTimeoutsLocales(inner)
    cur = conn.cursor()
    cur.execute("CREATE TABLE IF NOT EXISTS a (id INT)")
    cur.execute("CREATE TABLE IF NOT EXISTS b (id INT)")
    conn.commit()
    cur.execute("CREATE TABLE IF NOT EXISTS c (id INT)")
    conn.rollback()
    conn.close()
    esperado = "SET LOCAL lock_timeout = '5s'; SET LOCAL statement_timeout = '30s'"
    # Una vez por transacción (no por sentencia), siempre LOCAL.
    assert inner._conn.sql == [esperado, esperado]
    assert all("SET LOCAL" in s and "SET lock_timeout" not in s for s in inner._conn.sql)


def test_timeouts_configurables_y_validados(monkeypatch):
    monkeypatch.setenv("RUANA_SCHEMA_INIT_LOCK_TIMEOUT", "2s")
    monkeypatch.setenv("RUANA_SCHEMA_INIT_STATEMENT_TIMEOUT", "1; DROP TABLE aliados")
    sql = schema_lock.sql_timeouts_locales()
    assert "lock_timeout = '2s'" in sql
    assert "statement_timeout = '30s'" in sql  # valor inválido → por defecto


def test_init_unlocked_envuelve_la_conexion_con_timeouts():
    src = Path(schema_service.__file__).read_text(encoding="utf-8")
    idx = src.index("def _init_postgres_schema_unlocked")
    block = src[idx: idx + 800]
    assert "_ConexionTimeoutsLocales(db._connect())" in block


def test_init_unlocked_parcial_si_falla_un_paso_aislado(monkeypatch):
    """Un paso aislado que falla → "partial" (sin marca), no True."""
    from unittest.mock import MagicMock

    db = MagicMock()
    db._connect.return_value = _CompatConn()
    db._migrar_cp_auto_split_v1_si_procede.side_effect = RuntimeError("canceling statement due to lock timeout")
    for name in ("_asegurar_ids_serial_tablas_financieras", "_migrar_notificaciones_clave_unica",
                 "_migrar_competencia_postgres", "_migrar_payment_conflicts_postgres",
                 "_asegurar_tabla_migraciones"):
        monkeypatch.setattr(schema_service, name, lambda *a, **k: None)
    assert schema_service._init_postgres_schema_unlocked(db) == "partial"


# --------------------------------------------------------------- reintento en el worker
def _dbm_stub():
    from core.db_manager import DBManager

    inst = DBManager.__new__(DBManager)
    inst.backend = "postgres"
    inst.schema_init_result = None
    inst.schema_init_ms = None
    inst._schema_retry_at = None
    inst._schema_retry_backoff_s = 0.0
    inst._schema_retry_lock = threading.Lock()
    return inst


def test_init_fallido_no_tumba_el_worker_y_reintenta_en_segundo_plano(monkeypatch, caplog):
    inst = _dbm_stub()
    resultados = iter(["failed", "fast_path"])
    monkeypatch.setattr(type(inst), "_init_postgres_schema", lambda self: next(resultados))
    caplog.set_level(logging.WARNING, logger="ruana.db.schema")

    assert inst._ejecutar_init_postgres() == "failed"
    assert inst._schema_retry_at is not None
    assert "schema_init retry_programado" in caplog.text
    assert inst.reintentar_init_esquema_si_procede() is False  # aún en backoff

    inst._schema_retry_at = time.monotonic() - 1
    assert inst.reintentar_init_esquema_si_procede() is True
    for _ in range(100):
        if inst.schema_init_result == "fast_path":
            break
        time.sleep(0.01)
    assert inst.schema_init_result == "fast_path"
    assert inst._schema_retry_at is None


def test_init_que_lanza_excepcion_se_trata_como_fallo(monkeypatch):
    inst = _dbm_stub()

    def boom(self):
        raise RuntimeError("canceling statement due to statement timeout")

    monkeypatch.setattr(type(inst), "_init_postgres_schema", boom)
    assert inst._ejecutar_init_postgres() == "failed"
    assert inst._schema_retry_at is not None


# --------------------------------------------------------------- /api/health?db=1
def test_health_sin_db_no_toca_la_bd(client, monkeypatch):
    import web.blueprints.catalogo_bp as bp

    monkeypatch.setattr(bp, "get_db", lambda: (_ for _ in ()).throw(AssertionError("no BD")))
    resp = client.get("/api/health")
    assert resp.status_code == 200 and "schema_init" not in resp.get_json()


def test_health_db_informa_del_init(client, monkeypatch):
    import web.blueprints.catalogo_bp as bp

    fake = SimpleNamespace(backend="postgres", schema_init_result="fast_path", schema_init_ms=120)
    monkeypatch.setattr(bp, "get_db", lambda: fake)
    data = client.get("/api/health?db=1").get_json()
    assert data["db"] == "ok"
    assert data["schema_init"] == "fast_path"
    assert data["schema_init_ms"] == 120


# --------------------------------------------------------------- pasos que capturan su error
class _PgError(Exception):
    def __init__(self, msg, sqlstate):
        super().__init__(msg)
        self.sqlstate = sqlstate


def _lock_timeout():
    return _PgError("canceling statement due to lock timeout", "55P03")


class _CursorQueFalla:
    """Cursor que lanza ``exc_factory()`` en las sentencias que contienen ``patron``."""

    def __init__(self, patron, exc_factory):
        self.patron = patron
        self.exc_factory = exc_factory
        self.sql = []

    def execute(self, sql, params=None):
        self.sql.append(sql)
        if self.patron and self.patron in sql:
            raise self.exc_factory()

    def fetchall(self):
        return []

    def fetchone(self):
        return None


_DB_PG = SimpleNamespace(backend="postgres")

# (facade en DBManager o función del módulo, patrón SQL que falla, nombre del paso)
SITIOS_QUE_CAPTURAN = [
    ("_migrar_solicitudes_proximidad", "ADD COLUMN IF NOT EXISTS destino", "solicitudes_proximidad"),
    ("_migrar_solicitudes_candidato", "candidato_por_nombre", "solicitudes_candidato"),
    ("_migrar_solicitudes_semanales", "solicitudes_semanales_respuestas", "solicitudes_semanales"),
    ("_migrar_invitaciones_solicitud_id", "idx_invitaciones_solicitud_id", "invitaciones_solicitud_id"),
    ("_migrar_aliados_invitado_por", "idx_aliados_invitado_por", "aliados_invitado_por_indice"),
    ("_migrar_aliados_pin_personal", "pin_hash", "aliados_pin_personal"),
    ("_migrar_pago_manual_allowlist", "CREATE TABLE IF NOT EXISTS ruana_metodos_pago_manual", "pago_manual_allowlist"),
    ("_migrar_pago_manual_allowlist", "GRANT SELECT, INSERT", "acceso_metodos_pago_manual_1"),
    ("_migrar_notificaciones_clave_unica", "clave_unica", "notificaciones_clave_unica"),
]


def _fake_unlocked_db(monkeypatch, sitio, cursor):
    """DB falsa para _init_postgres_schema_unlocked: todo no-op salvo ``sitio`` (real)."""
    from unittest.mock import MagicMock

    db = MagicMock()
    db.backend = "postgres"
    db._connect.return_value = _CompatConn()
    for name in ("_asegurar_ids_serial_tablas_financieras", "_migrar_competencia_postgres",
                 "_migrar_payment_conflicts_postgres", "_asegurar_tabla_migraciones",
                 "_migrar_notificaciones_clave_unica"):
        monkeypatch.setattr(schema_service, name, lambda *a, **k: None)
    fn = _REAL_SITIOS[sitio]
    if sitio == "_migrar_notificaciones_clave_unica":
        monkeypatch.setattr(schema_service, sitio, lambda _db, conn, _cur: fn(_DB_PG, conn, cursor))
    else:
        getattr(db, sitio).side_effect = lambda conn, _cur: fn(_DB_PG, conn, cursor)
    return db


_REAL_SITIOS = {name: getattr(schema_service, name) for name, _, _ in SITIOS_QUE_CAPTURAN}


@pytest.mark.parametrize("sitio,patron,paso", SITIOS_QUE_CAPTURAN)
def test_paso_que_captura_su_error_deja_init_parcial(monkeypatch, caplog, sitio, patron, paso):
    cursor = _CursorQueFalla(patron, _lock_timeout)
    db = _fake_unlocked_db(monkeypatch, sitio, cursor)
    caplog.set_level(logging.WARNING, logger="ruana.db.schema")
    assert schema_service._init_postgres_schema_unlocked(db) == "partial"
    assert any(patron in s for s in cursor.sql)  # de verdad se ejecutó y falló
    assert f"schema_init aviso paso={paso}" in caplog.text
    assert "schema_init partial pasos=" in caplog.text and paso in caplog.text


@pytest.mark.parametrize("sitio,patron,paso", SITIOS_QUE_CAPTURAN[:4])
def test_paso_que_captura_su_error_no_graba_marca(monkeypatch, sitio, patron, paso):
    cursor = _CursorQueFalla(patron, _lock_timeout)
    db = _fake_unlocked_db(monkeypatch, sitio, cursor)
    db.settings = SimpleNamespace(database_url="postgresql://fake/partial")
    db._connect.side_effect = [_PoolConn(_RawConn(marker="vieja")), _CompatConn()]
    server = FakeServer()

    def run(url, migrate, **kw):
        return _REAL_RUN_WITH_SCHEMA_LOCK(url, migrate, connect=server.connect, timeout_s=1, poll_s=0.01, **kw)

    monkeypatch.setattr(schema_lock, "run_with_schema_lock", run)
    assert schema_service._init_postgres_schema(db) == "partial"
    assert server.marker is None


def test_sin_errores_init_completo_y_marca(monkeypatch):
    cursor = _CursorQueFalla(None, _lock_timeout)
    db = _fake_unlocked_db(monkeypatch, "_migrar_pago_manual_allowlist", cursor)
    assert schema_service._init_postgres_schema_unlocked(db) is True


@pytest.mark.parametrize("sqlstate", ["42501", "42704", "42710"])
def test_grant_sin_privilegio_es_esperado_y_permite_marca(monkeypatch, sqlstate):
    """GRANT/REVOKE/POLICY sin privilegio, rol inexistente o policy duplicada: por diseño."""
    def err():
        return _PgError("permission denied / role does not exist", sqlstate)

    class _CursorGrantFalla(_CursorQueFalla):
        def execute(self, sql, params=None):
            self.sql.append(sql)
            if any(k in sql for k in ("GRANT", "REVOKE", "CREATE POLICY")):
                raise err()

    cursor = _CursorGrantFalla(None, err)
    db = _fake_unlocked_db(monkeypatch, "_migrar_pago_manual_allowlist", cursor)
    db.settings = SimpleNamespace(database_url="postgresql://fake/grant")
    db._connect.side_effect = [_PoolConn(_RawConn(marker="vieja")), _CompatConn()]
    server = FakeServer()

    def run(url, migrate, **kw):
        return _REAL_RUN_WITH_SCHEMA_LOCK(url, migrate, connect=server.connect, timeout_s=1, poll_s=0.01, **kw)

    monkeypatch.setattr(schema_lock, "run_with_schema_lock", run)
    assert schema_service._init_postgres_schema(db) == "migrated"
    assert sum(1 for s in cursor.sql if "GRANT" in s or "REVOKE" in s or "CREATE POLICY" in s) == 4
    assert server.marker and server.marker[0] == schema_lock.schema_version()


def test_grant_con_otro_error_si_cuenta():
    avisos = []
    tok = schema_service._AVISOS_INIT.set(avisos)
    try:
        schema_service._asegurar_acceso_app_metodos_pago_manual(_CursorQueFalla("GRANT SELECT", _lock_timeout))
    finally:
        schema_service._AVISOS_INIT.reset(tok)
    assert avisos == ["acceso_metodos_pago_manual_1"]


def test_tabla_notificaciones_inexistente_es_esperado():
    avisos = []
    tok = schema_service._AVISOS_INIT.set(avisos)
    try:
        schema_service._migrar_notificaciones_clave_unica(
            _DB_PG, None, _CursorQueFalla("clave_unica", lambda: _PgError("no existe", "42P01"))
        )
    finally:
        schema_service._AVISOS_INIT.reset(tok)
    assert avisos == []


def test_add_column_duplicada_en_pago_manual_es_esperado():
    avisos = []
    tok = schema_service._AVISOS_INIT.set(avisos)
    try:
        schema_service._migrar_pago_manual_allowlist(
            _DB_PG, None, _CursorQueFalla("ALTER TABLE ruana_metodos_pago_manual ADD COLUMN",
                                          lambda: _PgError("already exists", "42701"))
        )
    finally:
        schema_service._AVISOS_INIT.reset(tok)
    assert avisos == []


def test_sqlstate_se_lee_aunque_compat_lo_envuelva():
    import sqlite3

    try:
        try:
            raise _PgError("dup", "23505")
        except _PgError as inner:
            raise sqlite3.IntegrityError("dup") from inner
    except sqlite3.IntegrityError as outer:
        assert schema_service._sqlstate(outer) == "23505"


def test_fuera_del_init_no_se_registra_nada():
    assert schema_service._AVISOS_INIT.get() is None
    assert schema_service._registrar_aviso_init("x", _lock_timeout()) is False


def test_no_quedan_prints_de_aviso_sin_registrar_en_schema_service():
    """Todo ``except`` que imprime un aviso y sigue pasa por _registrar_aviso_init."""
    src = Path(schema_service.__file__).read_text(encoding="utf-8")
    import re

    sueltos = [m.group(0) for m in re.finditer(r'print\(f"\[RUANA\]\[DB\] Aviso[^\n]*', src)]
    assert sueltos == ['print(f"[RUANA][DB] Aviso migrar {paso}: {exc}")']


def test_sql_de_acceso_pago_manual_sin_placeholders_sueltos():
    """El DO $$ del GRANT de secuencia llevaba '%s' sin parámetros: psycopg lo
    rechazaba en cliente en cada arranque (ProgrammingError, sin SQLSTATE)."""
    cursor = _CursorQueFalla(None, _lock_timeout)
    schema_service._asegurar_acceso_app_metodos_pago_manual(cursor)
    assert len(cursor.sql) == 4
    assert all("%" not in s for s in cursor.sql)
