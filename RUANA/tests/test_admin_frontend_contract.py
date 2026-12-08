import subprocess
from pathlib import Path


def test_admin_navigation_home_and_back_buttons():
    """Inicio permanece en /admin; Volver usa historial; finanzas tiene toolbar."""
    root = Path(__file__).resolve().parents[1] / "web"
    admin_html = (root / "admin.html").read_text(encoding="utf-8")
    shell_js = (root / "static" / "js" / "admin-shell.js").read_text(encoding="utf-8")
    financial_js = (root / "static" / "js" / "admin-financial-module.js").read_text(encoding="utf-8")

    assert 'id="adminNavHome"' in admin_html
    assert 'id="adminNavBack"' in admin_html
    assert 'id="adminBrandHome"' in admin_html
    assert 'href="/admin#resumen"' in admin_html
    assert 'class="admin-topbar-link">← Inicio</a>' not in admin_html
    assert "goAdminHome" in shell_js
    assert "goAdminBack" in shell_js
    assert "pushAdminNav" in shell_js
    assert "parseAdminHash" in shell_js
    assert "finanzas-detalle-" in shell_js
    assert "fin-toolbar" in financial_js
    assert "finSectionBack" in financial_js
    assert "pushHistory: true" in financial_js


def test_admin_errores_module_contract():
    """Visor de errores: pestaña, filtros y fetch autenticado a Cloud Logging."""
    root = Path(__file__).resolve().parents[1] / "web"
    admin_html = (root / "admin.html").read_text(encoding="utf-8")
    shell_js = (root / "static" / "js" / "admin-shell.js").read_text(encoding="utf-8")
    errores_js = (root / "static" / "js" / "admin-errores-module.js").read_text(encoding="utf-8")

    assert 'id="errores-logs-wrap"' in admin_html
    assert 'id="btn-actualizar-errores"' in admin_html
    assert 'id="filtro-errores-severity"' in admin_html
    assert 'id="btn-errores-cargar-mas"' in admin_html
    assert 'id="btn-errores-eliminar-sel"' in admin_html
    assert 'id="btn-errores-copiar-sel"' in admin_html
    assert ">Ver más</button>" in admin_html
    assert 'src="/static/js/admin-errores-module.js' in admin_html
    assert "id: 'errores'" in shell_js
    assert "/api/admin/logs/errores" in errores_js
    assert "/api/admin/logs/errores/ocultar" in errores_js
    assert "incluir_stack" in errores_js
    assert "getRuanaAuthHeaders" in errores_js
    assert "PAGE_SIZE = 8" in errores_js
    assert "errores-btn-copiar" in errores_js
    assert "Ver más" in errores_js


def test_admin_errores_mobile_card_layout_contract():
    """En ~380px el visor no puede ser una tabla de 7 columnas recortada al checkbox."""
    root = Path(__file__).resolve().parents[1] / "web"
    css = (root / "static" / "css" / "admin-ops-identity.css").read_text(encoding="utf-8")
    js = (root / "static" / "js" / "admin-errores-module.js").read_text(encoding="utf-8")
    html = (root / "admin.html").read_text(encoding="utf-8")
    styles = (root / "static" / "css" / "styles.css").read_text(encoding="utf-8")

    start = css.index("Visor de errores: tarjetas en pantallas estrechas")
    block = css[start:]
    assert "@media (max-width: 768px)" in block
    assert "#tabla-errores-logs .errores-log-row" in block
    assert "grid-template-areas:" in block
    assert '"check hora sev"' in block
    assert '"actions actions actions"' in block
    assert ".errores-log-detail[hidden]" in block
    assert "display: none !important" in block
    assert "errores-hora-cell" in js
    assert "errores-sev-cell" in js
    assert "errores-mod-cell" in js
    assert "errores-ids-cell" in js
    assert 'class="errores-hora-cell"' in html
    assert "#errores-logs-wrap .movimiento-24h-tabla-scroll" in css
    assert "min-width: 0" in css[css.index("#errores-logs-wrap .movimiento-24h-tabla-wrap") : css.index("#errores-logs-wrap .movimiento-24h-tabla-wrap") + 400]
    assert "#tabla-errores-logs .errores-actions-cell .btn-admin-action" in css
    assert "width: auto" in css[css.index("#tabla-errores-logs .errores-actions-cell .btn-admin-action") : css.index("#tabla-errores-logs .errores-actions-cell .btn-admin-action") + 120]
    assert "@media (max-width: 640px)" in styles
    assert "PAGE_SIZE = 8" in js
    assert "/api/admin/logs/errores/ocultar" in js


