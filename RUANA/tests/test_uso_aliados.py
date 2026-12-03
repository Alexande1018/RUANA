from contextlib import closing
from datetime import datetime, timedelta, timezone

import pytest

from RUANA.web import app as app_module
from core.services import uso_aliados_service as uso
from web.blueprints.comunidad_bp import get_db as comunidad_db

A = "QA-USO-ALIADO-A"
B = "QA-USO-ALIADO-B"


@pytest.fixture
def datos_uso():
    db = app_module.get_db()
    uso._asegurar(db)
    comunidad_db()
    with closing(db._connect()) as conn:
        old = conn.execute("SELECT enabled FROM ruana_community_config WHERE id=1").fetchone()[0]
        conn.execute("UPDATE ruana_community_config SET enabled=1 WHERE id=1")
        conn.executemany(
            "INSERT INTO aliados(codigo,nombre,oficio,estado) VALUES (?,?,?,?)",
            [(A, "Persona QA A", "Pintura", "activo"), (B, "Persona QA B", "Obra", "activo")],
        )
        conn.commit()
    yield db
    with closing(db._connect()) as conn:
        conn.execute("UPDATE ruana_community_config SET enabled=? WHERE id=1", (old,))
        conn.execute("DELETE FROM ruana_uso_diario WHERE aliado_codigo IN (?,?)", (A,B))
        conn.execute("DELETE FROM aliados WHERE codigo IN (?,?)", (A,B))
        conn.commit()


def test_periodo_madrid_entradas_unicas_y_minimas(datos_uso):
    noche = datetime(2026, 12, 3, 23, 55, tzinfo=timezone.utc)  # 4 dic. en Madrid
    uso.registrar(datos_uso, A, "panel", noche)
    uso.registrar(datos_uso, A, "panel", noche + timedelta(minutes=2))
    uso.registrar(datos_uso, A, "comunidad", noche)
    uso.registrar(datos_uso, B, "panel", noche - timedelta(days=1))
    hoy = uso.resumen(datos_uso, 1, noche + timedelta(minutes=2))
    assert hoy["hasta"] == "2026-12-04"
    assert (hoy["panel"], hoy["comunidad"]) == (1, 1)
    assert len(hoy["aliados"]) == 1
    assert hoy["aliados"][0]["panel"] == "2026-12-03T23:57:00+00:00"
    assert set(hoy["aliados"][0]) == {"nombre", "oficio", "cp", "panel", "comunidad"}
    semana = uso.resumen(datos_uso, 7, noche)
    assert (semana["panel"], semana["comunidad"]) == (2, 1)


def test_api_solo_admin_y_aperturas_autenticadas(client, session_headers, datos_uso):
    endpoint = "/api/admin/uso-aliados?dias=1"
    socio = session_headers("aliado", A)
    admin = session_headers("admin", "QA-USO-ADMIN")
    assert client.get(endpoint).status_code == 401
    assert client.get(endpoint, headers=socio).status_code == 401
    assert client.get("/api/admin/uso-aliados?dias=999", headers=admin).status_code == 400
    assert client.get("/api/aliado/datos", headers=socio).status_code == 200
    assert client.get(endpoint, headers=admin).get_json()["panel"] == 0
    entrada = {**socio, "X-Ruana-Apertura-Panel": "1"}
    assert client.get("/api/aliado/datos?codigo=" + B, headers=entrada).status_code == 200
    assert client.get("/api/aliado/datos", headers=entrada).status_code == 200
    assert client.get("/api/comunidad/estado", headers=socio).status_code == 200
    r = client.get(endpoint, headers=admin)
    assert r.headers["Cache-Control"] == "private, no-store"
    j = r.get_json()
    assert (j["panel"], j["comunidad"]) == (1, 1)
    assert [a["nombre"] for a in j["aliados"]] == ["Persona QA A"]


def test_comunidad_cerrada_no_cuenta(client, session_headers, datos_uso):
    with closing(datos_uso._connect()) as conn:
        conn.execute("UPDATE ruana_community_config SET enabled=0 WHERE id=1")
        conn.commit()
    assert client.get("/api/comunidad/estado", headers=session_headers("aliado", A)).status_code == 404
    assert uso.resumen(datos_uso, 1)["comunidad"] == 0
