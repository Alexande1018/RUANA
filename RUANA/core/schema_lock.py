"""Serializa el init/migración de esquema Postgres entre instancias y workers.

Problema (29 oct 2026): varias instancias de Cloud Run (y varios workers de
gunicorn por instancia) ejecutaban a la vez ``_init_postgres_schema`` y Postgres
abortaba con deadlocks (también en ``payment_conflicts``).

Solución: antes de migrar, cada proceso abre una conexión DEDICADA (fuera del
pool) y toma un advisory lock de clave fija. Se usa el lock de TRANSACCIÓN
(``pg_try_advisory_xact_lock``) y no el de sesión porque la ``DATABASE_URL`` de
producción apunta al pooler de Supabase (puerto 6543, modo transacción): ahí un
lock de sesión puede quedarse “huérfano” en una conexión de servidor ajena. Con
la transacción abierta, pgbouncer fija la conexión de servidor, y el lock se
libera solo al hacer commit/rollback o si el proceso muere (se cae la conexión).

Si el proceso tuvo que ESPERAR y, mientras esperaba, otro proceso con la misma
versión de esquema terminó la migración, se omite (no-op idempotente). Si no
hubo espera, la migración se ejecuta como siempre (mismo comportamiento que
antes en cada arranque en frío).

Si no se puede abrir la conexión del lock o se agota la espera, se registra un
aviso y se ejecuta la migración igualmente (comportamiento anterior): nunca se
deja una instancia sin esquema por culpa del lock.

Arranque en frío (30 nov 2026): el init completo son ~317 sentencias contra el
pooler (~60 s) y Firebase Hosting corta a 60 s → 502. Ahora, antes de nada, se
lee ``ruana_schema_init_marker`` (1 consulta): si su versión coincide con
``schema_version()`` (huella automática del código de esquema) el init se omite
(``schema_init fast_path``). Solo tras un deploy que cambie el esquema se paga
una vez el init completo (``schema_init full``), que vuelve a grabar la marca.
"""
from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import time
from pathlib import Path
from typing import Any, Callable, Optional

_logger = logging.getLogger("ruana.db.schema_lock")

# Clave fija (bigint) del advisory lock de init de esquema RUANA. No cambiar:
# todas las revisiones desplegadas deben competir por la misma clave.
SCHEMA_INIT_LOCK_KEY = 7_726_002_910_290_001

MARKER_TABLE = "ruana_schema_init_marker"


def _lock_timeout_s() -> float:
    try:
        return max(0.0, float(os.environ.get("RUANA_SCHEMA_LOCK_TIMEOUT_S", "25")))
    except ValueError:
        return 25.0


def _lock_poll_s() -> float:
    try:
        return max(0.05, float(os.environ.get("RUANA_SCHEMA_LOCK_POLL_S", "0.5")))
    except ValueError:
        return 0.5


def _idle_in_tx_timeout() -> str:
    # La conexión del lock queda "idle in transaction" mientras se migra por otra
    # conexión. Tope para que un proceso colgado no retenga el lock para siempre.
    return os.environ.get("RUANA_SCHEMA_LOCK_IDLE_TX_TIMEOUT", "10min")


# Ficheros (relativos a core/) cuyo código decide el DDL/migraciones del init.
# Cualquier cambio en ellos cambia la huella → el siguiente arranque hace el
# init completo y regraba la marca. No hace falta subir ninguna constante a mano.
SCHEMA_SOURCE_FILES = (
    "services/schema_service.py",   # DDL + migraciones del init
    "repositories/schema_repo.py",  # helpers PRAGMA/execute/migraciones aplicadas
    "postgres_compat.py",           # traducción SQLite→Postgres del DDL
    "schema_lock.py",               # este fichero (formato de marca / huella)
)

# Si cambia la forma de calcular la huella, se sube esto (fuerza un init completo).
_SCHEMA_FINGERPRINT_FORMAT = "v2"


def _constantes_esquema() -> str:
    """Constantes de core.db_constants que acaban dentro del DDL."""
    try:
        from core import db_constants as c

        return repr((
            getattr(c, "ALIADO_FOTO_PERFIL_COLUMN", None),
            sorted(getattr(c, "ESTADOS_GRUPO", ()) or ()),
        ))
    except Exception as exc:  # pragma: no cover - import roto = otro problema
        return f"db_constants_error:{type(exc).__name__}"


