"""Validación de códigos postales españoles: lista real + API de escritura."""

from pathlib import Path
from types import SimpleNamespace

import pytest

from core import db_manager as db_module
from core.services.codigo_postal import (
    MENSAJE_CP_INEXISTENTE,
    es_codigo_postal_espanol,
    normalizar_codigo_postal,
    validar_codigo_postal_es,
)
from RUANA.web import app as app_module

WEB = Path(__file__).resolve().parents[1] / "web"


def _sqlite(tmp_path, monkeypatch):
    monkeypatch.setattr(
        db_module,
        "get_settings",
        lambda: SimpleNamespace(postgres_configured=False, database_url=""),
    )
    return db_module.DBManager(str(tmp_path / "ruana_codigo_postal.db"))


def _payload(**extra):
    data = {
        "nombre": "Ana Postal",
        "codigo_postal": "28044",
        "oficio": "Electricidad",
        "email": "ana.postal@example.com",
        "telefono": "+34600111311",
        "acepta_privacidad_y_terminos": True,
        "declara_mayoria_edad": True,
    }
    data.update(extra)
    return data


@pytest.mark.parametrize(
    "crudo,esperado",
    [
        ("28044", "28044"),
        ("46007", "46007"),
        ("03014", "03014"),
        ("  28 044  ", "28044"),
        ("03 014", "03014"),
    ],
)
def test_validar_cp_acepta_reales_y_normaliza_espacios(crudo, esperado):
    cp, err = validar_codigo_postal_es(crudo, obligatorio=True)
    assert err is None
    assert cp == esperado
    assert es_codigo_postal_espanol(crudo) is True


@pytest.mark.parametrize(
    "crudo",
    ["460003", "00000", "53000", "2804", "abcde", "28A44", "28999"],
)
def test_validar_cp_rechaza_inexistentes(crudo):
    cp, err = validar_codigo_postal_es(crudo, obligatorio=True)
    assert cp is None
    assert err == MENSAJE_CP_INEXISTENTE
    assert es_codigo_postal_espanol(crudo) is False


def test_normalizar_quita_espacios():
    assert normalizar_codigo_postal(" 28 044 ") == "28044"


def test_formulario_registro_valida_cp_antes_de_enviar():
    html = (WEB / "register.html").read_text(encoding="utf-8")
    js = (WEB / "static" / "js" / "codigo-postal.js").read_text(encoding="utf-8")
    assert "Ese código postal no existe" in html
    assert "Ese código postal no existe" in js
    assert 'id="codigo-postal"' in html
    assert 'type="number"' not in html.split('id="codigo-postal"', 1)[1].split(">", 1)[0]
    assert "validarEnServidor" in html


@pytest.mark.parametrize("cp", ["28044", "46007", "03014", " 28 044 "])
def test_registrar_acepta_cp_real(client, tmp_path, monkeypatch, cp):
    sqlite_db = _sqlite(tmp_path, monkeypatch)
    monkeypatch.setattr(app_module, "get_db", lambda: sqlite_db)
    suffix = "".join(ch for ch in cp if ch.isdigit())[-4:]
    resp = client.post(
        "/api/aliados/registrar",
        json=_payload(
            codigo_postal=cp,
            email=f"ok{suffix}@example.com",
            telefono=f"+3460012{suffix}",
        ),
    )
    assert resp.status_code == 201, resp.get_json()
    codigo = resp.get_json()["codigo"]
    conn = sqlite_db._connect()
    row = conn.execute(
        "SELECT codigo_postal FROM aliados WHERE codigo = ?", (codigo,)
    ).fetchone()
    conn.close()
    assert row[0] == "".join(ch for ch in cp if not str(ch).isspace())