def test_admin_financial_module_uses_shared_auth_headers():
    """El panel financiero debe reutilizar la misma cabecera de sesión que el resto del admin."""
    root = Path(__file__).resolve().parents[1] / "web"
    financial_js = (root / "static" / "js" / "admin-financial-module.js").read_text(encoding="utf-8")
    admin_html = (root / "admin.html").read_text(encoding="utf-8")

    assert "getRuanaAuthHeaders" in financial_js
    assert "ruana:admin-auth-ready" in financial_js
    assert "onAuthReady" in financial_js
    assert "notifyAuthReady" in admin_html
    assert "ruana:admin-auth-ready" in admin_html


def test_admin_finanzas_deep_link_redirects_to_hash(client):
    resp = client.get("/admin/finanzas", follow_redirects=False)
    assert resp.status_code in (301, 302, 303, 307, 308)
    assert resp.headers.get("Location", "").endswith("/admin#finanzas")


def test_admin_fetch_response_destructuring_matches_fetch_order():
    resumen_js = (
        Path(__file__).resolve().parents[1]
        / "web"
        / "static"
        / "js"
        / "admin-resumen-module.js"
    )
    text = resumen_js.read_text(encoding="utf-8")

    assert "fetch('/api/admin/pagos-en-revision', fetchOpts)" in text
    assert (
        "conflictosData, pagosApoyoData, pagosEnRevisionData, stripeResumenData, solicitudesData"
        in text
    )
    assert "fetch('/api/admin/solicitudes-semanales', fetchOpts)" in text
    assert "solicitudesSemanalesData" in text


def test_readonly_admin_disables_all_write_actions():
    admin_html = Path(__file__).resolve().parents[1] / "web" / "admin.html"
    text = admin_html.read_text(encoding="utf-8")

    assert "document.querySelectorAll('.btn-admin-action[data-action]')" in text
    assert "data-action=\"crear-campana-invitacion\"" in text


def test_admin_has_payment_methods_management_contract():
    root = Path(__file__).resolve().parents[1] / "web"
    admin_html = (root / "admin.html").read_text(encoding="utf-8")
    sistema_js = (root / "static" / "js" / "admin-sistema-module.js").read_text(encoding="utf-8")
    resumen_js = (root / "static" / "js" / "admin-resumen-module.js").read_text(encoding="utf-8")

    assert 'id="metodos-pago-admin-wrap"' in admin_html
    assert 'data-action="editar-metodos-pago"' in admin_html
    assert 'id="admin-pago-manual-buscar"' in admin_html
    assert 'id="btn-habilitar-pago-manual"' in admin_html
    assert "fetch('/api/admin/metodos-pago', fetchOpts)" in resumen_js
    assert "accionEditarMetodosPago" in admin_html
    assert "accionEditarMetodosPago" in sistema_js
    assert "/api/admin/metodos-pago/qr-revolut" in sistema_js
    assert "/api/admin/metodos-pago/aliados" in sistema_js
    assert "apagado por defecto" in admin_html
    assert "bindPagoManualAllowlist" in admin_html
    assert "host.bindPagoManualAllowlist" in resumen_js
    assert "function resolverAliadoPagoManual(host, query)" in sistema_js
    assert "/^[A-Za-z0-9_-]{3,20}$/.test(raw)" in sistema_js
    assert "Error ejecutando accion admin" in admin_html
    assert "No se pudieron cargar los metodos de pago (HTTP " in resumen_js
    edit_start = sistema_js.index("function accionEditarMetodosPago(host)")
    edit_snippet = sistema_js[edit_start : edit_start + 7500]
    assert "getPayload" in edit_snippet
    assert "validate" in edit_snippet
    assert "JSON.stringify(body)" in edit_snippet
    assert "Indica al menos un metodo: Bizum, IBAN o QR." in edit_snippet
    assert "El telefono Bizum es obligatorio." not in edit_snippet
    assert "host.getAuthHeaders()" in edit_snippet
    assert "fail(" in edit_snippet
    assert "HTTP " in edit_snippet
    assert "await host.cargarDesdeApi()" in edit_snippet
    assert "host.renderMetodosPago" in edit_snippet
    assert "El guardado no se reflejó al recargar" in edit_snippet
    assert "perdidoIban" in edit_snippet
    assert "perdidoQr" in edit_snippet
    habilitar_start = sistema_js.index("async function habilitarPagoManualAliado(host)")
    habilitar_snippet = sistema_js[habilitar_start : habilitar_start + 2200]
    assert "try {" in habilitar_snippet
    assert "panel.showToast" in habilitar_snippet
    assert "No se pudo habilitar el pago manual. Inténtalo de nuevo." in habilitar_snippet
    assert "Sesión admin expirada o no autorizado." in habilitar_snippet
    bind_start = sistema_js.index("function bindPagoManualAllowlist(host)")
    bind_snippet = sistema_js[bind_start : bind_start + 1100]
    assert "wrap.dataset.boundPagoManual" in bind_snippet
    assert "closest('#btn-habilitar-pago-manual')" in bind_snippet


