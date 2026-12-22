"""Prueba real exclusivamente contra el PostgreSQL efímero del job QA."""
import os
import threading
from pathlib import Path

import psycopg
import pytest

from core.postgres_compat import PostgresCompatConnection
from core.services import difusion_soporte_service as servicio

pytestmark = pytest.mark.skipif(
    os.environ.get("RUANA_PG_AVISO_TEST") != "1",
    reason="requiere el servicio PostgreSQL local del job aislado",
)

# URL fija del contenedor de CI, nunca DATABASE_URL ni credenciales de producción.
DSN = "postgresql://ruana_qa:ruana_qa@127.0.0.1:5432/ruana_qa"


def test_migracion_aviso_y_permisos_en_postgres():
    migration = (Path(__file__).resolve().parents[2] /
                 "supabase/migrations/20261209000100_aviso_recomendacion.sql").read_text()
    with psycopg.connect(DSN) as conn:
        with conn.cursor() as cur:
            cur.execute("""
                CREATE TABLE aliados (id BIGINT PRIMARY KEY, codigo TEXT UNIQUE,
                    grupo_id INTEGER, estado TEXT, codigo_postal TEXT);
                CREATE TABLE ruana_soporte_conversaciones (
                    id BIGSERIAL PRIMARY KEY, aliado_codigo TEXT, asunto TEXT,
                    categoria TEXT, estado TEXT, tipo TEXT, ultimo_mensaje_preview TEXT,
                    tiene_no_leido_admin INTEGER, tiene_no_leido_aliado INTEGER,
                    eliminada_por_admin INTEGER DEFAULT 0, eliminada_por_aliado INTEGER DEFAULT 0,
                    ultimo_mensaje_en TIMESTAMP, actualizado_en TIMESTAMP);
                CREATE TABLE ruana_soporte_mensajes (
                    id BIGSERIAL PRIMARY KEY, conversacion_id BIGINT,
                    emisor_tipo TEXT, emisor_codigo TEXT, mensaje TEXT,
                    leido_por_aliado INTEGER, leido_por_admin INTEGER);
                CREATE TABLE notificaciones_aliado (id BIGSERIAL PRIMARY KEY,
                    aliado_codigo TEXT, tipo TEXT, titulo TEXT, mensaje TEXT,
                    metadata TEXT, leida INTEGER);
                CREATE TABLE eventos_sistema (id BIGSERIAL PRIMARY KEY, tipo TEXT,
                    descripcion TEXT, actor_tipo TEXT, actor_codigo TEXT, metadata TEXT,
                    creado_en TIMESTAMP DEFAULT CURRENT_TIMESTAMP);
                INSERT INTO aliados VALUES
                    (101,'10001',8,'activo','03001'),
                    (102,'10002',8,'activo','03110'),
                    (103,'10003',9,'activo','46001'),
                    (104,'10004',8,'activo','03005'),
                    (105,'10005',8,'activo','45001'),
                    (106,'10006',9,'activo','03001'),
                    (107,'10007',8,'activo','03abc');
                INSERT INTO ruana_soporte_conversaciones
                    (aliado_codigo,categoria,estado,tipo)
                    VALUES ('10002','aviso','respondido','aviso');
                INSERT INTO ruana_soporte_mensajes
                    (conversacion_id,emisor_tipo,mensaje)
                    VALUES (1,'admin','Aviso anterior');
            """)
            cur.execute(migration)
            cur.execute(migration)
            cur.execute("SELECT recomendacion_ficha_id FROM ruana_soporte_mensajes WHERE id=1")
            assert cur.fetchone() == (None,)

    class DB:
        backend = "postgres"
        _lock = threading.Lock()
        def _connect(self):
            return PostgresCompatConnection(DSN)

    db = DB()

    def send(codes, preview=False, recommendation=True):
        data = dict(texto="Aviso ficticio", codigos=codes, dry_run=preview)
        if recommendation:
            data["recomendacion_codigo"] = "10001"
        return servicio.difundir(db, "test-admin", data)

    assert send(["10002"], True)["destinatarios"] == 1
    assert send(["10002", "10003"]).get("http") == 400
    assert send(["10005"]).get("http") == 400
    assert send(["10006"]).get("http") == 400
    assert send(["10007"]).get("http") == 400
    result = send(["10002", "10004"])
    assert result.get("status") == "success", result
    assert result["creadas"] == result["reutilizadas"] == 1
    assert send(["10002"]).get("http") == 429

    with db._connect() as conn:
        cur = conn.cursor()
        cur.execute("SELECT id FROM ruana_soporte_conversaciones WHERE aliado_codigo = ?", ("10004",))
        conv = cur.fetchone()[0]
        cur.execute("SELECT COUNT(*) AS n FROM ruana_soporte_mensajes")
        assert cur.fetchone()[0] == 3
        assert servicio.acciones_visibles(cur, 1, "10002") == {2: {"tipo": "contactar_aliado", "ficha_id": 101}}
        assert servicio.acciones_visibles(cur, conv, "10004") == {3: {"tipo": "contactar_aliado", "ficha_id": 101}}
        assert servicio.acciones_visibles(cur, 1, "10004") == {}
        cur.execute("UPDATE aliados SET codigo_postal = ? WHERE codigo = ?", ("03abc", "10002"))
        assert servicio.acciones_visibles(cur, 1, "10002") == {}
        cur.execute("UPDATE aliados SET codigo_postal = ? WHERE codigo = ?", ("45001", "10002"))
        assert servicio.acciones_visibles(cur, 1, "10002") == {}
        cur.execute("UPDATE aliados SET estado = ? WHERE codigo = ?", ("suspendido", "10001"))
        assert servicio.acciones_visibles(cur, conv, "10004") == {}
        # Reactivar la cuota en la base desechable para probar un aviso tradicional.
        cur.execute("DELETE FROM eventos_sistema")

    result = send(["10004"], recommendation=False)
    assert result.get("status") == "success", result
    with db._connect() as conn:
        cur = conn.cursor()
        cur.execute("SELECT recomendacion_ficha_id FROM ruana_soporte_mensajes ORDER BY id DESC LIMIT 1")
        assert cur.fetchone()[0] is None
