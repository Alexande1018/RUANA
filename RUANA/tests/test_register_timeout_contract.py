"""register.html: el alta no se queda colgada en un arranque en frío (Hosting corta a 60 s)."""
from pathlib import Path

HTML = (Path(__file__).resolve().parents[1] / "web" / "register.html").read_text(encoding="utf-8")
MENSAJE = "Puede que tu registro ya esté hecho: revisa tu correo, te llega tu código"


def _submit_block() -> str:
    i = HTML.index("submitRegistration(data) {")
    return HTML[i: HTML.index("generarCodigoAliado()", i)]


def test_fetch_registro_con_abortcontroller_a_45s():
    block = _submit_block()
    assert "new AbortController()" in block
    assert "REGISTRO_TIMEOUT_MS = 45000" in block
    assert "controller.abort()" in block
    assert "signal: controller ? controller.signal : undefined" in block
    assert "fetch('/api/aliados/registrar'" in block


def test_timeout_y_gateway_muestran_registro_posiblemente_hecho():
    block = _submit_block()
    assert "error.name === 'AbortError'" in block
    for status in ("502", "503", "504"):
        assert f"response.status === {status}" in block
    assert "this.mostrarRegistroPosiblementeHecho()" in block
    assert MENSAJE in block


def test_reintento_con_email_duplicado_tras_fallo_incierto():
    block = _submit_block()
    assert "intentoPrevioIncierto" in block
    assert "result.code === 'email_duplicado'" in block
    # código real del backend
    bp = (Path(__file__).resolve().parents[1] / "web" / "blueprints" / "aliado_bp.py").read_text(encoding="utf-8")
    assert "'email_duplicado'" in bp


def test_flujos_normales_intactos():
    block = _submit_block()
    assert "if (result.status === 'success')" in block
    assert "this.mostrarModalCodigoAliado(codigoAliado, mensajePendiente, mensajeEspera)" in block
    assert "result.message || 'Error al registrar'" in block
    assert "Error de conexión. Por favor intenta de nuevo." in block