def test_admin_qr_upload_does_not_send_json_content_type():
    root = Path(__file__).resolve().parents[1] / "web"
    sistema_js = (root / "static" / "js" / "admin-sistema-module.js").read_text(encoding="utf-8")
    admin_html = (root / "admin.html").read_text(encoding="utf-8")

    assert "_sistemaModule" in admin_html
    assert "_skipContentType" in sistema_js
    start = sistema_js.index("fetch('/api/admin/metodos-pago/qr-revolut'")
    snippet = sistema_js[start : start + 360]

    assert "AdminAuthenticator.getAdminAuthHeaders({ _skipContentType: true })" in snippet


def test_admin_conflict_resolution_refreshes_api_data():
    ops_js = (
        Path(__file__).resolve().parents[1]
        / "web"
        / "static"
        / "js"
        / "admin-operaciones-module.js"
    )
    text = ops_js.read_text(encoding="utf-8")
    start = text.index("async function resolverConflictoDecision(host, decision)")
    snippet = text[start : start + 2200]

    assert "await host.cargarDesdeApi()" in snippet


def test_admin_aliado_detalle_has_delete_profile_button():
    root = Path(__file__).resolve().parents[1] / "web"
    admin_html = (root / "admin.html").read_text(encoding="utf-8")
    red_js = (root / "static" / "js" / "admin-red-module.js").read_text(encoding="utf-8")

    assert 'id="aliadoDetalleEliminar"' in admin_html
    assert "confirmarEliminarPerfil" in admin_html
    assert "confirmarEliminarPerfil" in red_js
    assert "/api/admin/eliminar-aliado" in red_js


def test_admin_document_view_uses_authenticated_access_endpoint():
    root = Path(__file__).resolve().parents[1] / "web"
    admin_html = (root / "admin.html").read_text(encoding="utf-8")
    ops_js = (root / "static" / "js" / "admin-operaciones-module.js").read_text(encoding="utf-8")

    assert "buildAdminDocumentLink" in admin_html
    assert "abrirDocumentoAdmin" in admin_html
    assert "/api/admin/documentos/acceso" in ops_js
    assert 'class="btn-link btn-ver-documento-admin"' in ops_js


