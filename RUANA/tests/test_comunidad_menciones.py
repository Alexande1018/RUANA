"""Entre aliados: menciones @, aviso al mencionado y bienvenida automática al alta."""

import re
import shutil
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from core import db_manager as db_module
from core import email_service
from core.services import aliado_service, comunidad_schema, notificacion_service
from core.services import comunidad_menciones_service as svc

WEB = Path(__file__).resolve().parents[1] / "web"


# --------------------------------------------------------------------------
# Fixtures
# --------------------------------------------------------------------------


@pytest.fixture
def sqlite_db(tmp_path, monkeypatch):
    monkeypatch.setattr(
        db_module,
        "get_settings",
        lambda: SimpleNamespace(postgres_configured=False, database_url=""),
    )
    db = db_module.DBManager(str(tmp_path / "ruana_menciones.db"))
    monkeypatch.setattr(comunidad_schema, "_READY", False)
    comunidad_schema.asegurar_esquema_comunidad(db)
    _sql(db, "UPDATE ruana_community_config SET enabled = 1 WHERE id = 1")
    return db


@pytest.fixture
def correos(monkeypatch):
    enviados = []

    def fake(email, asunto, cuerpo, contexto=""):
        enviados.append({"email": email, "asunto": asunto, "cuerpo": cuerpo, "contexto": contexto})
        return True

    monkeypatch.setattr(email_service, "enviar_correo_aliado", fake)
    mod = sys.modules.get("RUANA.core.email_service")
    if mod is not None:
        monkeypatch.setattr(mod, "enviar_correo_aliado", fake)
    return enviados


def _sql(db, sql, params=(), fetch=False):
    conn = db._connect()
    try:
        cur = conn.cursor()
        cur.execute(sql, params)
        rows = cur.fetchall() if fetch else None
        conn.commit()
        return rows
    finally:
        conn.close()


def _aliado(db, codigo, nombre, oficio="Electricidad", cp="28001", estado="activo", email=None):
    _sql(
        db,
        "INSERT INTO aliados (codigo, nombre, oficio, codigo_postal, estado, email) VALUES (?, ?, ?, ?, ?, ?)",
        (codigo, nombre, oficio, cp, estado, email if email is not None else f"{codigo}@example.com"),
    )


def _base(db):
    _aliado(db, "81366", "Alexander Acero", "Clases de informática", "28001")
    _aliado(db, "69898", "SAMUEL MARTOS", "Electricista", "28937")
    _aliado(db, "58848", "Caro Prueba", "Pintura", "28002")
    _aliado(db, "18001", "Brai Prueba", "Fontanería", "28003")


def _mensaje(db, autor, texto):
    conn = db._connect()
    try:
        cur = conn.cursor()
        cur.execute(
            "INSERT INTO ruana_community_messages (room_key, author_codigo, body) VALUES ('general', ?, ?)",
            (autor, texto),
        )
        mid = cur.lastrowid
        conn.commit()
        return mid
    finally:
        conn.close()


def _avisos(db, codigo):
    return [n for n in notificacion_service.listar_notificaciones_aliado(db, codigo) if n.get("tipo") == svc.TIPO_MENCION]


# --------------------------------------------------------------------------
# Resolución de @menciones
# --------------------------------------------------------------------------

ACTIVOS = [
    {"codigo": "11111", "nombre": "Caro Pérez", "oficio": "", "codigo_postal": ""},
    {"codigo": "22222", "nombre": "Brai Gómez", "oficio": "", "codigo_postal": ""},
    {"codigo": "33333", "nombre": "José Luis Martín", "oficio": "", "codigo_postal": ""},
    {"codigo": "44444", "nombre": "JOSÉ GARCÍA", "oficio": "", "codigo_postal": ""},
]


def test_resuelve_nombre_sin_mayusculas_ni_tildes():
    assert svc.resolver_token("caro", ACTIVOS)["codigo"] == "11111"
    assert svc.resolver_token("CARO", ACTIVOS)["codigo"] == "11111"
    assert svc.resolver_token("Brái", ACTIVOS)["codigo"] == "22222"


