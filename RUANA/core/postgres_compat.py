"""Small sqlite3-style wrapper over psycopg for the current RUANA DBManager.

This is a migration bridge, not a long-term abstraction. It lets the existing
SQLite-oriented code run against Supabase Postgres while we gradually replace
raw SQL with explicit Postgres queries.
"""

from __future__ import annotations

import atexit
import logging
import os
import re
import sqlite3
import threading
from collections.abc import Mapping
from contextlib import contextmanager
from typing import Any, Iterable, Optional

import psycopg
from psycopg.rows import dict_row
from psycopg_pool import ConnectionPool

from core.db_timeouts import parametros_conexion, pool_timeout_s, sql_limites_transaccion

logger = logging.getLogger(__name__)

_pools: dict[str, ConnectionPool] = {}
_pools_lock = threading.Lock()

# SchemaRepo.tabla_existe usa `SELECT name FROM sqlite_master ... name=?`.
# Solo se traducía el literal `name='tabla'` y `SELECT 1 ... name=?`; el
# placeholder con SELECT name abortaba todo el init de Postgres (sqlite_master
# no existe) y dejaba stripe_webhook_events.id sin DEFAULT SERIAL.
_SQLITE_MASTER_RE = re.compile(
    r"^\s*SELECT\s+(name|1)\s+FROM\s+sqlite_master\s+"
    r"WHERE\s+type\s*=\s*'(table|index)'\s+AND\s+name\s*=\s*(?:\?|'([^']+)')"
    r"(?:\s+LIMIT\s+\d+)?\s*;?\s*$",
    re.IGNORECASE | re.DOTALL,
)


def _pool_min_size() -> int:
    return max(1, int(os.environ.get("RUANA_DB_POOL_MIN", "1")))


def _pool_max_size() -> int:
    return max(1, int(os.environ.get("RUANA_DB_POOL_MAX", "10")))


# El keepalive de Cloud Run pega a /api/health y no toca la base de datos, así que
# el proceso sigue vivo con conexiones idle. Supabase/Postgres las cierra y el
# primer uso real (motor semanal, ciclo financiero) recibe un 500.
# psycopg_pool no tiene pool_pre_ping ni pool_recycle: `check` hace el ping y
# max_lifetime / max_idle reciclan la conexión (equivalente a pool_recycle).
_CHECK_LATIDO: dict = {}

_POOL_MAX_LIFETIME_S = 300.0
_POOL_MAX_IDLE_S = 280.0


def _pool_close_timeout_s() -> float:
    try:
        return max(0.0, float(os.environ.get("RUANA_DB_POOL_CLOSE_TIMEOUT_S", "5")))
    except ValueError:
        return 5.0


def close_pool() -> None:
    """Cierra todos los pools (tests / apagado ordenado). Idempotente.

    Se llama al salir del proceso (atexit) y desde el hook ``worker_exit`` de
    gunicorn (RUANA/gunicorn.conf.py). Llamarla varias veces no hace nada malo.
    """
    global _pools
    with _pools_lock:
        pools = list(_pools.values())
        _pools.clear()
    for pool in pools:
        try:
            if not getattr(pool, "closed", False):
                pool.close(timeout=_pool_close_timeout_s())
        except Exception:
            try:
                logging.getLogger("ruana.db.pool").warning("Error cerrando pool Postgres", exc_info=True)
            except Exception:
                pass


# Apagado ordenado: Cloud Run manda SIGTERM → gunicorn para los workers →
# el intérprete sale y atexit cierra el pool (evita el aviso de pool sin cerrar).
atexit.register(close_pool)


class CompatRow(Mapping):
    def __init__(self, data: dict[str, Any], order: list[str]):
        self._data = data
        self._order = order

    def __getitem__(self, key: Any) -> Any:
        if isinstance(key, int):
            return self._data[self._order[key]]
        return self._data[key]

    def __iter__(self):
        return iter(self._data)

    def __len__(self) -> int:
        return len(self._data)

    def get(self, key: str, default: Any = None) -> Any:
        return self._data.get(key, default)

    def keys(self):
        return self._data.keys()


def _replace_placeholders(sql: str) -> str:
    out: list[str] = []
    in_single = False
    in_double = False
    i = 0
    while i < len(sql):
        ch = sql[i]
        if ch == "'" and not in_double:
            in_single = not in_single
        elif ch == '"' and not in_single:
            in_double = not in_double
        if ch == "?" and not in_single and not in_double:
            out.append("%s")
        else:
            out.append(ch)
        i += 1
    return "".join(out)