def schema_version(paths: Optional[list[Path]] = None) -> str:
    """Huella automática del código de esquema (sha256 corto).

    Se calcula del contenido de ``SCHEMA_SOURCE_FILES`` (+ constantes del DDL).
    Si algún fichero no se puede leer, la huella es única por proceso: nunca
    coincide con la marca y se hace el init completo (lo seguro).
    """
    extra = paths is None
    if paths is None:
        base = Path(__file__).resolve().parent
        paths = [base / rel for rel in SCHEMA_SOURCE_FILES]
    h = hashlib.sha256()
    h.update(_SCHEMA_FINGERPRINT_FORMAT.encode())
    for p in paths:
        try:
            h.update(Path(p).name.encode())
            h.update(Path(p).read_bytes())
        except OSError:
            h.update(f"missing:{p}:{os.getpid()}:{time.time_ns()}".encode())
    if extra:
        h.update(_constantes_esquema().encode())
    return h.hexdigest()[:16]


# ------------------------------------------------------------ timeouts locales
_PG_DURACION_RE = re.compile(r"^\d{1,7}(ms|s|min)?$")


def _duracion_pg(env: str, default: str) -> str:
    raw = (os.environ.get(env) or "").strip()
    return raw if _PG_DURACION_RE.match(raw) else default


def schema_lock_timeout() -> str:
    return _duracion_pg("RUANA_SCHEMA_INIT_LOCK_TIMEOUT", "5s")


def schema_statement_timeout() -> str:
    return _duracion_pg("RUANA_SCHEMA_INIT_STATEMENT_TIMEOUT", "30s")


def sql_timeouts_locales() -> str:
    """``SET LOCAL`` (solo esta transacción): con el pooler en modo transacción
    un ``SET`` de sesión se quedaría pegado a una conexión de servidor ajena."""
    return (
        f"SET LOCAL lock_timeout = '{schema_lock_timeout()}'; "
        f"SET LOCAL statement_timeout = '{schema_statement_timeout()}'"
    )


def aplicar_timeouts_locales(cursor: Any) -> None:
    for stmt in sql_timeouts_locales().split("; "):
        cursor.execute(stmt)


# ------------------------------------------------------------ marca de versión
SQL_LEER_MARCA = f"SELECT version FROM {MARKER_TABLE} WHERE id = 1"
SQL_GRABAR_MARCA = (
    f"INSERT INTO {MARKER_TABLE} (id, version, completed_at) VALUES (1, %s, clock_timestamp()) "
    "ON CONFLICT (id) DO UPDATE SET version = EXCLUDED.version, completed_at = EXCLUDED.completed_at"
)
SQL_CREAR_MARCA = (
    f"CREATE TABLE IF NOT EXISTS {MARKER_TABLE} ("
    " id INTEGER PRIMARY KEY,"
    " version TEXT NOT NULL,"
    " completed_at TIMESTAMPTZ NOT NULL DEFAULT now())"
)


def leer_version_marca(cursor: Any) -> Optional[str]:
    """1 consulta. Lanza si la tabla no existe (el llamante cae al init completo)."""
    cursor.execute(SQL_LEER_MARCA)
    v = _first(cursor.fetchone())
    return str(v) if v is not None else None


def _grabar_marca_aparte(database_url: str, version: str, connect: Callable[[str], Any]) -> None:
    """Graba la marca tras una migración OK hecha sin lock (best effort)."""
    try:
        conn = connect(database_url)
    except Exception as exc:
        _log("schema_marker_write_failed", logging.WARNING, error=str(exc)[:300])
        return
    try:
        cur = conn.cursor()
        aplicar_timeouts_locales(cur)
        cur.execute(SQL_CREAR_MARCA)
        cur.execute(SQL_GRABAR_MARCA, (version,))
        conn.commit()
        _log("schema_marker_written", version=version, lock=False)
    except Exception as exc:
        _log("schema_marker_write_failed", logging.WARNING, error=str(exc)[:300])
        _safe_rollback(conn)
    finally:
        try:
            conn.close()
        except Exception:
            pass


def _resultado(res: Any, *, con_lock: bool) -> str:
    if res is True:
        return "migrated" if con_lock else "migrated_without_lock"
    if res == "partial":
        return "partial"
    return "failed"


def _log(event: str, level: int = logging.INFO, **extra: Any) -> None:
    payload = {"component": "postgres_schema_lock", "event": event, "pid": os.getpid(), **extra}
    line = json.dumps(payload, ensure_ascii=False, separators=(",", ":"), default=str)
    try:
        _logger.log(level, line)
    except Exception:
        pass
    print(f"[RUANA][DB] {line}")


def _default_connect(database_url: str):
    import psycopg

    from core.db_timeouts import parametros_conexion

    return psycopg.connect(
        database_url, autocommit=False, prepare_threshold=None, **parametros_conexion()
    )