def test_admin_resumen_module_is_wired():
    """Módulo AdminShell `resumen` extraído; AdminPanel solo fachada de render."""
    root = Path(__file__).resolve().parents[1] / "web"
    admin = (root / "admin.html").read_text(encoding="utf-8")
    resumen_js = (root / "static" / "js" / "admin-resumen-module.js").read_text(encoding="utf-8")
    modules_js = (root / "static" / "js" / "admin-modules.js").read_text(encoding="utf-8")

    assert 'src="/static/js/admin-modules.js"' in admin
    assert 'src="/static/js/admin-resumen-module.js' in admin
    assert "RuanaAdminModules" in modules_js
    assert "resumen: null" in modules_js
    assert "RuanaAdminModules.resumen" in resumen_js or "modules.resumen" in resumen_js
    assert "renderEstadoGlobal" in resumen_js
    assert "renderMovimiento" in resumen_js
    assert "renderMovimientoError" in resumen_js
    assert "renderMetricas" in resumen_js
    assert "total-aliados" in resumen_js
    assert "metrica-ratio-sol-inv" in resumen_js
    # Fachadas delgadas en AdminPanel
    assert "_resumenModule" in admin
    assert "mod.renderEstadoGlobal(data)" in admin
    assert "mod.renderMovimiento(this, data)" in admin
    assert "mod.renderMetricas(data)" in admin
    # Markup del resumen permanece (sin vaciar admin.html)
    assert 'class="estado-global"' in admin
    assert 'class="movimiento-sistema"' in admin
    assert 'class="metricas-salud"' in admin
    assert "cargarDesdeApi" in admin
    assert "mod.cargarDesdeApi(this)" in admin
    assert "/api/admin/dashboard-summary" in resumen_js
    assert "/api/admin/bootstrap" in resumen_js
    assert "function cargarDesdeApi(host)" in resumen_js or "async function cargarDesdeApi(host)" in resumen_js


def test_admin_operaciones_module_is_wired():
    """Módulo AdminShell `operaciones` (pagos/conflictos); AdminPanel solo fachada de render."""
    root = Path(__file__).resolve().parents[1] / "web"
    admin = (root / "admin.html").read_text(encoding="utf-8")
    ops_js = (root / "static" / "js" / "admin-operaciones-module.js").read_text(encoding="utf-8")
    modules_js = (root / "static" / "js" / "admin-modules.js").read_text(encoding="utf-8")

    assert 'src="/static/js/admin-modules.js"' in admin
    assert 'src="/static/js/admin-operaciones-module.js?v=20261120a"' in admin
    assert "RuanaAdminModules" in modules_js
    assert "operaciones: null" in modules_js
    assert "RuanaAdminModules.operaciones" in ops_js or "modules.operaciones" in ops_js
    assert "renderConflictosPago" in ops_js
    assert "renderPagosApoyo" in ops_js
    assert "renderPagosEnRevision" in ops_js
    assert "tbody-conflictos-pago" in ops_js
    assert "tbody-pagos-apoyo" in ops_js
    assert "tbody-pagos-en-revision" in ops_js
    # Fachadas delgadas en AdminPanel
    assert "_operacionesModule" in admin
    assert "mod.renderConflictosPago(this, conflictos)" in admin
    assert "mod.renderPagosApoyo(this, pagos)" in admin
    assert "mod.renderPagosEnRevision(this, pagos)" in admin
    # Markup permanece
    assert 'id="conflictos-pago-wrap"' in admin
    assert 'id="pagos-apoyo-wrap"' in admin
    assert 'id="pagos-en-revision-wrap"' in admin
    assert "cargarDesdeApi" in admin


def test_admin_referidos_tree_is_wired():
    """Árbol genealógico admin: referidos-module + red-explorer tras cargarDesdeApi."""
    root = Path(__file__).resolve().parents[1] / "web"
    admin = (root / "admin.html").read_text(encoding="utf-8")
    red_ex = (root / "static" / "js" / "admin-red-explorer-module.js").read_text(encoding="utf-8")
    referidos_js = (root / "static" / "js" / "referidos-module.js").read_text(encoding="utf-8")
    resumen_js = (root / "static" / "js" / "admin-resumen-module.js").read_text(encoding="utf-8")

    assert 'href="/static/css/referidos-tree.css"' in admin
    assert 'src="/static/js/referidos-module.js"' in admin
    assert 'src="/static/js/admin-red-explorer-module.js' in admin
    assert 'id="red-view-referidos"' in admin
    assert 'id="referidos-tree-admin"' in admin
    assert 'id="referidos-detail-admin"' in admin
    assert 'id="referidos-meta-admin"' in admin
    assert 'class="referidos-detail-panel empty"' in admin
    assert "RuanaReferidosTree" in referidos_js
    assert "loadAdmin" in referidos_js
    assert "/api/admin/referidos/raices" in referidos_js
    assert "initReferidosTree" in red_ex
    assert "initReferidosArbol" in red_ex
    assert "referidosTree.load()" in red_ex
    assert "mode: 'admin'" in red_ex
    assert "redEx.initReferidosTree(true)" in resumen_js
    assert "_redExplorerModule" in admin
    assert "mod.initReferidosArbol()" in admin


