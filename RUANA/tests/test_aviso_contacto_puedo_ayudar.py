"""«Puedo ayudar»: aviso al autor (app + correo) y recordatorio único a las 24 h."""

from datetime import date, datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from core import db_manager as db_module
from core import email_service
from core.services import (
    aviso_contacto_service,
    notificacion_service,
    solicitud_semanal_service,
)


@pytest.fixture
def sqlite_db(tmp_path, monkeypatch):
    monkeypatch.setattr(
        db_module,
        "get_settings",
        lambda: SimpleNamespace(postgres_configured=False, database_url=""),
    )
    return db_module.DBManager(str(tmp_path / "ruana_aviso_contacto.db"))


@pytest.fixture
def correos(monkeypatch):
    enviados = []
    monkeypatch.setattr(
        email_service,
        "enviar_correo_aliado",
        lambda email, asunto, cuerpo, contexto="": enviados.append(
            {"email": email, "asunto": asunto, "cuerpo": cuerpo, "contexto": contexto}
        )
        or True,
    )
    return enviados


def _crear_grupo(db, aliados, cp="28012"):
    conn = db._connect()
    cur = conn.cursor()
    cur.execute(
        "INSERT INTO grupos (nombre, codigo_postal, estado) VALUES (?, ?, ?)",
        ("Grupo aviso", cp, "activo"),
    )
    gid = cur.lastrowid
    for codigo, nombre, oficio, email, estado in aliados:
        cur.execute(
            "INSERT INTO aliados (codigo, nombre, oficio, codigo_postal, grupo_id, estado, email) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)",
            (codigo, nombre, oficio, cp, gid, estado, email),
        )
    conn.commit()
    conn.close()
    return gid


def _base(db, estado_autor="activo", estado_ayudante="activo"):
    _crear_grupo(
        db,
        [
            ("CLAUDIO", "Claudio", "Electricidad", "claudio@example.com", estado_autor),
            ("DIEGO", "Diego", "Pintura y decoración", "diego@example.com", estado_ayudante),
        ],
    )
    creada = solicitud_semanal_service.crear_solicitud_semanal(
        db, "CLAUDIO", "Pintura y decoración", "", False
    )
    assert creada["status"] == "success"
    return creada["id"]


def _avisos(db, codigo, tipo):
    return [
        n
        for n in notificacion_service.listar_notificaciones_aliado(db, codigo)
        if n.get("tipo") == tipo
    ]


def _envejecer_contacto(db, contacto_id, horas):
    ts = (datetime.now(timezone.utc) - timedelta(hours=horas)).strftime("%Y-%m-%d %H:%M:%S")
    conn = db._connect()
    conn.execute("UPDATE contactos_ruana SET creado_en = ? WHERE id = ?", (ts, contacto_id))
    conn.commit()
    conn.close()


def _exec(db, sql, params=()):
    conn = db._connect()
    conn.execute(sql, params)
    conn.commit()
    conn.close()


# ---------------------------------------------------------------- aviso al autor


def test_puedo_ayudar_avisa_al_autor_en_app_y_correo(sqlite_db, correos):
    sid = _base(sqlite_db)
    r = solicitud_semanal_service.responder_puedo_ayudar(sqlite_db, sid, "DIEGO")
    assert r["status"] == "success"
    avisos = _avisos(sqlite_db, "CLAUDIO", "solicitud_semanal_respuesta")
    assert len(avisos) == 1
    assert avisos[0]["mensaje"] == (
        "Diego, Pintura y decoración, puede ayudarte con tu solicitud. "
        "Entra y abre la negociación."
    )
    assert avisos[0]["metadata"]["contacto_id"] == r["contacto_id"]
    assert len(correos) == 1
    c = correos[0]
    assert c["email"] == "claudio@example.com"
    assert "Diego, Pintura y decoración, puede ayudarte con tu solicitud." in c["cuerpo"]
    assert f"/aliado?contacto_id={r['contacto_id']}" in c["cuerpo"]
    # Nada al que ayuda.
    assert _avisos(sqlite_db, "DIEGO", "solicitud_semanal_respuesta") == []