def run_with_schema_lock(
    database_url: str,
    migrate: Callable[[], Any],
    *,
    version: Optional[str] = None,
    timeout_s: Optional[float] = None,
    poll_s: Optional[float] = None,
    connect: Optional[Callable[[str], Any]] = None,
    sleep: Callable[[float], None] = time.sleep,
    monotonic: Callable[[], float] = time.monotonic,
) -> str:
    """Ejecuta ``migrate()`` con el advisory lock de esquema.

    ``migrate`` devuelve True si la migración terminó entera (solo entonces se
    graba la marca que permite omitirla después), ``"partial"`` si terminó pero
    algún paso aislado falló (no se graba marca: se reintenta en el próximo
    arranque) o False si falló.

    Devuelve el resultado: ``"migrated"``, ``"skipped"``,
    ``"migrated_without_lock"``, ``"partial"`` o ``"failed"``.
    """
    version = version or schema_version()
    timeout_s = _lock_timeout_s() if timeout_s is None else timeout_s
    poll_s = _lock_poll_s() if poll_s is None else poll_s

    connect = connect or _default_connect
    try:
        lock_conn = connect(database_url)
    except Exception as exc:  # sin conexión de lock → comportamiento anterior
        _log("schema_lock_connect_failed", logging.WARNING, error=str(exc)[:300])
        res = _resultado(migrate(), con_lock=False)
        if res == "migrated_without_lock":
            _grabar_marca_aparte(database_url, version, connect)
        return res

    acquired = False
    migrate_called = False
    try:
        cur = lock_conn.cursor()
        try:
            cur.execute(
                "SELECT set_config('idle_in_transaction_session_timeout', %s, true)",
                (_idle_in_tx_timeout(),),
            )
        except Exception as exc:
            _log("schema_lock_set_timeout_failed", logging.WARNING, error=str(exc)[:300])
        # lock_timeout/statement_timeout SOLO de esta transacción (SET LOCAL).
        try:
            aplicar_timeouts_locales(cur)
        except Exception as exc:
            _log("schema_lock_set_timeout_failed", logging.WARNING, error=str(exc)[:300])
            _safe_rollback(lock_conn)
        cur.execute("SELECT now()")
        tx_start = _first(cur.fetchone())

        start = monotonic()
        waited = False
        while True:
            cur.execute("SELECT pg_try_advisory_xact_lock(%s)", (SCHEMA_INIT_LOCK_KEY,))
            if bool(_first(cur.fetchone())):
                acquired = True
                break
            if not waited:
                _log("schema_lock_waiting", key=SCHEMA_INIT_LOCK_KEY)
            waited = True
            if monotonic() - start >= timeout_s:
                break
            sleep(poll_s)

        waited_s = round(monotonic() - start, 3)
        if not acquired:
            _log("schema_lock_timeout", logging.WARNING, waited_s=waited_s)
            _safe_rollback(lock_conn)
            migrate_called = True
            res = _resultado(migrate(), con_lock=False)
            if res == "migrated_without_lock":
                _grabar_marca_aparte(database_url, version, connect)
            return res

        _log("schema_lock_acquired", waited=waited, waited_s=waited_s, version=version)
        cur.execute(SQL_CREAR_MARCA)

        if waited:
            cur.execute(
                f"SELECT 1 FROM {MARKER_TABLE} WHERE id = 1 AND version = %s AND completed_at >= %s",
                (version, tx_start),
            )
            if cur.fetchone() is not None:
                _log("schema_init_skipped", reason="otra_instancia_acaba_de_migrar", version=version)
                lock_conn.commit()  # libera el lock
                return "skipped"

        migrate_called = True
        res = _resultado(migrate(), con_lock=True)
        if res == "migrated":
            # Marca DESPUÉS del init completo OK, en la transacción del lock.
            cur.execute(SQL_GRABAR_MARCA, (version,))
        lock_conn.commit()  # libera el lock (xact)
        _log("schema_lock_released", ok=res == "migrated", result=res)
        return res
    except Exception as exc:
        _log("schema_lock_error", logging.WARNING, error=str(exc)[:300], acquired=acquired)
        _safe_rollback(lock_conn)
        if migrate_called:
            # migrate() ya se ejecutó (falló el marcador/commit): no repetir.
            return "failed"
        res = _resultado(migrate(), con_lock=False)
        if res == "migrated_without_lock":
            _grabar_marca_aparte(database_url, version, connect)
        return res
    finally:
        try:
            lock_conn.close()  # cerrar la conexión también libera el lock
        except Exception:
            pass


def _first(row: Any) -> Any:
    if row is None:
        return None
    if isinstance(row, dict):
        return next(iter(row.values()), None)
    return row[0]


def _safe_rollback(conn: Any) -> None:
    try:
        conn.rollback()
    except Exception:
        pass