def test_colision_de_nombre_no_resuelve_pero_apellido_y_codigo_si():
    assert svc.resolver_token("Jose", ACTIVOS) is None
    assert svc.resolver_token("José", ACTIVOS) is None
    assert svc.resolver_token("JoseLuis", ACTIVOS)["codigo"] == "33333"
    assert svc.resolver_token("JoséGarcía", ACTIVOS)["codigo"] == "44444"
    assert svc.resolver_token("44444", ACTIVOS)["codigo"] == "44444"
    assert svc.resolver_token("99999", ACTIVOS) is None
    assert svc.resolver_token("Nadie", ACTIVOS) is None


def test_token_sugerido_es_el_mas_corto_sin_ambiguedad():
    assert svc.token_para(ACTIVOS[0], ACTIVOS) == "Caro"
    assert svc.token_para(ACTIVOS[2], ACTIVOS) == "JoséLuis"
    assert svc.token_para(ACTIVOS[3], ACTIVOS) == "JoséGarcía"
    dobles = ACTIVOS + [{"codigo": "55555", "nombre": "Caro Pérez", "oficio": "", "codigo_postal": ""}]
    assert svc.token_para(ACTIVOS[0], dobles) == "11111"


def test_extrae_menciones_e_ignora_correos_y_html():
    texto = "Hola @Caro y @brai, escribid a caro@example.com <b>@<script>alert(1)</script>"
    menciones = svc.resolver_menciones(texto, ACTIVOS)
    assert [m["codigo"] for m in menciones] == ["11111", "22222"]
    for tok in svc.extraer_tokens(texto):
        assert re.fullmatch(r"\w+", tok), tok


# --------------------------------------------------------------------------
# Aviso al mencionado
# --------------------------------------------------------------------------


def test_mencion_crea_aviso_y_correo_con_enlace(sqlite_db, correos):
    _base(sqlite_db)
    mid = _mensaje(sqlite_db, "81366", "Buenas @Samuel, ¿qué tal por Móstoles?")
    svc.procesar_menciones(sqlite_db, mid, "81366", "Buenas @Samuel, ¿qué tal por Móstoles?")
    avisos = _avisos(sqlite_db, "69898")
    assert len(avisos) == 1
    assert avisos[0]["metadata"]["message_id"] == mid
    assert avisos[0]["titulo"] == "Alexander te ha nombrado en Entre aliados"
    assert len(correos) == 1
    assert correos[0]["asunto"] == "Alexander te ha nombrado en el chat de RUANA"
    assert f"/aliado.html#comunidad?m={mid}" in correos[0]["cuerpo"]
    for palabra in ("gratis", "primeros", "arrancamos", "no cobra"):
        assert palabra not in correos[0]["cuerpo"].lower()
    filas = _sql(sqlite_db, "SELECT aliado_codigo, token FROM ruana_community_mentions WHERE message_id = ?", (mid,), fetch=True)
    assert [(r[0], r[1]) for r in filas] == [("69898", "Samuel")]


def test_tope_de_un_correo_cada_24h_pero_el_aviso_sale_siempre(sqlite_db, correos):
    _base(sqlite_db)
    for i in range(3):
        mid = _mensaje(sqlite_db, "81366", f"@Samuel mensaje {i}")
        svc.procesar_menciones(sqlite_db, mid, "81366", f"@Samuel mensaje {i}")
    assert len(_avisos(sqlite_db, "69898")) == 3
    assert len(correos) == 1
    _sql(
        sqlite_db,
        "UPDATE ruana_community_member_settings SET last_mention_email_at = datetime('now', '-25 hours') WHERE aliado_codigo = '69898'",
    )
    mid = _mensaje(sqlite_db, "81366", "@Samuel otra vez")
    svc.procesar_menciones(sqlite_db, mid, "81366", "@Samuel otra vez")
    assert len(correos) == 2


def test_editar_no_duplica_avisos(sqlite_db, correos):
    _base(sqlite_db)
    mid = _mensaje(sqlite_db, "81366", "@Samuel hola")
    svc.procesar_menciones(sqlite_db, mid, "81366", "@Samuel hola")
    svc.procesar_menciones(sqlite_db, mid, "81366", "@Samuel hola, editado")
    assert len(_avisos(sqlite_db, "69898")) == 1


def test_no_se_avisa_a_uno_mismo(sqlite_db, correos):
    _base(sqlite_db)
    mid = _mensaje(sqlite_db, "81366", "Soy @Alexander")
    svc.procesar_menciones(sqlite_db, mid, "81366", "Soy @Alexander")
    assert _avisos(sqlite_db, "81366") == []
    assert correos == []


