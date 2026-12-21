from types import SimpleNamespace

import pytest

from core import db_manager as db_module


@pytest.fixture
def sqlite_db(tmp_path, monkeypatch):
    monkeypatch.setattr(
        db_module,
        "get_settings",
        lambda: SimpleNamespace(postgres_configured=False, database_url=""),
    )
    return db_module.DBManager(str(tmp_path / "ruana.db"))


def _crear_grupo_con_aliados(db):
    conn = db._connect()
    cursor = conn.cursor()
    cursor.execute(
        "INSERT INTO grupos (nombre, codigo_postal, estado) VALUES (?, ?, ?)",
        ("Grupo QA Solicitudes", "03014", "activo"),
    )
    grupo_id = cursor.lastrowid
    cursor.execute(
        "INSERT INTO aliados (codigo, nombre, oficio, codigo_postal, grupo_id, estado) VALUES (?, ?, ?, ?, ?, ?)",
        ("QA001", "Aliado que solicita", "Electricidad", "03014", grupo_id, "activo"),
    )
    cursor.execute(
        "INSERT INTO aliados (codigo, nombre, oficio, codigo_postal, grupo_id, estado) VALUES (?, ?, ?, ?, ?, ?)",
        ("QA002", "Aliado que atiende", "Fontaneria", "03014", grupo_id, "activo"),
    )
    conn.commit()
    conn.close()
    return grupo_id


def _get_solicitudes(client, headers):
    response = client.get("/api/solicitudes", headers=headers)
    assert response.status_code == 200
    return response.get_json()


def test_qa_solicitudes_crear_entrantes_propias_e_historial(
    client, sqlite_db, monkeypatch, session_headers
):
    from RUANA.web import app as app_module

    _crear_grupo_con_aliados(sqlite_db)
    monkeypatch.setattr(app_module, "get_db", lambda: sqlite_db)
    headers_a = session_headers("aliado", "QA001")
    headers_b = session_headers("aliado", "QA002")

    create_response = client.post(
        "/api/solicitudes",
        json={
            "oficio": "Carpinteria",
            "descripcion": "Necesito a alguien para reparar una puerta de cocina",
        },
        headers=headers_a,
    )

    assert create_response.status_code == 200
    solicitud_id = create_response.get_json()["id"]

    vista_a = _get_solicitudes(client, headers_a)
    assert vista_a["entrantes"] == []
    assert [s["id"] for s in vista_a["propias"]] == [solicitud_id]
    assert vista_a["propias"][0]["estado"] == "pendiente"
    assert "carpinter" in vista_a["propias"][0]["oficio"].lower()
    assert vista_a["historial"] == []

    vista_b = _get_solicitudes(client, headers_b)
    assert [s["id"] for s in vista_b["entrantes"]] == [solicitud_id]
    assert vista_b["entrantes"][0]["solicitante_codigo"] == "QA001"
    assert vista_b["propias"] == []
    assert vista_b["historial"] == []

    atender_response = client.post(
        f"/api/solicitudes/{solicitud_id}/atender",
        headers=headers_b,
    )
    assert atender_response.status_code == 200

    vista_a_atendida = _get_solicitudes(client, headers_a)
    assert vista_a_atendida["entrantes"] == []
    assert vista_a_atendida["propias"][0]["estado"] == "atendida"
    assert vista_a_atendida["propias"][0]["atendido_por_codigo"] == "QA002"
    assert vista_a_atendida["historial"][0]["estado"] == "atendida"
    assert vista_a_atendida["historial"][0]["atendido_por_nombre"] == "Aliado que atiende"

    vista_b_atendida = _get_solicitudes(client, headers_b)
    assert vista_b_atendida["entrantes"] == []
    assert vista_b_atendida["historial"][0]["estado"] == "atendida"
    assert vista_b_atendida["historial"][0]["atendido_por_codigo"] == "QA002"


def test_json_safe_row_serializa_fechas_para_el_panel():
    from datetime import date, datetime

    from core.services.solicitud_service import _json_safe_row

    row = _json_safe_row(
        {
            "id": 7,
            "estado": "pendiente",
            "created_at": datetime(2026, 8, 20, 9, 30, 0),
            "atendido_at": date(2026, 8, 19),
        }
    )
    assert row["id"] == 7
    assert row["created_at"] == "2026-08-20T09:30:00"
    assert row["atendido_at"] == "2026-08-19"
    assert row["estado"] == "pendiente"


def _alta_vista_solicitudes(cursor, codigo, cp, provincia, grupo_id=None):
    if grupo_id is None:
        cursor.execute(
            "INSERT INTO grupos (nombre, codigo_postal, provincia, estado, tipo) "
            "VALUES (?, ?, ?, 'activo', 'territorial')",
            (f"Grupo {cp}", cp, provincia),
        )
        grupo_id = cursor.lastrowid
    cursor.execute(
        "INSERT INTO aliados (codigo, nombre, oficio, codigo_postal, grupo_id, estado) "
        "VALUES (?, ?, ?, ?, ?, 'activo')",
        (codigo, f"Profesional {codigo}", "Electricidad", cp, grupo_id),
    )
    return grupo_id