def test_puedo_ayudar_repetido_no_duplica(sqlite_db, correos):
    sid = _base(sqlite_db)
    for _ in range(3):
        assert solicitud_semanal_service.responder_puedo_ayudar(sqlite_db, sid, "DIEGO")["status"] == "success"
    assert len(_avisos(sqlite_db, "CLAUDIO", "solicitud_semanal_respuesta")) == 1
    assert len(correos) == 1


@pytest.mark.parametrize("estado", ["sistema", "inactivo", "expulsado", "suspendido_temporal"])
def test_autor_sin_avisos_no_recibe_nada(sqlite_db, correos, estado):
    sid = _base(sqlite_db)
    _exec(sqlite_db, "UPDATE aliados SET estado = ? WHERE codigo = 'CLAUDIO'", (estado,))
    r = solicitud_semanal_service.responder_puedo_ayudar(sqlite_db, sid, "DIEGO")
    assert r["status"] == "success"
    assert _avisos(sqlite_db, "CLAUDIO", "solicitud_semanal_respuesta") == []
    assert correos == []


def test_autor_con_baja_pendiente_solo_aviso_en_app(sqlite_db, correos):
    sid = _base(sqlite_db)
    _exec(
        sqlite_db,
        "INSERT INTO solicitudes_baja_aliado (codigo_aliado, motivo, estado) VALUES (?, ?, ?)",
        ("CLAUDIO", "me voy", "pendiente"),
    )
    solicitud_semanal_service.responder_puedo_ayudar(sqlite_db, sid, "DIEGO")
    assert len(_avisos(sqlite_db, "CLAUDIO", "solicitud_semanal_respuesta")) == 1
    assert correos == []


# ---------------------------------------------------------------- recordatorio 24 h


def _contacto_parado(db, horas=25):
    sid = _base(db)
    r = solicitud_semanal_service.responder_puedo_ayudar(db, sid, "DIEGO")
    cid = r["contacto_id"]
    _envejecer_contacto(db, cid, horas)
    return sid, cid


def test_recordatorio_24h_a_las_dos_partes_una_vez(sqlite_db, correos):
    _sid, cid = _contacto_parado(sqlite_db)
    correos.clear()
    res = aviso_contacto_service.enviar_recordatorios_contactos_parados(sqlite_db)
    assert res["status"] == "success"
    assert res["total"] == 1
    assert res["avisos_app"] == 2
    assert res["correos"] == 2
    a_autor = _avisos(sqlite_db, "CLAUDIO", "contacto_recordatorio_24h")
    a_ayuda = _avisos(sqlite_db, "DIEGO", "contacto_recordatorio_24h")
    assert len(a_autor) == 1 and len(a_ayuda) == 1
    assert a_autor[0]["metadata"]["contacto_id"] == cid
    assert "Diego se ofreció a ayudarte" in a_autor[0]["mensaje"]
    assert "Te ofreciste a ayudar a Claudio" in a_ayuda[0]["mensaje"]
    assert {c["email"] for c in correos} == {"claudio@example.com", "diego@example.com"}
    assert all(f"contacto_id={cid}" in c["cuerpo"] for c in correos)

    # Segunda (y tercera) ejecución: nada nuevo.
    for _ in range(2):
        res2 = aviso_contacto_service.enviar_recordatorios_contactos_parados(sqlite_db)
        assert res2["avisos_app"] == 0
        assert res2["correos"] == 0
    assert len(correos) == 2
    assert len(_avisos(sqlite_db, "CLAUDIO", "contacto_recordatorio_24h")) == 1


def test_sin_recordatorio_antes_de_24h(sqlite_db, correos):
    _contacto_parado(sqlite_db, horas=23)
    correos.clear()
    res = aviso_contacto_service.enviar_recordatorios_contactos_parados(sqlite_db)
    assert res["total"] == 0
    assert correos == []