@pytest.mark.parametrize("modo", ["off", "official"])
def test_preferencia_sin_avisos_de_mencion(sqlite_db, correos, modo):
    _base(sqlite_db)
    _sql(sqlite_db, "INSERT INTO ruana_community_member_settings (aliado_codigo, notification_mode) VALUES ('69898', ?)", (modo,))
    mid = _mensaje(sqlite_db, "81366", "@Samuel")
    svc.procesar_menciones(sqlite_db, mid, "81366", "@Samuel")
    assert _avisos(sqlite_db, "69898") == []
    assert correos == []


def test_cuentas_inactivas_no_se_resuelven_y_sin_email_no_hay_correo(sqlite_db, correos):
    _base(sqlite_db)
    _aliado(sqlite_db, "70001", "Lola Suspendida", estado="suspendido_temporal")
    _aliado(sqlite_db, "70002", "Nico Sinmail", email="")
    mid = _mensaje(sqlite_db, "81366", "@Lola y @Nico")
    svc.procesar_menciones(sqlite_db, mid, "81366", "@Lola y @Nico")
    assert _avisos(sqlite_db, "70001") == []
    assert len(_avisos(sqlite_db, "70002")) == 1
    assert correos == []


def test_marcar_mencion_vista(sqlite_db, correos):
    _base(sqlite_db)
    mid = _mensaje(sqlite_db, "81366", "@Samuel")
    svc.procesar_menciones(sqlite_db, mid, "81366", "@Samuel")
    assert svc.marcar_mencion_vista(sqlite_db, "69898", mid) == 1
    assert int(_avisos(sqlite_db, "69898")[0]["leida"]) == 1


# --------------------------------------------------------------------------
# Bienvenida automática
# --------------------------------------------------------------------------


def _mensajes_general(db):
    return _sql(
        db,
        "SELECT id, author_codigo, author_type, body, classification, classifier_reason, pinned FROM ruana_community_messages ORDER BY id",
        fetch=True,
    )


def test_bienvenida_una_sola_vez_firmada_por_81366_con_mencion(sqlite_db, correos):
    _base(sqlite_db)
    res = svc.dar_bienvenida(sqlite_db, "69898")
    assert res["status"] == "publicada"
    filas = _mensajes_general(sqlite_db)
    assert len(filas) == 1
    _, autor, tipo, cuerpo, nivel, motivo, fijado = filas[0]
    assert (autor, tipo, nivel, motivo, fijado) == ("81366", "aliado", 0, "bienvenida_alta", 0)
    assert "@Samuel" in cuerpo and "SAMUEL" not in cuerpo
    assert "Alexander" in cuerpo
    assert len(_avisos(sqlite_db, "69898")) == 1
    assert len(correos) == 1
    # Segunda vez (otra activación, reintento...): nada.
    assert svc.dar_bienvenida(sqlite_db, "69898")["status"] == "omitida"
    assert len(_mensajes_general(sqlite_db)) == 1
    assert len(_avisos(sqlite_db, "69898")) == 1


def test_bienvenida_sin_backfill_solo_en_la_activacion(sqlite_db, correos):
    _base(sqlite_db)
    # Aliados ya activos antes del despliegue: el esquema y las peticiones normales no saludan.
    comunidad_schema._READY = False
    comunidad_schema.asegurar_esquema_comunidad(sqlite_db)
    assert _mensajes_general(sqlite_db) == []
    # Un alta pendiente que se activa después sí recibe su bienvenida.
    _aliado(sqlite_db, "70010", "Marta Ruiz", "Pintura", "28937", estado="pendiente_validacion")
    res = aliado_service.activar_aliado_pendiente(sqlite_db, "70010")
    assert res["status"] == "success", res
    filas = _mensajes_general(sqlite_db)
    assert len(filas) == 1 and "@Marta" in filas[0][3]
    bienvenidas = _sql(sqlite_db, "SELECT aliado_codigo FROM ruana_community_welcomes", fetch=True)
    assert [r[0] for r in bienvenidas] == ["70010"]


