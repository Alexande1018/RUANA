"""Regresión: SAVEPOINT de la búsqueda de candidatos de Red Centro / Red regional en Postgres.

Producción (10 dic): «[RUANA][RED_CENTRO] Fallo buscando candidatos (fail-closed)» con
psycopg.errors.InvalidSavepointSpecification: savepoint "red_centro_cands" does not exist.

Causa: PostgresCompatCursor.execute envuelve CADA sentencia en su propio savepoint
(ruana_stmt_N) y lo libera al acabar; RELEASE SAVEPOINT x destruye también los
savepoints creados después de x. Así, cursor.execute("SAVEPOINT red_centro_cands")
se creaba dentro de ruana_stmt_N y moría al instante, y el RELEASE explícito de
después fallaba SIEMPRE (la búsqueda quedaba fail-closed: lista vacía).

Los tests de abajo modelan la semántica de savepoints de Postgres con un doble
(sin base de datos). Además hay una prueba contra un Postgres real que solo corre
si se define RUANA_TEST_PG_URL.
"""
from __future__ import annotations

import logging
import os
from types import SimpleNamespace

import psycopg
import pytest

from core.postgres_compat import (
    PostgresCompatConnection,
    SavepointNoDisponible,
    savepoint_aislado,
)
from core.services import red_centro_service as rc
from core.services import red_regional_service as rr


class _RawPG:
    """Doble de la conexión psycopg con la semántica de savepoints de Postgres."""

    def __init__(self):
        self.stack: list[str] = []
        self.abortada = False
        self.executed: list[str] = []
        self.info = self

    @property
    def transaction_status(self) -> int:
        return 3 if self.abortada else 2  # INERROR / INTRANS

    def _falla(self, exc):
        self.abortada = True
        raise exc

    def execute(self, sql: str):
        self.executed.append(sql)
        s = sql.strip()
        up = s.upper()
        if up.startswith("ROLLBACK TO SAVEPOINT "):
            nombre = s.split()[-1]
            if nombre not in self.stack:
                self._falla(psycopg.errors.InvalidSavepointSpecification(f'savepoint "{nombre}" does not exist'))
            del self.stack[self.stack.index(nombre) + 1:]
            self.abortada = False
            return
        if up.startswith("RELEASE SAVEPOINT "):
            nombre = s.split()[-1]
            if self.abortada:
                raise psycopg.errors.InFailedSqlTransaction("current transaction is aborted")
            if nombre not in self.stack:
                self._falla(psycopg.errors.InvalidSavepointSpecification(f'savepoint "{nombre}" does not exist'))
            # Postgres: libera el savepoint y todos los creados después.
            del self.stack[self.stack.index(nombre):]
            return
        if up.startswith("SAVEPOINT "):
            if self.abortada:
                raise psycopg.errors.InFailedSqlTransaction("current transaction is aborted")
            self.stack.append(s.split()[-1])
            return
        raise AssertionError(sql)

    def cursor(self):
        return _InnerCursor(self)


class _InnerCursor:
    description = None

    def __init__(self, raw: _RawPG):
        self.raw = raw

    def execute(self, sql, params=None):
        if self.raw.abortada:
            raise psycopg.errors.InFailedSqlTransaction("current transaction is aborted")
        if sql.strip().upper().startswith(("SAVEPOINT ", "RELEASE ", "ROLLBACK TO ")):
            self.raw.execute(sql)  # el servidor interpreta igual el SQL venga de donde venga
            return
        if "BOOM" in sql:
            self.raw.abortada = True
            raise RuntimeError("consulta rota")
        self.raw.executed.append(sql)

    def fetchone(self):
        return None

    def fetchall(self):
        return []

    def close(self):
        pass


@pytest.fixture
def pg():
    raw = _RawPG()
    conn = PostgresCompatConnection(raw_conn=raw)
    return raw, conn.cursor(), SimpleNamespace(backend="postgres")


@pytest.fixture(autouse=True)
def _pilotos_on(monkeypatch):
    monkeypatch.setattr(rc, "piloto_habilitado", lambda *a, **k: True)
    monkeypatch.setattr(rr, "piloto_habilitado", lambda *a, **k: True)


MODULOS = [
    pytest.param(lambda db, cur, **kw: rc.candidatos_red(db, cur, "1", "fontanero", **kw), rc, id="red_centro"),
    pytest.param(lambda db, cur, **kw: rr.candidatos_red(db, cur, "1", "fontanero", **kw), rr, id="red_regional"),
]


def test_causa_raiz_savepoint_por_cursor_execute_se_pierde(pg):
    """Documenta el bug: el SAVEPOINT lanzado por cursor.execute muere con el del adaptador."""
    raw, cur, _db = pg
    cur.execute("SELECT 1")
    cur.execute("SAVEPOINT red_centro_cands")
    assert "red_centro_cands" not in raw.stack
    with pytest.raises(psycopg.errors.InvalidSavepointSpecification):
        cur.execute("RELEASE SAVEPOINT red_centro_cands")