def test_sin_recordatorio_si_hay_mensajes(sqlite_db, correos):
    _sid, cid = _contacto_parado(sqlite_db)
    _exec(
        sqlite_db,
        "INSERT INTO chat_mensajes (contacto_id, emisor_codigo, texto) VALUES (?, ?, ?)",
        (cid, "CLAUDIO", "Hola"),
    )
    correos.clear()
    assert aviso_contacto_service.enviar_recordatorios_contactos_parados(sqlite_db)["total"] == 0
    assert correos == []


def test_sin_recordatorio_si_hay_pasos_de_negociacion(sqlite_db, correos):
    _sid, cid = _contacto_parado(sqlite_db)
    _exec(
        sqlite_db,
        "INSERT INTO negociacion_eventos (contacto_id, tipo, campo, valor, emisor_codigo, mensaje) "
        "VALUES (?, ?, ?, ?, ?, ?)",
        (cid, "propuesta", "precio", "100", "DIEGO", "Propongo 100 €"),
    )
    correos.clear()
    assert aviso_contacto_service.enviar_recordatorios_contactos_parados(sqlite_db)["total"] == 0


def test_sin_recordatorio_si_el_contacto_avanzo(sqlite_db, correos):
    _sid, cid = _contacto_parado(sqlite_db)
    _exec(sqlite_db, "UPDATE contactos_ruana SET estado = 'en_conversacion' WHERE id = ?", (cid,))
    correos.clear()
    assert aviso_contacto_service.enviar_recordatorios_contactos_parados(sqlite_db)["total"] == 0


@pytest.mark.parametrize(
    "sql",
    [
        "UPDATE solicitudes_semanales SET estado = 'expirada' WHERE id = ?",
        "UPDATE solicitudes_semanales SET expira_at = '2000-01-01' WHERE id = ?",
    ],
)
def test_sin_recordatorio_si_la_solicitud_esta_cerrada(sqlite_db, correos, sql):
    sid, _cid = _contacto_parado(sqlite_db)
    _exec(sqlite_db, sql, (sid,))
    correos.clear()
    assert aviso_contacto_service.enviar_recordatorios_contactos_parados(sqlite_db)["total"] == 0
    assert correos == []


def test_sin_recordatorio_si_alguien_cerro_el_chat(sqlite_db, correos):
    _sid, cid = _contacto_parado(sqlite_db)
    _exec(
        sqlite_db,
        "INSERT INTO contacto_panel_oculto (contacto_id, codigo_aliado) VALUES (?, ?)",
        (cid, "DIEGO"),
    )
    correos.clear()
    assert aviso_contacto_service.enviar_recordatorios_contactos_parados(sqlite_db)["total"] == 0


def test_contactos_antiguos_no_se_recuerdan(sqlite_db, correos):
    _contacto_parado(sqlite_db, horas=24 * 8)
    correos.clear()
    assert aviso_contacto_service.enviar_recordatorios_contactos_parados(sqlite_db)["total"] == 0


def test_recordatorio_respeta_estado_y_baja(sqlite_db, correos):
    _sid, _cid = _contacto_parado(sqlite_db)
    _exec(sqlite_db, "UPDATE aliados SET estado = 'expulsado' WHERE codigo = 'DIEGO'")
    _exec(
        sqlite_db,
        "INSERT INTO solicitudes_baja_aliado (codigo_aliado, motivo, estado) VALUES (?, ?, ?)",
        ("CLAUDIO", "me voy", "pendiente"),
    )
    correos.clear()
    res = aviso_contacto_service.enviar_recordatorios_contactos_parados(sqlite_db)
    assert res["total"] == 1
    assert len(_avisos(sqlite_db, "CLAUDIO", "contacto_recordatorio_24h")) == 1  # app sí
    assert _avisos(sqlite_db, "DIEGO", "contacto_recordatorio_24h") == []
    assert correos == []  # Claudio pidió la baja; Diego está expulsado