@pytest.mark.parametrize("codigo", ["18001", "58848", "81366"])
def test_bienvenida_excluye_cuentas_de_prueba_y_autora(sqlite_db, correos, codigo):
    _base(sqlite_db)
    assert svc.dar_bienvenida(sqlite_db, codigo)["status"] == "omitida"
    assert _mensajes_general(sqlite_db) == []


def test_bienvenida_sin_autora_no_rompe_la_activacion(sqlite_db, correos, caplog):
    _aliado(sqlite_db, "70011", "Pepe López", estado="pendiente_validacion")
    res = aliado_service.activar_aliado_pendiente(sqlite_db, "70011")
    assert res["status"] == "success"
    assert _mensajes_general(sqlite_db) == []
    assert "autora" in caplog.text or "81366" in caplog.text


def test_bienvenida_apagada_por_config(sqlite_db, correos):
    _base(sqlite_db)
    _sql(sqlite_db, "UPDATE ruana_community_config SET welcome_enabled = 0 WHERE id = 1")
    assert svc.dar_bienvenida(sqlite_db, "69898")["motivo"] == "apagada"
    assert _mensajes_general(sqlite_db) == []


def test_bienvenidas_seguidas_no_repiten_plantilla(sqlite_db, correos):
    _base(sqlite_db)
    plantillas = []
    for i in range(6):
        codigo = f"7100{i}"
        _aliado(sqlite_db, codigo, f"Nuevo{i} Apellido", "Pintura y decoración", "28937")
        plantillas.append(svc.dar_bienvenida(sqlite_db, codigo)["plantilla"])
    assert all(a != b for a, b in zip(plantillas, plantillas[1:]))


def test_plantillas_tono_y_datos():
    for clave in svc.PLANTILLAS_BIENVENIDA:
        texto = svc.componer_bienvenida(clave, "Samuel", "Alexander", "Electricista", "Móstoles")
        assert texto.count("@Samuel") == 1
        bajo = texto.lower()
        for prohibida in ("gratis", "primeros", "arrancamos", "no cobra", "curro"):
            assert prohibida not in bajo
        assert "?" in texto
        # Oficio en minúsculas salvo a principio de frase.
        assert re.search(r"(?<![.?] )Electricista", texto) is None
        sin_zona = svc.componer_bienvenida(clave, "Samuel", "Alexander", "", "")
        assert "{" not in sin_zona and "  " not in sin_zona


def test_zona_es_la_poblacion_del_cp():
    assert svc.zona_de_cp("28937") == "Móstoles"
    assert svc.zona_de_cp("00000") == ""


# --------------------------------------------------------------------------
# XSS (front): el cuerpo se escapa antes de resaltar las menciones
# --------------------------------------------------------------------------


def test_front_escapa_antes_de_resaltar():
    js = (WEB / "static" / "js" / "entre-aliados.js").read_text(encoding="utf-8")
    assert "var html = esc(m.body);" in js
    assert "TOKEN_OK.test(tok)" in js
    assert "esc(m.body).replace(/\\n/g, '<br>')" not in js


@pytest.mark.skipif(shutil.which("node") is None, reason="node no disponible")
def test_front_resaltado_no_inyecta_html():
    js = (WEB / "static" / "js" / "entre-aliados.js").read_text(encoding="utf-8")
    inicio = js.index("    function esc(v)")
    fin = js.index("    function showNotice(")
    funciones = js[inicio:fin]
    script = (
        "var state={member:{codigo:'1'}}; var TOKEN_OK=/^[\\p{L}\\p{N}]{1,40}$/u;\n" + funciones +
        "\nvar out=cuerpoHtml({body:'<img src=x onerror=alert(1)> hola @Caro y @<b>x</b>', mentions:[{token:'Caro',codigo:'1'},{token:'<b>',codigo:'2'}]});"
        "\nprocess.stdout.write(out);"
    )
    out = subprocess.run(["node", "-e", script], capture_output=True, text=True, timeout=20)
    assert out.returncode == 0, out.stderr
    html = out.stdout
    assert "<img" not in html and "<b>" not in html
    assert "&lt;img src=x onerror=alert(1)&gt;" in html
    assert '<span class="ea-mention is-me">@Caro</span>' in html


# --------------------------------------------------------------------------
# API: publicar con mención, listar resaltado, enlace ?around marca leída
# --------------------------------------------------------------------------

API_CODIGOS = ("97001", "97002", "97003")