def test_admin_red_module_is_wired():
    """Módulo AdminShell `red` (jerarquía aliados); AdminPanel solo fachada."""
    root = Path(__file__).resolve().parents[1] / "web"
    admin = (root / "admin.html").read_text(encoding="utf-8")
    red_js = (root / "static" / "js" / "admin-red-module.js").read_text(encoding="utf-8")
    modules_js = (root / "static" / "js" / "admin-modules.js").read_text(encoding="utf-8")

    assert 'src="/static/js/admin-red-module.js?v=20261208prov"' in admin
    assert "red: null" in modules_js
    assert "modules.red" in red_js or "RuanaAdminModules.red" in red_js
    assert "renderAliadosJerarquia" in red_js
    assert "renderAliados" in red_js
    assert "abrirModalDetalle" in red_js
    assert "abrirLinajeDrawer" in red_js
    assert "_redModule" in admin
    assert "mod.renderAliadosJerarquia(this)" in admin
    assert "mod.renderAliados(this, aliadosData)" in admin
    assert 'id="aliados-jerarquia-nav"' in admin or 'id="aliados-cps-list"' in admin
    assert 'id="aliados-admin-list"' in admin


def test_admin_sistema_module_is_wired():
    """Módulo AdminShell `sistema` (campañas / reglas / métodos pago); fachadas."""
    root = Path(__file__).resolve().parents[1] / "web"
    admin = (root / "admin.html").read_text(encoding="utf-8")
    sistema_js = (root / "static" / "js" / "admin-sistema-module.js").read_text(encoding="utf-8")
    modules_js = (root / "static" / "js" / "admin-modules.js").read_text(encoding="utf-8")

    assert 'src="/static/js/admin-sistema-module.js"' in admin
    assert "sistema: null" in modules_js
    assert "modules.sistema" in sistema_js or "RuanaAdminModules.sistema" in sistema_js
    assert "accionCrearCampanaInvitacion" in sistema_js
    assert "accionCambiarReglas" in sistema_js
    assert "accionEditarMetodosPago" in sistema_js
    assert "accionAbrirPlaza" in sistema_js
    assert "_sistemaModule" in admin
    assert "mod.accionEditarMetodosPago(this)" in admin
    assert "mod.accionCrearCampanaInvitacion(this)" in admin
    assert 'data-action="crear-campana-invitacion"' in admin
    assert 'id="metodos-pago-admin-wrap"' in admin


def test_admin_inline_fetch_budget_and_module_coverage():
    """admin.html conserva auth fetches; carga/ops viven en módulos."""
    root = Path(__file__).resolve().parents[1] / "web"
    admin = (root / "admin.html").read_text(encoding="utf-8")
    resumen = (root / "static" / "js" / "admin-resumen-module.js").read_text(encoding="utf-8")
    ops = (root / "static" / "js" / "admin-operaciones-module.js").read_text(encoding="utf-8")
    sistema = (root / "static" / "js" / "admin-sistema-module.js").read_text(encoding="utf-8")
    red = (root / "static" / "js" / "admin-red-module.js").read_text(encoding="utf-8")

    assert admin.count("fetch(") < 15
    assert "fetch('/api/admin/validar'" in admin
    assert "fetch('/api/admin/me'" in admin or "fetch('/api/admin/me'," in admin
    assert "async function cargarDesdeApi(host)" in resumen
    assert "signal: loadController.signal" in resumen
    assert "fetchOptsAliados" in resumen
    assert "applyAliadosList" in resumen
    assert "Se mantienen las cifras anteriores." in resumen
    assert "if (tieneDatosCriticos)" in resumen
    assert "function setupEventListeners(host)" in resumen
    assert "abrirDocumentoAdmin" in ops
    assert "resolverConflictoDecision" in ops
    assert "cargarCampanasInvitacion" in sistema
    assert "activarAliadoPendiente" in red
    assert "mod.cargarDesdeApi(this)" in admin
    assert "mod.setupEventListeners(this)" in admin