def _translate_sql(sql: str) -> str:
    translated = sql.strip()

    translated = re.sub(
        r"INSERT\s+OR\s+IGNORE\s+INTO\s+",
        "INSERT INTO ",
        translated,
        flags=re.IGNORECASE,
    )
    if re.match(r"INSERT\s+INTO\s+", translated, flags=re.IGNORECASE) and " OR IGNORE " in sql.upper():
        translated = f"{translated} ON CONFLICT DO NOTHING"

    # INSERT OR REPLACE INTO t (a,b,...) VALUES (...) → upsert on primera columna (PK típica)
    replace_match = re.match(
        r"INSERT\s+OR\s+REPLACE\s+INTO\s+(\w+)\s*\(([^)]+)\)\s*VALUES\s*\(([^)]+)\)\s*;?\s*$",
        translated,
        flags=re.IGNORECASE | re.DOTALL,
    )
    if replace_match:
        table, cols_raw, vals_raw = replace_match.groups()
        cols = [c.strip() for c in cols_raw.split(",") if c.strip()]
        if cols:
            pk = cols[0]
            updates = ", ".join(f"{c} = EXCLUDED.{c}" for c in cols[1:]) or f"{pk} = EXCLUDED.{pk}"
            translated = (
                f"INSERT INTO {table} ({cols_raw}) VALUES ({vals_raw}) "
                f"ON CONFLICT ({pk}) DO UPDATE SET {updates}"
            )

    translated = re.sub(
        r"datetime\('now',\s*'-([0-9]+)\s+day'\)",
        r"(now() - interval '\1 day')",
        translated,
        flags=re.IGNORECASE,
    )
    translated = re.sub(
        r"datetime\('now',\s*'-([0-9]+)\s+days'\)",
        r"(now() - interval '\1 days')",
        translated,
        flags=re.IGNORECASE,
    )
    translated = re.sub(
        r"datetime\('now',\s*'-([0-9]+)\s+hour'\)",
        r"(now() - interval '\1 hour')",
        translated,
        flags=re.IGNORECASE,
    )
    translated = re.sub(
        r"datetime\('now',\s*'-([0-9]+)\s+hours'\)",
        r"(now() - interval '\1 hours')",
        translated,
        flags=re.IGNORECASE,
    )
    translated = re.sub(r"datetime\('now'\)", "now()", translated, flags=re.IGNORECASE)
    translated = re.sub(r"date\('now'(?:,\s*'localtime')?\)", "current_date", translated, flags=re.IGNORECASE)
    translated = re.sub(r"date\(([^()]+)\)", r"(\1)::date", translated, flags=re.IGNORECASE)
    translated = re.sub(r"datetime\(([^()]+)\)", r"\1", translated, flags=re.IGNORECASE)

    translated = re.sub(
        r"strftime\('%H',\s*([^)]+)\)",
        r"to_char(\1, 'HH24')",
        translated,
        flags=re.IGNORECASE,
    )
    translated = re.sub(
        r"strftime\('%Y-%m',\s*([^)]+)\)",
        r"to_char(\1::timestamp, 'YYYY-MM')",
        translated,
        flags=re.IGNORECASE,
    )
    translated = re.sub(
        r"julianday\('now'\)\s*-\s*julianday\(([^)]+)\)",
        r"(extract(epoch from (now() - \1)) / 86400.0)",
        translated,
        flags=re.IGNORECASE,
    )
    translated = re.sub(
        r"julianday\('now',\s*'localtime'\)\s*-\s*julianday\(MAX\(([^)]+)\)\)",
        r"(extract(epoch from (now() - max(\1))) / 86400.0)",
        translated,
        flags=re.IGNORECASE,
    )
    translated = translated.replace("AUTOINCREMENT", "")
    # SQLite COLLATE NOCASE no existe en Postgres: "collation nocase does not exist"
    # aborta la transacción y el siguiente INSERT (p. ej. aliados) falla con
    # "current transaction is aborted, commands ignored until end of transaction block".
    translated = re.sub(
        r"\s+COLLATE\s+(?:NOCASE|\"nocase\")\b",
        "",
        translated,
        flags=re.IGNORECASE,
    )
    translated = _replace_placeholders(translated)
    return translated



class SavepointNoDisponible(Exception):
    """No se pudo abrir el SAVEPOINT (transacción abortada, sin transacción, etc.)."""


