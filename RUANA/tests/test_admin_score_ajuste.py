"""Ajuste manual de score por admin: POST /api/admin/aliados/<codigo>/score-ajuste."""
import json
from types import SimpleNamespace

import pytest

from core import db_manager as db_module
from core.services import score_service
from core.services import score_ajuste_admin_service as svc
from RUANA.web import app as app_module

URL = "/api/admin/aliados/{}/score-ajuste"
MOTIVO = "Rescate excepcional 30 nov"


@pytest.fixture
def sqlite_db(tmp_path, monkeypatch):
    monkeypatch.setattr(
        db_module,
        "get_settings",
        lambda: SimpleNamespace(postgres_configured=False, database_url=""),
    )
    return db_module.DBManager(str(tmp_path / "ruana_score_ajuste.db"))


def _crear(db, codigo, score):
    r = db.crear_aliado(
        codigo=codigo,
        nombre=f"Aliado {codigo}",
        marca="Marca",
        oficio="Electricidad",
        codigo_postal="28001",
        email=f"{codigo}@example.com",
        telefono=f"+34600{codigo}",
        estado="activo",
        score=score,
    )
    assert r.get("status") == "success", r
    conn = db._connect()
    conn.execute("UPDATE aliados SET score = ?, estado = 'activo' WHERE codigo = ?", (score, codigo))
    conn.commit()
    conn.close()


def _q(db, sql, params=()):
    conn = db._connect()
    try:
        return conn.execute(sql, params).fetchall()
    finally:
        conn.close()


def _score(db, codigo):
    return int(_q(db, "SELECT score FROM aliados WHERE codigo = ?", (codigo,))[0][0])


def _movs(db, codigo):
    return _q(db, "SELECT delta, motivo FROM score_movimientos WHERE codigo_aliado = ? ORDER BY id", (codigo,))


def _n(db, tabla):
    return int(_q(db, f"SELECT COUNT(*) FROM {tabla}")[0][0])


def _pendiente(db, codigo):
    grupo = _q(db, "SELECT grupo_id FROM aliados WHERE codigo = ?", (codigo,))[0][0] or 1
    conn = db._connect()
    conn.execute(
        "INSERT INTO competencia_pendiente (aliado_codigo, grupo_id, oficio, codigo_postal, score_al_crear, estado)"
        " VALUES (?, ?, 'Electricidad', '28001', 10, 'pendiente')",
        (codigo, grupo),
    )
    conn.commit()
    conn.close()


def _estado_pendiente(db, codigo):
    return _q(db, "SELECT estado FROM competencia_pendiente WHERE aliado_codigo = ?", (codigo,))[0][0]


def _post(client, db, monkeypatch, session_headers, codigo, body, permisos=None, raw=None):
    monkeypatch.setattr(app_module, "get_db", lambda: db)
    headers = session_headers("admin", "ADMIN001", permisos=permisos or ["leer", "escribir"])
    if raw is not None:
        headers = dict(headers)
        headers["Content-Type"] = "text/plain"
        return client.post(URL.format(codigo), data=raw, headers=headers)
    return client.post(URL.format(codigo), json=body, headers=headers)


# --- Permisos -----------------------------------------------------------------------

def test_sin_sesion_401(client):
    r = client.post(URL.format("49065"), json={"score_objetivo": 59, "motivo": MOTIVO, "dry_run": True})
    assert r.status_code == 401


def test_admin_solo_lectura_403(client, sqlite_db, monkeypatch, session_headers):
    _crear(sqlite_db, "49065", 47)
    r = _post(client, sqlite_db, monkeypatch, session_headers, "49065",
              {"score_objetivo": 59, "motivo": MOTIVO, "dry_run": False}, permisos=["leer"])
    assert r.status_code == 403
    assert _score(sqlite_db, "49065") == 47


def test_sesion_de_aliado_no_vale(client, sqlite_db, monkeypatch, session_headers):
    _crear(sqlite_db, "49065", 47)
    monkeypatch.setattr(app_module, "get_db", lambda: sqlite_db)
    r = client.post(URL.format("49065"), json={"score_objetivo": 59, "motivo": MOTIVO, "dry_run": False},
                    headers=session_headers("aliado", "49065"))
    assert r.status_code in (401, 403)
    assert _score(sqlite_db, "49065") == 47


# --- Validación ---------------------------------------------------------------------