def test_admin_score_bands_match_motor_ruana():
    """Distribución de scores admin usa las mismas bandas que score_service (350/200/50/15)."""
    root = Path(__file__).resolve().parents[1] / "web"
    admin = (root / "admin.html").read_text(encoding="utf-8")
    bands_js = (root / "static" / "js" / "admin-score-bands-module.js").read_text(encoding="utf-8")
    red_ex = (root / "static" / "js" / "admin-red-explorer-module.js").read_text(encoding="utf-8")
    cc = (root / "static" / "js" / "admin-command-center-module.js").read_text(encoding="utf-8")

    # La página carga el módulo; se admite el ?v= de cache-busting.
    assert '/static/js/admin-score-bands-module.js' in admin
    assert "RuanaAdminScoreBands" in bands_js
    assert "if (s >= 350) return 'elite';" in bands_js
    assert "if (s >= 200) return 'destacado';" in bands_js
    assert "if (s >= 50) return 'estable';" in bands_js
    assert "if (s >= 15) return 'en_riesgo';" in bands_js
    assert "return 'competencia';" in bands_js
    assert "Score alto (400+)" not in red_ex
    assert "s >= 400" not in red_ex
    assert "s >= 250" not in cc
    assert "RuanaAdminScoreBands" in red_ex
    assert "RuanaAdminScoreBands" in cc


def test_admin_muestra_solicitudes_semanales():
    """El panel admin lista las solicitudes de esta semana con respuestas."""
    root = Path(__file__).resolve().parents[1] / "web"
    admin_html = (root / "admin.html").read_text(encoding="utf-8")
    sistema_js = (root / "static" / "js" / "admin-sistema-module.js").read_text(
        encoding="utf-8"
    )
    resumen_js = (root / "static" / "js" / "admin-resumen-module.js").read_text(
        encoding="utf-8"
    )
    shell_js = (root / "static" / "js" / "admin-shell.js").read_text(encoding="utf-8")
    cc_js = (root / "static" / "js" / "admin-command-center-module.js").read_text(
        encoding="utf-8"
    )

    assert 'id="solicitudes-semanales-admin-wrap"' in admin_html
    assert 'id="tbody-solicitudes-semanales-admin"' in admin_html
    assert "Solicitudes de esta semana" in admin_html
    assert "function renderSolicitudesSemanalesAdmin(host, payload)" in sistema_js
    assert "renderSolicitudesSemanalesAdmin: renderSolicitudesSemanalesAdmin" in sistema_js
    assert "fetch('/api/admin/solicitudes-semanales', fetchOpts)" in resumen_js
    assert "host.renderSolicitudesSemanalesAdmin" in resumen_js
    assert "#solicitudes-semanales-admin-wrap" in shell_js
    assert "Solicitudes de esta semana" in cc_js
    assert "necesita un profesional de " in cc_js
    assert "' necesita un profesional'" in cc_js or '" necesita un profesional"' in cc_js
    assert "de profesional" not in cc_js
    assert "' necesita ' + esc(s.oficio" not in cc_js


def test_resolver_pago_manual_usa_codigo_tecleado_sin_cache():
    """El código 77357 se resuelve aunque _aliadosData esté vacío."""
    sistema_js = (
        Path(__file__).resolve().parents[1] / "web" / "static" / "js" / "admin-sistema-module.js"
    ).read_text(encoding="utf-8")
    start = sistema_js.index("function resolverAliadoPagoManual(host, query)")
    end = sistema_js.index("async function habilitarPagoManualAliado(host)")
    fn = sistema_js[start:end]
    script = (
        fn
        + """
const emptyHost = { _aliadosData: [] };
const fromCache = resolverAliadoPagoManual(
  { _aliadosData: [{ codigo: '77357', nombre: 'Ana' }] },
  '77357'
);
if (!fromCache || fromCache.nombre !== 'Ana') process.exit(2);
const typed = resolverAliadoPagoManual(emptyHost, '77357');
if (!typed || typed.codigo !== '77357') process.exit(3);
const blank = resolverAliadoPagoManual(emptyHost, '  ');
if (blank !== null) process.exit(4);
const unknownName = resolverAliadoPagoManual(emptyHost, 'nombre inventado');
if (unknownName !== null) process.exit(5);
console.log('ok');
"""
    )
    result = subprocess.run(["node", "-e", script], capture_output=True, text=True, check=False)
    assert result.returncode == 0, result.stderr + result.stdout
    assert "ok" in result.stdout