def test_dry_run_no_envia(sqlite_db, correos):
    _sid, cid = _contacto_parado(sqlite_db)
    correos.clear()
    res = aviso_contacto_service.enviar_recordatorios_contactos_parados(sqlite_db, dry_run=True)
    assert res["dry_run"] is True
    assert res["contactos"] == [cid]
    assert correos == []
    assert _avisos(sqlite_db, "CLAUDIO", "contacto_recordatorio_24h") == []


def test_contacto_sin_solicitud_semanal_tambien_se_recuerda(sqlite_db, correos):
    from core.services import contacto_service

    _crear_grupo(
        sqlite_db,
        [
            ("ANA", "Ana", "Electricidad", "ana@example.com", "activo"),
            ("LUIS", "Luis", "Fontanería y fontanería-gas", "luis@example.com", "activo"),
        ],
    )
    c = contacto_service.crear_contacto_ruana(
        sqlite_db, "ANA", "LUIS", servicio="Fontanería", motivo_contacto="Fuga"
    )
    _envejecer_contacto(sqlite_db, c["id"], 30)
    res = aviso_contacto_service.enviar_recordatorios_contactos_parados(sqlite_db)
    assert res["total"] == 1
    assert len(correos) == 2


def test_limite_por_ejecucion(sqlite_db, correos):
    _contacto_parado(sqlite_db)
    correos.clear()
    res = aviso_contacto_service.enviar_recordatorios_contactos_parados(sqlite_db, limite=0)
    assert res["total"] == 0
    assert correos == []


# ---------------------------------------------------------------- enganche cron


def test_motor_periodico_lanza_recordatorios(monkeypatch):
    import inspect
    from web.blueprints import admin_bp

    src = inspect.getsource(admin_bp.admin_motor_evaluar_periodico)
    assert "_recordatorios_contactos_24h(db)" in src
    helper = inspect.getsource(admin_bp._recordatorios_contactos_24h)
    assert "enviar_recordatorios_contactos_parados" in helper


def test_enlace_pendiente_sobrevive_al_login():
    from pathlib import Path

    root = Path(__file__).resolve().parents[1] / "web"
    sync = (root / "static" / "js" / "aliado-sync-module.js").read_text(encoding="utf-8")
    shell = (root / "static" / "js" / "aliado-shell.js").read_text(encoding="utf-8")
    html = (root / "aliado.html").read_text(encoding="utf-8")
    assert "ruana_contacto_pendiente" in sync
    assert "ruana_contacto_pendiente" in shell
    assert "abrirContactoPendienteGuardado" in shell
    assert "aliado-sync-module.js?v=20261203b" in html
    assert "aliado-shell.js?v=20261203m" in html


def test_endpoint_cron_dry_run_por_defecto_y_envio(sqlite_db, correos, monkeypatch, client):
    from RUANA.web import app as app_module

    monkeypatch.setattr(app_module, "get_db", lambda: sqlite_db)
    monkeypatch.setattr(db_module, "get_db", lambda: sqlite_db)
    monkeypatch.setenv("RUANA_CRON_SECRET", "cron-secret-recordatorio")
    _sid, cid = _contacto_parado(sqlite_db)
    correos.clear()
    url = "/api/admin/contactos/recordatorios-24h"

    assert client.post(url, json={}).status_code in (401, 403)

    h = {"X-Ruana-Cron-Secret": "cron-secret-recordatorio"}
    r = client.post(url, json={}, headers=h)
    assert r.status_code == 200
    assert r.get_json()["dry_run"] is True
    assert r.get_json()["contactos"] == [cid]
    assert correos == []

    r = client.post(url, json={"dry_run": False}, headers=h)
    assert r.status_code == 200
    body = r.get_json()
    assert body["avisos_app"] == 2
    assert len(correos) == 2