@pytest.mark.parametrize("buscar,mod", MODULOS)
def test_busqueda_ok_devuelve_candidatos_sin_fallo(pg, monkeypatch, caplog, buscar, mod):
    raw, cur, db = pg

    def impl(db_, cur_, *a, **k):
        cur_.execute("SELECT 1")
        return [{"codigo": "84957", "red_centro": True}]

    monkeypatch.setattr(mod, "_candidatos_red_impl", impl)
    with caplog.at_level(logging.WARNING):
        res = buscar(db, cur)
    assert res == [{"codigo": "84957", "red_centro": True}]
    assert not [r for r in caplog.records if "fail-closed" in r.getMessage() or "Fallo buscando" in r.getMessage()]
    assert raw.stack == []  # ningún savepoint queda abierto
    assert raw.transaction_status == 2


@pytest.mark.parametrize("buscar,mod", MODULOS)
def test_error_real_sigue_fail_closed_y_la_transaccion_del_caller_sobrevive(pg, monkeypatch, buscar, mod):
    raw, cur, db = pg

    def impl(db_, cur_, *a, **k):
        cur_.execute("SELECT BOOM")
        return [{"codigo": "x"}]

    monkeypatch.setattr(mod, "_candidatos_red_impl", impl)
    assert buscar(db, cur) == []
    # La transacción del caller (crear solicitud) sigue usable.
    assert raw.transaction_status == 2
    cur.execute("SELECT 1")
    assert raw.stack == []


@pytest.mark.parametrize("buscar,mod", MODULOS)
def test_fallo_al_liberar_no_convierte_resultado_en_sin_candidatos(pg, monkeypatch, caplog, buscar, mod):
    """Si algo destruyó el savepoint antes del RELEASE, el resultado ya calculado se conserva."""
    raw, cur, db = pg

    def impl(db_, cur_, *a, **k):
        cur_.execute("SELECT 1")
        raw.stack.clear()  # p. ej. un RELEASE/ROLLBACK de un nivel superior
        return [{"codigo": "51724"}]

    monkeypatch.setattr(mod, "_candidatos_red_impl", impl)
    with caplog.at_level(logging.WARNING):
        assert buscar(db, cur) == [{"codigo": "51724"}]
    assert any("savepoint" in r.getMessage().lower() for r in caplog.records)


@pytest.mark.parametrize("buscar,mod", MODULOS)
def test_transaccion_ya_abortada_no_revienta_y_devuelve_vacio(pg, buscar, mod):
    raw, cur, db = pg
    raw.abortada = True
    assert buscar(db, cur) == []


def test_savepoint_aislado_reentrante_usa_nombres_distintos(pg):
    raw, cur, _db = pg
    with savepoint_aislado(cur, "red_centro_cands") as externo:
        cur.execute("SELECT 1")
        with savepoint_aislado(cur, "red_centro_cands") as interno:
            assert interno != externo
            cur.execute("SELECT 1")
            assert raw.stack == [externo, interno]
        assert raw.stack == [externo]
    assert raw.stack == []


def test_savepoint_aislado_no_disponible_si_no_hay_transaccion(pg):
    raw, cur, _db = pg
    raw.abortada = True
    with pytest.raises(SavepointNoDisponible):
        with savepoint_aislado(cur, "x"):
            pytest.fail("no debe ejecutarse el cuerpo")


def test_sqlite_no_usa_savepoints(monkeypatch):
    """En SQLite (tests/local) no se emite ningún SAVEPOINT."""
    monkeypatch.setattr(rc, "_candidatos_red_impl", lambda *a, **k: [{"codigo": "1"}])

    class Cur:
        def execute(self, *a, **k):  # pragma: no cover - no debe llamarse
            raise AssertionError("no debe ejecutar SQL")

    assert rc.candidatos_red(SimpleNamespace(backend="sqlite"), Cur(), "1", "fontanero") == [{"codigo": "1"}]


@pytest.mark.skipif(not os.environ.get("RUANA_TEST_PG_URL"), reason="requiere Postgres real (RUANA_TEST_PG_URL)")
@pytest.mark.parametrize("buscar,mod", MODULOS)
def test_postgres_real_candidatos_con_adaptador_compat(monkeypatch, buscar, mod):
    from psycopg.rows import dict_row

    raw = psycopg.connect(os.environ["RUANA_TEST_PG_URL"], row_factory=dict_row, prepare_threshold=None)
    try:
        conn = PostgresCompatConnection(raw_conn=raw)
        cur = conn.cursor()
        db = SimpleNamespace(backend="postgres")

        def impl(db_, cur_, *a, **k):
            cur_.execute("SELECT 1 AS x")
            return [{"codigo": "84957"}]

        monkeypatch.setattr(mod, "_candidatos_red_impl", impl)
        assert buscar(db, cur) == [{"codigo": "84957"}]
        # Y un error real dentro tampoco aborta la transacción del caller.
        monkeypatch.setattr(mod, "_candidatos_red_impl", lambda *a, **k: cur.execute("SELECT * FROM tabla_que_no_existe"))
        assert buscar(db, cur) == []
        cur.execute("SELECT 1 AS ok")
        assert cur.fetchone()["ok"] == 1
    finally:
        raw.rollback()
        raw.close()