@contextmanager
def savepoint_aislado(cursor, prefijo: str = "ruana_sp"):
    """SAVEPOINT explícito del caller, seguro con el adaptador Postgres.

    Por qué existe: PostgresCompatCursor.execute envuelve CADA sentencia en su
    propio SAVEPOINT (ruana_stmt_N) y lo libera al terminar. En Postgres,
    RELEASE SAVEPOINT x también destruye los savepoints creados después de x.
    Por tanto cursor.execute("SAVEPOINT mio") creaba "mio" dentro de
    ruana_stmt_N y el RELEASE automático de este lo borraba al instante; el
    RELEASE SAVEPOINT mio posterior fallaba con
    InvalidSavepointSpecification: savepoint "mio" does not exist.

    Aquí SAVEPOINT / RELEASE / ROLLBACK TO se ejecutan directamente sobre la
    conexión psycopg (sin envoltorio), con un nombre único por uso (reentrante).
    Las sentencias del cuerpo siguen usando su savepoint por sentencia, anidado
    dentro del nuestro, así que quedan balanceadas.

    - Si el cuerpo lanza: ROLLBACK TO + RELEASE (mejor esfuerzo) y se relanza.
    - Si el cuerpo acaba bien: RELEASE; si el RELEASE falla NO se pierde el
      resultado (se registra un aviso y se sigue).
    - Si no se puede abrir el savepoint: SavepointNoDisponible.
    Con un cursor que no es el compat (tests/fakes) se usa cursor.execute.
    """
    conn = getattr(cursor, "conn", None)
    raw = getattr(conn, "_conn", None)
    if raw is not None and hasattr(cursor, "_raw_exec"):
        run = cursor._raw_exec
        n = getattr(conn, "_ruana_sp_seq", 0) + 1
        conn._ruana_sp_seq = n
    else:
        raw = None
        run = cursor.execute
        n = id(cursor) % 100000
    nombre = f"{prefijo}_{n}"
    try:
        run(f"SAVEPOINT {nombre}")
    except Exception as exc:
        raise SavepointNoDisponible(f"SAVEPOINT {nombre}: {exc}") from exc
    try:
        yield nombre
    except BaseException:
        try:
            run(f"ROLLBACK TO SAVEPOINT {nombre}")
            run(f"RELEASE SAVEPOINT {nombre}")
        except Exception:
            logger.warning("No se pudo deshacer el savepoint %s", nombre, exc_info=True)
        raise
    else:
        try:
            estado = getattr(getattr(raw, "info", None), "transaction_status", None)
            # 2 = INTRANS (transacción viva). Si no lo está, el savepoint ya no existe.
            if estado is not None and int(estado) != 2:
                logger.warning(
                    "Savepoint %s no liberado: la transacción ya no está activa (estado=%s)",
                    nombre, estado,
                )
            else:
                run(f"RELEASE SAVEPOINT {nombre}")
        except Exception:
            logger.warning("No se pudo liberar el savepoint %s", nombre, exc_info=True)


def _sin_transaccion(raw: Any) -> bool:
    """True si la próxima sentencia abrirá una transacción nueva (estado IDLE)."""
    estado = getattr(getattr(raw, "info", None), "transaction_status", None)
    return estado is not None and int(estado) == 0