@pytest.mark.parametrize("body,code", [
    ({"motivo": MOTIVO}, "score_objetivo_invalido"),
    ({"score_objetivo": "59", "motivo": MOTIVO}, "score_objetivo_invalido"),
    ({"score_objetivo": 59.5, "motivo": MOTIVO}, "score_objetivo_invalido"),
    ({"score_objetivo": True, "motivo": MOTIVO}, "score_objetivo_invalido"),
    ({"score_objetivo": -1, "motivo": MOTIVO}, "score_objetivo_fuera_de_rango"),
    ({"score_objetivo": 501, "motivo": MOTIVO}, "score_objetivo_fuera_de_rango"),
    ({"score_objetivo": 59}, "motivo_requerido"),
    ({"score_objetivo": 59, "motivo": "  "}, "motivo_requerido"),
    ({"score_objetivo": 59, "motivo": "x" * 201}, "motivo_largo"),
    ({"score_objetivo": 59, "motivo": MOTIVO, "dry_run": "false"}, "dry_run_invalido"),
])
def test_validacion_400(client, sqlite_db, monkeypatch, session_headers, body, code):
    _crear(sqlite_db, "49065", 47)
    r = _post(client, sqlite_db, monkeypatch, session_headers, "49065", body)
    assert r.status_code == 400
    assert r.get_json()["error"] == code
    assert _score(sqlite_db, "49065") == 47


def test_cuerpo_no_json_400(client, sqlite_db, monkeypatch, session_headers):
    _crear(sqlite_db, "49065", 47)
    r = _post(client, sqlite_db, monkeypatch, session_headers, "49065", None, raw="hola")
    assert r.status_code == 400
    assert r.get_json()["error"] == "json_requerido"


def test_aliado_inexistente_404(client, sqlite_db, monkeypatch, session_headers):
    r = _post(client, sqlite_db, monkeypatch, session_headers, "00000",
              {"score_objetivo": 59, "motivo": MOTIVO, "dry_run": False})
    assert r.status_code == 404


# --- dry_run --------------------------------------------------------------------------

def test_dry_run_por_defecto_no_escribe(client, sqlite_db, monkeypatch, session_headers):
    _crear(sqlite_db, "49065", 47)
    antes = (_n(sqlite_db, "score_movimientos"), _n(sqlite_db, "eventos_sistema"), _n(sqlite_db, "notificaciones_aliado"))
    r = _post(client, sqlite_db, monkeypatch, session_headers, "49065",
              {"score_objetivo": 59, "motivo": MOTIVO})
    assert r.status_code == 200
    d = r.get_json()
    assert d["dry_run"] is True
    assert d["accion"] == "simulado"
    assert (d["score_actual"], d["score_objetivo"], d["delta"]) == (47, 59, 12)
    assert d["estado_score_actual"] == "EN RIESGO" and d["estado_score_objetivo"] == "ESTABLE"
    assert d["umbral_competencia"] == 15
    assert d["cruza_umbral"] is False
    assert d["cancelaria_competencia_pendiente"] is False
    assert d["aplicado"] == 0
    assert _score(sqlite_db, "49065") == 47
    despues = (_n(sqlite_db, "score_movimientos"), _n(sqlite_db, "eventos_sistema"), _n(sqlite_db, "notificaciones_aliado"))
    assert antes == despues


def test_dry_run_anuncia_cancelacion_pero_no_cancela(client, sqlite_db, monkeypatch, session_headers):
    _crear(sqlite_db, "33091", 10)
    _pendiente(sqlite_db, "33091")
    r = _post(client, sqlite_db, monkeypatch, session_headers, "33091",
              {"score_objetivo": 59, "motivo": MOTIVO, "dry_run": True})
    d = r.get_json()
    assert d["cruza_umbral"] is True
    assert d["competencia_pendiente"] is True
    assert d["cancelaria_competencia_pendiente"] is True
    assert _estado_pendiente(sqlite_db, "33091") == "pendiente"
    assert _score(sqlite_db, "33091") == 10


# --- Aplicación real ----------------------------------------------------------------

def test_aplica_un_movimiento_sin_tope_y_sin_notificar(client, sqlite_db, monkeypatch, session_headers):
    _crear(sqlite_db, "49065", 47)
    notifs = _n(sqlite_db, "notificaciones_aliado")
    r = _post(client, sqlite_db, monkeypatch, session_headers, "49065",
              {"score_objetivo": 59, "motivo": MOTIVO, "dry_run": False})
    assert r.status_code == 200, r.get_json()
    d = r.get_json()
    assert d["accion"] == "aplicado"
    assert d["aplicado"] == 12 and d["score_final"] == 59
    assert _score(sqlite_db, "49065") == 59
    movs = _movs(sqlite_db, "49065")
    ajustes = [m for m in movs if str(m[1]).startswith("ajuste_admin_")]
    assert len(ajustes) == 1
    assert ajustes[0][0] == 12  # +12 > tope diario de 10: el tope no recorta este camino
    assert MOTIVO in ajustes[0][1]
    assert _n(sqlite_db, "notificaciones_aliado") == notifs
    ev = _q(sqlite_db, "SELECT actor_tipo, actor_codigo, metadata FROM eventos_sistema WHERE tipo = 'score_ajuste_admin'")
    assert len(ev) == 1
    assert ev[0][0] == "admin" and ev[0][1] == "ADMIN001"
    meta = json.loads(ev[0][2])
    assert meta["delta"] == 12 and meta["motivo"] == MOTIVO and meta["tope_diario_omitido"] is True


