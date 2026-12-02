"""Pruebas de la API de «Entre aliados» (SQLite, sin producción)."""
import time

import pytest

import sys

from RUANA.web import app as app_module
from RUANA.core.services.comunidad_schema import asegurar_esquema_comunidad

CODIGO = "TESTCOM01"


def _db():
    return app_module.get_db()


def _ejecutar(sql, params=()):
    db = _db()
    with db._lock:
        conn = db._connect()
        try:
            cur = conn.cursor()
            cur.execute(sql, params)
            conn.commit()
        finally:
            conn.close()


def _habilitar(valor=1):
    _ejecutar("UPDATE ruana_community_config SET enabled=? WHERE id=1", (valor,))


@pytest.fixture
def comunidad(monkeypatch):
    db = _db()
    asegurar_esquema_comunidad(db)
    _habilitar(1)
    miembro = {
        "codigo": CODIGO,
        "nombre": "Aliado de prueba",
        "oficio": "Fontanería",
        "codigo_postal": "28001",
        "estado": "activo",
        "grupo_id": 1,
    }
    # El modulo puede estar importado como `web.*` o como `RUANA.web.*`.
    for nombre in ("web.blueprints.comunidad_bp", "RUANA.web.blueprints.comunidad_bp"):
        modulo = sys.modules.get(nombre)
        if modulo is not None:
            monkeypatch.setattr(modulo, "_member", lambda _db, _codigo, _m=miembro: _m)
    yield
    _habilitar(0)
    _ejecutar("DELETE FROM ruana_community_messages WHERE author_codigo=?", (CODIGO,))
    _ejecutar("DELETE FROM ruana_community_reactions WHERE aliado_codigo=?", (CODIGO,))
    _ejecutar("DELETE FROM ruana_community_reports WHERE reporter_codigo=?", (CODIGO,))
    _ejecutar("DELETE FROM ruana_community_filter_reviews WHERE aliado_codigo=?", (CODIGO,))
    _ejecutar("DELETE FROM ruana_community_member_settings WHERE aliado_codigo=?", (CODIGO,))


def _headers(session_headers):
    return session_headers("aliado", CODIGO)


def test_estado_requiere_sesion(client):
    res = client.get("/api/comunidad/estado")
    assert res.status_code == 401


def test_estado_deshabilitado_devuelve_404(client, session_headers, comunidad):
    _habilitar(0)
    res = client.get("/api/comunidad/estado", headers=_headers(session_headers))
    assert res.status_code == 404
    assert res.get_json()["enabled"] is False


def test_estado_habilitado_devuelve_miembro(client, session_headers, comunidad):
    res = client.get("/api/comunidad/estado", headers=_headers(session_headers))
    assert res.status_code == 200
    body = res.get_json()
    assert body["enabled"] is True
    assert body["member"]["codigo"] == CODIGO
    assert body["settings"]["notification_mode"] in {"mentions", "all", "official", "off"}


def test_publicar_y_listar_mensaje(client, session_headers, comunidad):
    headers = _headers(session_headers)
    res = client.post(
        "/api/comunidad/mensajes",
        json={"body": "Hola, soy fontanero en Vallecas. ¿Qué tal la semana?"},
        headers=headers,
    )
    assert res.status_code == 201, res.get_json()

    res = client.get("/api/comunidad/mensajes?limit=10", headers=headers)
    assert res.status_code == 200
    cuerpos = [m["body"] for m in res.get_json()["mensajes"]]
    assert "Hola, soy fontanero en Vallecas. ¿Qué tal la semana?" in cuerpos


def test_mensaje_de_negociacion_se_bloquea(client, session_headers, comunidad):
    headers = _headers(session_headers)
    res = client.post(
        "/api/comunidad/mensajes",
        json={"body": "Fuera de RUANA te lo dejo más barato, tengo un cliente"},
        headers=headers,
    )
    assert res.status_code == 409
    assert res.get_json()["status"] == "blocked"


def test_reaccion_y_borrado_propio(client, session_headers, comunidad):
    headers = _headers(session_headers)
    creado = client.post(
        "/api/comunidad/mensajes",
        json={"body": "Buenos días a todos"},
        headers=headers,
    ).get_json()
    message_id = creado["id"]

    res = client.post(
        f"/api/comunidad/mensajes/{message_id}/reacciones",
        json={"reaction": "👍"},
        headers=headers,
    )
    assert res.status_code == 200

    res = client.delete(f"/api/comunidad/mensajes/{message_id}", headers=headers)
    assert res.status_code == 200

    res = client.get("/api/comunidad/mensajes?limit=10", headers=headers)
    cuerpos = [m["body"] for m in res.get_json()["mensajes"]]
    assert "Buenos días a todos" not in cuerpos