@pytest.fixture
def api_comunidad(correos):
    from RUANA.web import app as app_module
    from RUANA.core.services.comunidad_schema import asegurar_esquema_comunidad as asegurar

    db = app_module.get_db()
    asegurar(db)
    comunidad_schema.asegurar_esquema_comunidad(db)
    _sql(db, "UPDATE ruana_community_config SET enabled = 1 WHERE id = 1")
    for codigo, nombre in zip(API_CODIGOS, ("Zoraida Autora", "Zacarías Mencionado", "Zacarías Otro")):
        _sql(db, "DELETE FROM aliados WHERE codigo = ?", (codigo,))
        _aliado(db, codigo, nombre, "Carpintería", "28937")
    yield db
    _sql(db, "UPDATE ruana_community_config SET enabled = 0 WHERE id = 1")
    for codigo in API_CODIGOS:
        _sql(db, "DELETE FROM aliados WHERE codigo = ?", (codigo,))
        _sql(db, "DELETE FROM notificaciones_aliado WHERE aliado_codigo = ?", (codigo,))
        _sql(db, "DELETE FROM ruana_community_mentions WHERE aliado_codigo = ?", (codigo,))
        _sql(db, "DELETE FROM ruana_community_member_settings WHERE aliado_codigo = ?", (codigo,))
        _sql(db, "DELETE FROM ruana_community_messages WHERE author_codigo = ?", (codigo,))


def test_api_mencion_resaltada_y_enlace_marca_leida(client, session_headers, api_comunidad, correos):
    db = api_comunidad
    autora = session_headers("aliado", "97001")
    # «Zacarías» es ambiguo (dos aliados): solo avisa la mención con apellido.
    res = client.post(
        "/api/comunidad/mensajes",
        json={"body": "Hola @Zacarías y @ZacaríasMencionado <script>x</script>"},
        headers=autora,
    )
    assert res.status_code == 201, res.get_json()
    mid = res.get_json()["id"]
    avisos = _avisos(db, "97002")
    assert len(avisos) == 1 and avisos[0]["metadata"]["message_id"] == mid
    assert _avisos(db, "97003") == []
    assert [c["email"] for c in correos] == ["97002@example.com"]

    lista = client.get("/api/comunidad/mensajes?limit=10", headers=autora).get_json()["mensajes"]
    msg = next(m for m in lista if m["id"] == mid)
    assert msg["mentions"] == [{"codigo": "97002", "token": "ZacaríasMencionado"}]
    assert "<script>x</script>" in msg["body"]  # se guarda tal cual; el front lo escapa

    mencionado = session_headers("aliado", "97002")
    res = client.get(f"/api/comunidad/mensajes?around={mid}&limit=45", headers=mencionado)
    assert res.status_code == 200
    assert any(m["id"] == mid for m in res.get_json()["mensajes"])
    assert int(_avisos(db, "97002")[0]["leida"]) == 1


def test_api_autocompletado_devuelve_token_resoluble(client, session_headers, api_comunidad):
    res = client.get("/api/comunidad/miembros?q=zaca", headers=session_headers("aliado", "97001"))
    assert res.status_code == 200
    miembros = res.get_json()["miembros"]
    tokens = {m["token"] for m in miembros}
    assert tokens == {"ZacaríasMencionado", "ZacaríasOtro"}
    assert all(m["zona"] == "Móstoles" for m in miembros)
    # La autora no se sugiere a sí misma.
    res = client.get("/api/comunidad/miembros?q=zor", headers=session_headers("aliado", "97001"))
    assert res.get_json()["miembros"] == []


def test_api_autocompletado_requiere_sesion(client):
    assert client.get("/api/comunidad/miembros?q=a").status_code == 401


def test_admin_config_bienvenida_sin_tocar_el_resto(client, session_headers, api_comunidad):
    admin = session_headers("admin", "ADMIN001", permisos=["configurar"])
    res = client.put(
        "/api/admin/comunidad/config",
        json={"welcome_enabled": False, "welcome_author_codigo": "81366"},
        headers=admin,
    )
    assert res.status_code == 200, res.get_json()
    body = res.get_json()
    assert body["enabled"] is True and body["welcome_enabled"] is False
    client.put("/api/admin/comunidad/config", json={"welcome_enabled": True}, headers=admin)
