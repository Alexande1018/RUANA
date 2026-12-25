"""Límites de espera contra Postgres para que ninguna petición se cuelgue.

Cada worker serializa el acceso a la BD con ``DBManager._lock``: una sola
consulta que no vuelve (socket muerto hacia el pooler, fila bloqueada…) deja
esperando a todos los hilos hasta que Cloud Run corta a los 300 s.

- Cliente (libpq): conexión, keepalives TCP y ``tcp_user_timeout`` para
  detectar conexiones muertas.
- Servidor: ``SET LOCAL`` al abrir cada transacción (válido también con pooler
  en modo transacción, donde un SET de sesión no persiste).

Todo se puede ajustar por variable de entorno; en los límites de servidor,
``0`` desactiva.
"""

from __future__ import annotations

import os


def _env_int(name: str, default: int, minimo: int = 0) -> int:
    try:
        return max(minimo, int(os.environ.get(name, str(default))))
    except ValueError:
        return default


def parametros_conexion() -> dict:
    """kwargs de ``psycopg.connect`` que acotan la espera de red."""
    return {
        "connect_timeout": _env_int("RUANA_DB_CONNECT_TIMEOUT_S", 10, 2),
        "keepalives": 1,
        "keepalives_idle": 30,
        "keepalives_interval": 10,
        "keepalives_count": 3,
        "tcp_user_timeout": _env_int("RUANA_DB_TCP_USER_TIMEOUT_MS", 30000),
    }


def pool_timeout_s() -> int:
    """Espera máxima por una conexión libre del pool."""
    return _env_int("RUANA_DB_POOL_TIMEOUT_S", 10, 1)


def sql_limites_transaccion() -> str:
    """``SET LOCAL`` por transacción; cadena vacía si todo está desactivado."""
    limites = (
        ("statement_timeout", _env_int("RUANA_DB_STATEMENT_TIMEOUT_MS", 30000)),
        ("lock_timeout", _env_int("RUANA_DB_LOCK_TIMEOUT_MS", 10000)),
        # Holgado a propósito: hay flujos que llaman a Stripe con la transacción abierta.
        ("idle_in_transaction_session_timeout", _env_int("RUANA_DB_IDLE_TX_TIMEOUT_MS", 300000)),
    )
    return "; ".join(f"SET LOCAL {nombre} = {int(ms)}" for nombre, ms in limites if ms > 0)