@pytest.mark.parametrize("estado", ["atendida", "candidato_pendiente", "contestada"])
def test_historial_api_respeta_audiencia_provincial(
    client, sqlite_db, monkeypatch, session_headers, estado
):
    from RUANA.web import app as app_module

    monkeypatch.setattr(app_module, "get_db", lambda: sqlite_db)
    conn = sqlite_db._connect()
    cur = conn.cursor()
    grupo = _alta_vista_solicitudes(cur, "PRIV01", "03014", "Alicante")
    _alta_vista_solicitudes(cur, "PRIV02", "03110", " Alicante ")
    _alta_vista_solicitudes(cur, "PRIV03", "46003", "Valencia")
    _alta_vista_solicitudes(cur, "PRIV04", "46007", "Valencia")
    _alta_vista_solicitudes(cur, "PRIV05", "03014", "Alicante", grupo)
    casos = [
        ("directa", "profesional_grupo", "PRIV03"),
        ("abierta", "buscando_ayuda", None),
        ("legado", None, None),
        ("abierta asignada", "buscando_ayuda", "PRIV03"),
    ]
    ids = {}
    for etiqueta, destino, asignada in casos:
        cur.execute(
            "INSERT INTO solicitudes "
            "(grupo_id, solicitante_codigo, solicitante_nombre, oficio, descripcion, "
            "estado, destino, asignada_a_codigo) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (grupo, "PRIV01", "Solicitante de prueba", "Pintura", etiqueta, estado,
             destino, asignada),
        )
        ids[etiqueta] = cur.lastrowid
    cur.execute(
        "INSERT INTO solicitudes (grupo_id, solicitante_codigo, solicitante_nombre, "
        "oficio, descripcion, estado, destino, asignada_a_codigo) "
        "VALUES (?, ?, ?, ?, ?, 'pendiente', 'proximidad', ?)",
        (grupo, "PRIV01", "Solicitante de prueba", "Pintura", "activa directa", "PRIV03"),
    )
    pendiente = cur.lastrowid
    conn.commit()
    conn.close()

    vistas = {
        codigo: _get_solicitudes(client, session_headers("aliado", codigo))
        for codigo in ("PRIV01", "PRIV02", "PRIV03", "PRIV04", "PRIV05")
    }
    historiales = {
        codigo: {s["id"] for s in vista["historial"]}
        for codigo, vista in vistas.items()
    }
    assert historiales["PRIV01"] == set(ids.values())
    assert historiales["PRIV02"] == {ids["abierta"]}
    assert historiales["PRIV03"] == {ids["directa"], ids["abierta asignada"]}
    assert historiales["PRIV04"] == set()
    assert historiales["PRIV05"] == {ids["abierta"]}
    assert {s["id"] for s in vistas["PRIV03"]["entrantes"]} == {pendiente}
    assert vistas["PRIV02"]["entrantes"] == []
    for codigo, esperados in (
        ("PRIV01", {pendiente}), ("PRIV03", {pendiente}), ("PRIV05", set())
    ):
        perfil = client.get(
            f"/api/aliados/obtener-por-codigo/{codigo}",
            headers=session_headers("aliado", codigo),
        )
        assert perfil.status_code == 200
        assert {s["id"] for s in perfil.get_json()["solicitudes"]} == esperados


def test_historial_api_sin_provincia_no_abre_solicitudes_privadas(
    client, sqlite_db, monkeypatch, session_headers
):
    from RUANA.web import app as app_module

    monkeypatch.setattr(app_module, "get_db", lambda: sqlite_db)
    conn = sqlite_db._connect()
    cur = conn.cursor()
    grupo = _alta_vista_solicitudes(cur, "LG001", "03014", "")
    _alta_vista_solicitudes(cur, "LG002", "03014", "", grupo)
    _alta_vista_solicitudes(cur, "LG003", "03014", "", grupo)
    cur.execute(
        "INSERT INTO solicitudes (grupo_id, solicitante_codigo, solicitante_nombre, "
        "oficio, descripcion, estado, destino, asignada_a_codigo) "
        "VALUES (?, ?, ?, ?, ?, 'atendida', 'profesional_grupo', ?)",
        (grupo, "LG001", "Solicitante de prueba", "Pintura", "Prueba", "LG002"),
    )
    privada = cur.lastrowid
    conn.commit()
    conn.close()
    assert _get_solicitudes(client, session_headers("aliado", "LG003"))["historial"] == []
    participante = _get_solicitudes(client, session_headers("aliado", "LG002"))
    assert [s["id"] for s in participante["historial"]] == [privada]


@pytest.mark.parametrize("destino", ["profesional_grupo", "buscando_ayuda"])
def test_solicitud_asignada_no_admite_acciones_de_terceros(sqlite_db, destino):
    from core.services import solicitud_service
    conn = sqlite_db._connect()
    cur = conn.cursor()
    grupo = _alta_vista_solicitudes(cur, "PRIA", "03014", "Alicante")
    _alta_vista_solicitudes(cur, "PRIB", "03110", "Alicante")
    _alta_vista_solicitudes(cur, "PRIC", "03014", "Alicante", grupo)
    cur.execute(
        "INSERT INTO solicitudes (grupo_id, solicitante_codigo, solicitante_nombre, oficio, descripcion, "
        "estado, destino, asignada_a_codigo) VALUES (?, ?, ?, ?, ?, 'pendiente', ?, ?)",
        (grupo, "PRIA", "Solicitante", "Pintura", "Privada", destino, "PRIB"),
    )
    sid = cur.lastrowid
    conn.commit()
    conn.close()
    assert solicitud_service.atender_solicitud_por_id(sqlite_db, sid, "PRIC")["status"] == "error"
    assert solicitud_service.marcar_solicitud_candidato_pendiente(sqlite_db, sid, "PRIC")["status"] == "error"
    assert solicitud_service.atender_solicitud_por_id(sqlite_db, sid, "PRIB")["status"] == "success"