def test_idempotente_segunda_llamada_delta_cero(client, sqlite_db, monkeypatch, session_headers):
    _crear(sqlite_db, "75658", 48)
    body = {"score_objetivo": 59, "motivo": MOTIVO, "dry_run": False}
    assert _post(client, sqlite_db, monkeypatch, session_headers, "75658", body).get_json()["aplicado"] == 11
    d = _post(client, sqlite_db, monkeypatch, session_headers, "75658", body).get_json()
    assert d["delta"] == 0 and d["aplicado"] == 0 and d["accion"] == "sin_cambios"
    assert _score(sqlite_db, "75658") == 59
    assert len([m for m in _movs(sqlite_db, "75658") if str(m[1]).startswith("ajuste_admin_")]) == 1


def test_no_baja_score(client, sqlite_db, monkeypatch, session_headers):
    _crear(sqlite_db, "20521", 70)
    d = _post(client, sqlite_db, monkeypatch, session_headers, "20521",
              {"score_objetivo": 59, "motivo": MOTIVO, "dry_run": False}).get_json()
    assert d["status"] == "success" and d["accion"] == "sin_cambios"
    assert d["delta"] == -11 and d["aplicado"] == 0
    assert _score(sqlite_db, "20521") == 70
    assert _movs(sqlite_db, "20521") == [] or all(
        not str(m[1]).startswith("ajuste_admin_") for m in _movs(sqlite_db, "20521")
    )


def test_cancela_competencia_pendiente_al_superar_umbral(client, sqlite_db, monkeypatch, session_headers):
    _crear(sqlite_db, "33091", 10)
    _pendiente(sqlite_db, "33091")
    d = _post(client, sqlite_db, monkeypatch, session_headers, "33091",
              {"score_objetivo": 59, "motivo": MOTIVO, "dry_run": False}).get_json()
    assert d["score_final"] == 59
    assert d["competencia_pendiente_cancelada"] is True
    assert _estado_pendiente(sqlite_db, "33091") == "cancelada"
    ev = _q(sqlite_db, "SELECT actor_tipo FROM eventos_sistema WHERE tipo = 'competencia_pendiente_cancelada'")
    assert ev and ev[0][0] == "admin"


def test_bajo_umbral_no_cancela_pendiente(client, sqlite_db, monkeypatch, session_headers):
    _crear(sqlite_db, "26053", 5)
    _pendiente(sqlite_db, "26053")
    d = _post(client, sqlite_db, monkeypatch, session_headers, "26053",
              {"score_objetivo": 12, "motivo": MOTIVO, "dry_run": False}).get_json()
    assert d["score_final"] == 12
    assert d["competencia_pendiente_cancelada"] is False
    assert _estado_pendiente(sqlite_db, "26053") == "pendiente"


def test_competencia_activa_409(client, sqlite_db, monkeypatch, session_headers):
    _crear(sqlite_db, "92979", 12)
    _crear(sqlite_db, "92980", 30)
    conn = sqlite_db._connect()
    conn.execute(
        "INSERT INTO competencia (grupo_id, oficio, aliado_original_codigo, retador_codigo, fecha_fin_prevista, estado)"
        " VALUES (1, 'Electricidad', '92979', '92980', '2099-01-01 00:00:00', 'activa')"
    )
    conn.commit()
    conn.close()
    r = _post(client, sqlite_db, monkeypatch, session_headers, "92979",
              {"score_objetivo": 59, "motivo": MOTIVO, "dry_run": False})
    assert r.status_code == 409
    assert r.get_json()["error"] == "competencia_activa"
    assert _score(sqlite_db, "92979") == 12


# --- El tope diario sigue igual en el resto de caminos ----------------------------------

def test_tope_diario_intacto_en_reglas_normales(sqlite_db):
    _crear(sqlite_db, "11111", 47)
    r = score_service.aplicar_cambio_score_db(sqlite_db, "11111", 15, "regla_prueba")
    assert r["aplicado"] == 10
    assert _score(sqlite_db, "11111") == 57


def test_servicio_rechaza_codigo_vacio(sqlite_db):
    with pytest.raises(svc.AjusteScoreError):
        svc.ajustar_score_admin(sqlite_db, "  ", 59, MOTIVO, dry_run=True)