class PostgresCompatCursor:
    def __init__(self, conn: "PostgresCompatConnection"):
        self.conn = conn
        self._cursor = conn._conn.cursor()
        self.lastrowid: Optional[int] = None
        self.description = None
        self._synthetic_rows: Optional[list[tuple[Any, ...]]] = None
        self._synthetic_description = None

    def _next_savepoint_name(self) -> str:
        n = getattr(self.conn, "_ruana_sp_seq", 0) + 1
        self.conn._ruana_sp_seq = n
        return f"ruana_stmt_{n}"

    def _raw_exec(self, sql: str) -> None:
        raw = getattr(self.conn, "_conn", None)
        if raw is None:
            return
        if _sin_transaccion(raw):
            # Mismo viaje que el SAVEPOINT: los límites no añaden latencia.
            limites = sql_limites_transaccion()
            if limites:
                sql = f"{limites}; {sql}"
        raw.execute(sql)

    def _asegurar_limites(self) -> None:
        """Para las consultas que no pasan por el SAVEPOINT por sentencia."""
        raw = getattr(self.conn, "_conn", None)
        limites = sql_limites_transaccion()
        if limites and _sin_transaccion(raw):
            raw.execute(limites)

    def _begin_statement_savepoint(self) -> Optional[str]:
        """Aísla cada sentencia: en SQLite un error no aborta la transacción."""
        name = self._next_savepoint_name()
        try:
            self._raw_exec(f"SAVEPOINT {name}")
            return name
        except Exception:
            return None

    def _end_statement_savepoint(self, name: Optional[str], *, failed: bool) -> None:
        if not name:
            return
        try:
            if failed:
                self._raw_exec(f"ROLLBACK TO SAVEPOINT {name}")
            self._raw_exec(f"RELEASE SAVEPOINT {name}")
        except Exception:
            if failed:
                try:
                    self.conn.rollback()
                except Exception:
                    pass

    def execute(self, sql: str, params: Optional[Iterable[Any]] = None):
        params = tuple(params or ())
        self._synthetic_rows = None
        self._synthetic_description = None

        pragma_match = re.match(r"\s*PRAGMA\s+table_info\(([^)]+)\)", sql, flags=re.IGNORECASE)
        if pragma_match:
            table = pragma_match.group(1).strip("'\"")
            self._asegurar_limites()
            self._cursor.execute(
                """
                select ordinal_position - 1 as cid,
                       column_name as name,
                       data_type as type,
                       case when is_nullable = 'NO' then 1 else 0 end as notnull,
                       column_default as dflt_value,
                       0 as pk
                from information_schema.columns
                where table_schema = 'public' and table_name = %s
                order by ordinal_position
                """,
                (table,),
            )
            rows = self._cursor.fetchall()
            self._synthetic_rows = [
                (r["cid"], r["name"], r["type"], r["notnull"], r["dflt_value"], r["pk"])
                for r in rows
            ]
            self.description = [("cid",), ("name",), ("type",), ("notnull",), ("dflt_value",), ("pk",)]
            return self

        if self._execute_sqlite_master(sql, params):
            return self

        translated = _translate_sql(sql)
        sp = self._begin_statement_savepoint()
        try:
            self._cursor.execute(translated, params)
        except psycopg.IntegrityError as exc:
            self._end_statement_savepoint(sp, failed=True)
            raise sqlite3.IntegrityError(str(exc)) from exc
        except Exception:
            self._end_statement_savepoint(sp, failed=True)
            raise
        else:
            self._end_statement_savepoint(sp, failed=False)

        self.description = self._cursor.description
        insert_sql = translated.lstrip().upper()
        # INSERT OR IGNORE → ON CONFLICT: lastval() no aplica y puede
        # abortar la transacción si no hubo nextval en la sesión.
        if insert_sql.startswith("INSERT") and "ON CONFLICT" not in insert_sql:
            try:
                with self.conn._conn.cursor() as c:
                    c.execute("savepoint ruana_lastval_probe")
                    c.execute("select lastval()")
                    self.lastrowid = c.fetchone()["lastval"]
            except Exception:
                try:
                    with self.conn._conn.cursor() as c:
                        c.execute("rollback to savepoint ruana_lastval_probe")
                        c.execute("release savepoint ruana_lastval_probe")
                except Exception:
                    pass
                self.lastrowid = None
            else:
                try:
                    with self.conn._conn.cursor() as c:
                        c.execute("release savepoint ruana_lastval_probe")
                except Exception:
                    pass
        return self

    def _execute_sqlite_master(self, sql: str, params: tuple[Any, ...]) -> bool:
        match = _SQLITE_MASTER_RE.match(sql.strip())
        if not match:
            return False
        select_what = (match.group(1) or "name").lower()
        obj_type = (match.group(2) or "table").lower()
        literal_name = match.group(3)
        name = literal_name if literal_name else (params[0] if params else None)
        if not name:
            self._synthetic_rows = []
            self.description = [("name",)] if select_what == "name" else [("exists_flag",)]
            return True
        self._asegurar_limites()
        if obj_type == "index":
            self._cursor.execute(
                """
                select indexname as name
                from pg_indexes
                where schemaname = 'public' and indexname = %s
                limit 1
                """,
                (name,),
            )
        else:
            self._cursor.execute(
                """
                select table_name as name
                from information_schema.tables
                where table_schema = 'public' and table_name = %s
                limit 1
                """,
                (name,),
            )
        row = self._cursor.fetchone()
        found_name = None
        if row is not None:
            if isinstance(row, dict):
                found_name = row.get("name") or row.get("exists_flag")
            else:
                found_name = row[0]
        if select_what == "1":
            self._synthetic_rows = [(1,)] if found_name else []
            self.description = [("exists_flag",)]
        else:
            self._synthetic_rows = [(found_name,)] if found_name else []
            self.description = [("name",)]
        return True

    def fetchone(self):
        if self._synthetic_rows is not None:
            if not self._synthetic_rows:
                return None
            return self._synthetic_rows.pop(0)
        row = self._cursor.fetchone()
        return self._wrap(row)

    def fetchall(self):
        if self._synthetic_rows is not None:
            rows = self._synthetic_rows
            self._synthetic_rows = []
            return rows
        return [self._wrap(row) for row in self._cursor.fetchall()]

    def _wrap(self, row):
        if row is None:
            return None
        if isinstance(row, dict):
            return CompatRow(row, list(row.keys()))
        if isinstance(row, Mapping):
            try:
                data = dict(row)
                return CompatRow(data, list(data.keys()))
            except Exception:
                return row
        return row

    def close(self):
        self._cursor.close()

    @property
    def rowcount(self) -> int:
        return self._cursor.rowcount

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        self.close()