@pytest.mark.parametrize("cp", ["460003", "00000", "53000", "2804", "abcde"])
def test_registrar_rechaza_cp_inexistente(client, tmp_path, monkeypatch, cp):
    sqlite_db = _sqlite(tmp_path, monkeypatch)
    monkeypatch.setattr(app_module, "get_db", lambda: sqlite_db)
    resp = client.post(
        "/api/aliados/registrar",
        json=_payload(codigo_postal=cp, email=f"ko{cp}@example.com", telefono="+34600111999"),
    )
    assert resp.status_code == 400
    data = resp.get_json()
    assert data["status"] == "error"
    assert data["message"] == MENSAJE_CP_INEXISTENTE
    assert data["field"] == "codigo_postal"
    conn = sqlite_db._connect()
    n = conn.execute("SELECT COUNT(*) FROM aliados").fetchone()[0]
    conn.close()
    assert n == 0


def test_actualizar_perfil_rechaza_cp_inexistente(client, tmp_path, monkeypatch, session_headers):
    sqlite_db = _sqlite(tmp_path, monkeypatch)
    monkeypatch.setattr(app_module, "get_db", lambda: sqlite_db)
    alta = client.post("/api/aliados/registrar", json=_payload())
    assert alta.status_code == 201, alta.get_json()
    codigo = alta.get_json()["codigo"]
    resp = client.put(
        f"/api/aliados/{codigo}",
        json={"codigo_postal": "460003"},
        headers=session_headers("aliado", codigo),
    )
    assert resp.status_code == 400
    assert resp.get_json()["message"] == MENSAJE_CP_INEXISTENTE
    conn = sqlite_db._connect()
    row = conn.execute(
        "SELECT codigo_postal FROM aliados WHERE codigo = ?", (codigo,)
    ).fetchone()
    conn.close()
    assert row[0] == "28044"


def test_actualizar_perfil_acepta_cp_real(client, tmp_path, monkeypatch, session_headers):
    sqlite_db = _sqlite(tmp_path, monkeypatch)
    monkeypatch.setattr(app_module, "get_db", lambda: sqlite_db)
    alta = client.post("/api/aliados/registrar", json=_payload())
    codigo = alta.get_json()["codigo"]
    resp = client.put(
        f"/api/aliados/{codigo}",
        json={"codigo_postal": " 46007 "},
        headers=session_headers("aliado", codigo),
    )
    assert resp.status_code == 200, resp.get_json()
    conn = sqlite_db._connect()
    row = conn.execute(
        "SELECT codigo_postal FROM aliados WHERE codigo = ?", (codigo,)
    ).fetchone()
    conn.close()
    assert row[0] == "46007"


def test_admin_corregir_cp_rechaza_inexistente(client, tmp_path, monkeypatch, session_headers):
    sqlite_db = _sqlite(tmp_path, monkeypatch)
    monkeypatch.setattr(app_module, "get_db", lambda: sqlite_db)
    alta = client.post("/api/aliados/registrar", json=_payload())
    codigo = alta.get_json()["codigo"]
    headers = session_headers("admin", "ADMIN001", permisos=["leer", "escribir"])
    resp = client.post(
        f"/api/admin/aliados/{codigo}/codigo-postal",
        json={"codigo_postal": "00000"},
        headers=headers,
    )
    assert resp.status_code == 400
    assert resp.get_json()["message"] == MENSAJE_CP_INEXISTENTE


def test_resolver_cp_marca_valido_e_invalido(client):
    ok = client.get("/api/territorio/resolver-cp?cp=03014")
    assert ok.status_code == 200
    data = ok.get_json()
    assert data["valido"] is True
    assert data["status"] == "success"

    ko = client.get("/api/territorio/resolver-cp?cp=460003")
    assert ko.status_code == 200
    data_ko = ko.get_json()
    assert data_ko["valido"] is False
    assert data_ko["message"] == MENSAJE_CP_INEXISTENTE


def test_register_html_no_reasigna_const_codigo_postal():
    """Regresión #303: `codigoPostal` se reasigna tras validar; no puede ser const."""
    from pathlib import Path
    import re

    html = (Path(__file__).resolve().parents[1] / "web" / "register.html").read_text(encoding="utf-8")
    assert "const codigoPostal =" not in html
    assert re.search(r"let codigoPostal = document\.getElementById\('codigo-postal'\)", html)
