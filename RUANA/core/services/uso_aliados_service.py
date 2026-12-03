"""Entradas autenticadas del panel y la comunidad, sin datos de dispositivo."""
from contextlib import closing
from datetime import datetime, timedelta, timezone
import logging
from threading import Lock
from weakref import WeakSet
from zoneinfo import ZoneInfo

_log = logging.getLogger(__name__)
_ES = ZoneInfo("Europe/Madrid")
_SUPERFICIES = ("panel", "comunidad")
_ACTIVOS = ("activo", "estable", "destacado", "elite", "élite")
_LOCK = Lock()
_READY = WeakSet()
_DDL = """CREATE TABLE IF NOT EXISTS ruana_uso_diario (
    dia TEXT NOT NULL,
    aliado_codigo TEXT NOT NULL,
    superficie TEXT NOT NULL CHECK (superficie IN ('panel','comunidad')),
    ultimo_utc TEXT NOT NULL,
    PRIMARY KEY (dia, aliado_codigo, superficie)
)"""


def _asegurar(db):
    with _LOCK:
        if db in _READY:
            return
        with closing(db._connect()) as conn:
            cur = conn.cursor()
            if getattr(db, "backend", "sqlite") == "postgres":
                cur.execute("SELECT pg_advisory_xact_lock(1285701923)")
                cur.execute("SELECT to_regclass('public.ruana_uso_diario')")
                if not cur.fetchone()[0]:
                    cur.execute(_DDL)
                    cur.execute("ALTER TABLE ruana_uso_diario ENABLE ROW LEVEL SECURITY")
            else:
                cur.execute(_DDL)
            conn.commit()
        _READY.add(db)


def registrar(db, codigo, superficie, ahora=None):
    if not codigo or superficie not in _SUPERFICIES:
        return
    try:
        instante = (ahora or datetime.now(timezone.utc)).astimezone(timezone.utc)
        dia = instante.astimezone(_ES).date()
        _asegurar(db)
        with closing(db._connect()) as conn:
            cur = conn.cursor()
            cur.execute(
                """INSERT INTO ruana_uso_diario (dia, aliado_codigo, superficie, ultimo_utc)
                   VALUES (?, ?, ?, ?)
                   ON CONFLICT (dia, aliado_codigo, superficie) DO UPDATE
                   SET ultimo_utc=excluded.ultimo_utc
                   WHERE ruana_uso_diario.ultimo_utc < excluded.ultimo_utc""",
                (dia.isoformat(), codigo, superficie, instante.isoformat(timespec="seconds")),
            )
            cur.execute("DELETE FROM ruana_uso_diario WHERE dia < ?", ((dia - timedelta(days=29)).isoformat(),))
            conn.commit()
    except Exception as exc:
        # Un fallo de medición no puede impedir entrar ni leer el chat.
        _log.warning("No se pudo registrar uso de RUANA (%s)", type(exc).__name__)


def resumen(db, dias, ahora=None):
    if dias not in (1, 7, 30):
        raise ValueError("Periodo no admitido")
    hoy = (ahora or datetime.now(timezone.utc)).astimezone(_ES).date()
    desde = hoy - timedelta(days=dias - 1)
    _asegurar(db)
    with closing(db._connect()) as conn:
        cur = conn.cursor()
        cur.execute(
            """SELECT a.nombre, a.oficio, a.codigo_postal,
                      MAX(CASE WHEN u.superficie='panel' THEN u.ultimo_utc END) AS panel,
                      MAX(CASE WHEN u.superficie='comunidad' THEN u.ultimo_utc END) AS comunidad
               FROM ruana_uso_diario u JOIN aliados a ON a.codigo=u.aliado_codigo
               WHERE u.dia BETWEEN ? AND ?
                 AND LOWER(TRIM(a.estado)) IN (?, ?, ?, ?, ?)
               GROUP BY a.codigo, a.nombre, a.oficio, a.codigo_postal
               ORDER BY MAX(u.ultimo_utc) DESC, a.codigo ASC""",
            (desde.isoformat(), hoy.isoformat(), *_ACTIVOS),
        )
        filas = [{key: row[pos] for pos, key in enumerate(("nombre", "oficio", "cp", "panel", "comunidad"))}
                 for row in cur.fetchall()]
    return {
        "desde": desde.isoformat(),
        "hasta": hoy.isoformat(),
        "zona_horaria": "Europe/Madrid",
        "panel": sum(bool(fila["panel"]) for fila in filas),
        "comunidad": sum(bool(fila["comunidad"]) for fila in filas),
        "aliados": filas,
    }