def _check_con_ttl(conn, _ttl: float = 30.0) -> None:
    """Valida la conexión como mucho una vez cada TTL.

    `ConnectionPool.check_connection` lanza una consulta en **cada** checkout del
    pool. Con la latencia de un pooler gestionado (cientos de ms por viaje) y
    10-30 checkouts por pantalla, eso se come el presupuesto entero: el panel
    del aliado pasaba de 5 a 14 s solo por las comprobaciones.

    La validación no se quita, se espacia: una conexión que acaba de responder
    no se vuelve a probar durante 30 s. Contra conexiones muertas seguimos
    protegidos por `max_idle`/`max_lifetime` y por esta comprobación periódica.
    """
    import time as _time

    ahora = _time.monotonic()
    ultimo = _CHECK_LATIDO.get(id(conn))
    if ultimo is not None and (ahora - ultimo) < _ttl:
        return
    ConnectionPool.check_connection(conn)
    _CHECK_LATIDO[id(conn)] = ahora


def get_connection_pool(
    database_url: str,
    *,
    min_size: int | None = None,
    max_size: int | None = None,
) -> ConnectionPool:
    """Obtiene (o crea) un pool compartido por URL de conexión."""
    min_size = min_size if min_size is not None else _pool_min_size()
    max_size = max_size if max_size is not None else _pool_max_size()
    with _pools_lock:
        pool = _pools.get(database_url)
        if pool is None:
            pool = ConnectionPool(
                conninfo=database_url,
                min_size=min_size,
                max_size=max_size,
                kwargs={"row_factory": dict_row, "prepare_threshold": None, **parametros_conexion()},
                timeout=pool_timeout_s(),
                open=True,
                check=_check_con_ttl,
                max_lifetime=_POOL_MAX_LIFETIME_S,
                max_idle=_POOL_MAX_IDLE_S,
            )
            pool.open(wait=True)
            _pools[database_url] = pool
        return pool


class PostgresCompatConnection:
    def __init__(
        self,
        database_url: str | None = None,
        *,
        raw_conn: Any = None,
        pool: ConnectionPool | None = None,
    ):
        self._pool = pool
        self.row_factory = None
        if raw_conn is not None:
            self._conn = raw_conn
        elif database_url is not None:
            self._conn = psycopg.connect(
                database_url,
                row_factory=dict_row,
                prepare_threshold=None,
                **parametros_conexion(),
            )
            self._pool = None
        else:
            raise ValueError("database_url o raw_conn requerido")

    def cursor(self):
        return PostgresCompatCursor(self)

    def commit(self):
        self._conn.commit()

    def rollback(self):
        self._conn.rollback()

    def close(self):
        if self._conn is None:
            return
        conn = self._conn
        self._conn = None
        if self._pool is not None:
            try:
                conn.rollback()
            except Exception:
                pass
            self._pool.putconn(conn)
        else:
            conn.close()

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        if exc_type is None:
            self.commit()
        else:
            self.rollback()
        self.close()


def connect(
    database_url: str,
    pool: ConnectionPool | None = None,
) -> PostgresCompatConnection:
    if pool is not None:
        return PostgresCompatConnection(raw_conn=pool.getconn(), pool=pool)
    return PostgresCompatConnection(database_url)
