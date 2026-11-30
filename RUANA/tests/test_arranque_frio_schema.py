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
