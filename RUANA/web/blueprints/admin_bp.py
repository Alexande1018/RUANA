"""Blueprint admin — lecturas dashboard + mutaciones seguras de control.

Rutas GET y mutaciones (activar/rechazar/eliminar aliado, forzar competencia, plazas, reglas)
movidas desde web/app.py. Comportamiento y paths idénticos.
Auth JWT/login/logout y cambio de contraseña permanecen en app.py.
Centro-comunicación mutaciones/listados → soporte_bp.
Incluye /api/stats, movimiento-24h, métricas, purga y finalizar competencias.
"""

from __future__ import annotations

from flask import Blueprint, jsonify, request

import json
import logging
from datetime import datetime

from core.settings import get_settings
from core.storage_manager import resolve_admin_document_access_url
from core.auth_session import _ruana_session_invalidate_for_codigo

from core import db_manager as db_manager_mod
from core.services import (
    admin_dashboard_service,
    admin_service,
    aliado_service,
    aviso_contacto_service,
    catalogo_service,
    chat_service,
    cloud_logging_service,
    competencia_service,
    contacto_service,
    evaluacion_service,
    grupo_service,
    invitacion_service,
    negociacion_service,
    pago_service,
    solicitud_service,
    uso_aliados_service,
)
from web.auth_decorators import (
    _admin_codigo,
    _admin_permisos_efectivos,
    _cron_secret_valid,
    require_admin,
    require_admin_escritura,
    require_admin_escritura_or_cron,
)

admin_bp = Blueprint("admin", __name__)


def get_db():
    """Usa get_db del módulo app cargado (RUANA.web.app o web.app) para respetar monkeypatch."""
    import sys
    for key in ("RUANA.web.app", "web.app"):
        mod = sys.modules.get(key)
        if mod is not None:
            fn = getattr(mod, "get_db", None)
            if callable(fn):
                return fn()
    return db_manager_mod.get_db()


@admin_bp.after_request
def _clear_admin_bootstrap_cache(response):
    """Mutación: incrementa la generación en BD (todos los workers de gunicorn)."""
    if request.method in ("POST", "PATCH", "PUT", "DELETE") and response.status_code < 400:
        try:
            admin_dashboard_service.bump_admin_bootstrap_generation(get_db())
        except Exception:
            try:
                admin_dashboard_service.clear_admin_bootstrap_cache()
            except Exception:
                pass
    return response


@admin_bp.route("/api/admin/bp-health", methods=["GET"])
def admin_bp_health():
    """Ping ligero del blueprint admin (no sustituye /api/admin/validar)."""
    return jsonify({"status": "ok", "dominio": "admin"})


@admin_bp.get("/api/admin/uso-aliados")
@require_admin
def admin_uso_aliados():
    dias = request.args.get("dias", "7")
    if dias not in {"1", "7", "30"}:
        return jsonify({"status": "error", "message": "Elige hoy, 7 o 30 días."}), 400
    try:
        datos = uso_aliados_service.resumen(get_db(), int(dias))
    except Exception:
        return jsonify({"status": "error", "message": "No se pudo consultar la actividad."}), 503
    response = jsonify({"status": "success", **datos})
    response.headers["Cache-Control"] = "private, no-store"
    return response


@admin_bp.route("/api/admin/me", methods=["GET"])
@require_admin
def admin_me():
    """GET permisos del admin actual (store por header o JWT)."""
    permisos = _admin_permisos_efectivos()
    return jsonify({"permisos": permisos or []})


@admin_bp.route("/api/admin/logs/errores", methods=["GET"])
@require_admin
def admin_logs_errores():
    """GET errores y warnings recientes desde Cloud Logging."""
    args = request.args
    try:
        resultado = cloud_logging_service.consultar_logs_errores(
            severity=args.get("severity"),
            horas=args.get("horas"),
            limite=args.get("limite") or args.get("limit"),
            aliado_codigo=args.get("aliado_codigo"),
            contacto_id=args.get("contacto_id"),
            admin_codigo=args.get("admin_codigo"),
            identificador=args.get("identificador"),
            page_token=args.get("page_token") or args.get("cursor"),
            insert_id=args.get("insert_id"),
            incluir_stack=args.get("incluir_stack"),
            desde=args.get("desde"),
            hasta=args.get("hasta"),
        )
    except ValueError as e:
        return jsonify({"status": "error", "message": str(e)}), 400
    except cloud_logging_service.CloudLoggingPermissionError as e:
        return jsonify({
            "status": "error",
            "code": "logging_viewer_missing",
            "message": str(e),
        }), 503
    except cloud_logging_service.CloudLoggingQueryError as e:
        return jsonify({
            "status": "error",
            "code": "cloud_logging_error",
            "message": str(e),
        }), 502
    if not args.get("insert_id"):
        try:
            ocultos = cloud_logging_service.listar_insert_ids_ocultos(get_db())
        except Exception:
            ocultos = set()
        resultado["entradas"] = cloud_logging_service.filtrar_entradas_ocultas(
            resultado.get("entradas") or [],
            ocultos,
        )
    return jsonify(resultado)


@admin_bp.route("/api/admin/logs/errores/ocultar", methods=["POST"])
@require_admin_escritura
def admin_logs_errores_ocultar():
    """Oculta una o más entradas del visor (no borra Cloud Logging)."""
    body = request.get_json(silent=True) or {}
    raw_ids = body.get("insert_ids") or body.get("insert_id") or []
    if isinstance(raw_ids, str):
        raw_ids = [raw_ids]
    if not isinstance(raw_ids, list):
        return jsonify({"status": "error", "message": "insert_ids debe ser una lista"}), 400
    ocultos = cloud_logging_service.ocultar_entradas_errores(
        get_db(),
        raw_ids,
        _admin_codigo(),
    )
    if not ocultos:
        return jsonify({"status": "error", "message": "Indica al menos un insert_id"}), 400
    return jsonify({"status": "success", "ocultos": ocultos})


@admin_bp.route("/api/admin/health-metrics", methods=["GET"])
@require_admin
def admin_health_metrics():
    """GET métricas de salud del sistema para el panel admin."""
    try:
        db = get_db()
        umbral = request.args.get("umbral_suplentes", 1, type=int)
        umbral = max(0, min(umbral, 10))
        metrics = admin_service.obtener_health_metrics_admin(db, umbral_suplentes=umbral)
        return jsonify(metrics)
    except Exception as e:
        return jsonify({"status": "error", "message": str(e)}), 500


@admin_bp.route("/api/admin/stats-24h", methods=["GET"])
@require_admin
def admin_stats_24h():
    """GET métricas de movimiento en las últimas 24h."""
    try:
        db = get_db()
        data = admin_service.obtener_stats_24h_panel(db)
        return jsonify({"status": "success", **data})
    except Exception as e:
        return jsonify({"status": "error", "message": str(e)}), 500


@admin_bp.route("/api/admin/invitaciones-recientes", methods=["GET"])
@require_admin
def admin_invitaciones_recientes():
    """GET últimas invitaciones generadas."""
    try:
        limite = request.args.get("limite", type=int) or 20
        limite = min(max(1, limite), 100)
        db = get_db()
        lista = invitacion_service.listar_invitaciones_recientes(db, limite=limite)
        return jsonify({"status": "success", "invitaciones": lista})
    except Exception as e:
        return jsonify({"status": "error", "message": str(e)}), 500


@admin_bp.route("/api/admin/dashboard-summary", methods=["GET"])
@require_admin
def admin_dashboard_summary():
    """GET resumen del dashboard global para el panel admin."""
    try:
        db = get_db()
        summary, _aliados = admin_dashboard_service.build_dashboard_summary(db)
        return jsonify(summary)
    except Exception as e:
        return jsonify({"status": "error", "message": str(e)}), 500


@admin_bp.route("/api/admin/bootstrap", methods=["GET"])
@require_admin
def admin_bootstrap():
    """GET único de apertura: mismos conteos que dashboard-summary + listas."""
    try:
        db = get_db()
        permisos = _admin_permisos_efectivos()
        payload = admin_dashboard_service.get_admin_bootstrap_cached(db, permisos=permisos)
        return jsonify(payload)
    except Exception as e:
        return jsonify({"status": "error", "message": str(e)}), 500


@admin_bp.route("/api/admin/suplentes-espera", methods=["GET"])
@require_admin
def admin_suplentes_espera():
    """GET aliados en estado en_espera."""
    try:
        db = get_db()
        aliados = aliado_service.listar_aliados_en_espera(db)
        return jsonify({"status": "success", "aliados": aliados, "total": len(aliados)})
    except Exception as e:
        return jsonify({"status": "error", "message": str(e)}), 500


@admin_bp.route("/api/admin/pending-users", methods=["GET"])
@admin_bp.route("/api/admin/aliados-pendientes", methods=["GET"])
@require_admin
def admin_pending_users():
    """GET aliados pendiente_validacion."""
    try:
        db = get_db()
        aliados = aliado_service.listar_aliados_pendiente_validacion(db)
        return jsonify({"status": "success", "aliados": aliados, "total": len(aliados)})
    except Exception as e:
        return jsonify({"status": "error", "message": str(e)}), 500


# --- Campamento Base #3 Fase 2: más lecturas admin ---

@admin_bp.route('/api/admin/metodos-pago', methods=['GET'])
@require_admin
def admin_obtener_metodos_pago():
    """Admin lee la configuracion actual de metodos de pago."""
    try:
        db = get_db()
        return jsonify({'status': 'success', 'metodos': pago_service.obtener_config_pago_manual(db)}), 200
    except Exception as e:
        return jsonify({'status': 'error', 'message': str(e)}), 500


@admin_bp.route('/api/admin/aliados/<codigo>/catalogo-servicios', methods=['GET'])
@require_admin
def admin_ver_catalogo_servicios_aliado(codigo):
    """
    GET /api/admin/aliados/<codigo>/catalogo-servicios
    Consulta privada del catálogo de servicios del aliado para administración.
    """
    try:
        codigo = (codigo or '').strip()
        if not codigo:
            return jsonify({'status': 'error', 'message': 'Código requerido'}), 400
        db = get_db()
        aliado = aliado_service.obtener_aliado_por_codigo(db, codigo)
        if not aliado:
            return jsonify({'status': 'error', 'message': f'Aliado {codigo} no encontrado'}), 404
        catalogo = catalogo_service.listar_catalogo_servicios_aliado(db, codigo)
        return jsonify({
            'status': 'success',
            'codigo': codigo,
            'nombre': aliado.get('nombre') or codigo,
            'catalogo_servicios': catalogo,
        })
    except Exception as e:
        return jsonify({'status': 'error', 'message': str(e)}), 500


@admin_bp.route('/api/admin/evaluaciones/<codigo_aliado>', methods=['GET'])
@require_admin
def admin_obtener_evaluacion(codigo_aliado):
    """
    GET /api/admin/evaluaciones/XXXXX
    Obtiene la evaluaci?n de un aliado para el panel admin (VER DETALLE).
    Si no existe en BD, calcula m?tricas e intenci?n/severidad/razones con el motor.
    """
    try:
        codigo_aliado = (codigo_aliado or '').strip()
        if not codigo_aliado:
            return jsonify({'status': 'error', 'message': 'Código de aliado requerido'}), 400
        db = get_db()
        evaluacion = evaluacion_service.obtener_evaluacion(db, codigo_aliado)
        if evaluacion:
            # Asegurar razones como lista para el frontend
            r = evaluacion.get('razones')
            if r is not None and not isinstance(r, list):
                try:
                    evaluacion = dict(evaluacion)
                    evaluacion['razones'] = json.loads(r) if isinstance(r, str) else (r if isinstance(r, list) else [])
                except Exception:
                    evaluacion = dict(evaluacion)
                    evaluacion['razones'] = []
            return jsonify({'status': 'success', 'evaluacion': evaluacion, 'timestamp': datetime.now().isoformat()})
        # Sin fila en evaluaciones: calcular m?tricas y decisión del motor (sin persistir)
        metrics = admin_service.obtener_metricas_motor_por_aliado(db, codigo_aliado)
        from engines.motor_evaluacion import MotorEvaluacion
        motor = MotorEvaluacion()
        decision = motor._evaluar_aliado(codigo_aliado, metrics)
        decision = motor._incorporar_persistencia(codigo_aliado, decision)
        evaluacion = {
            'intencion': decision.get('intencion', ''),
            'tasa_respuesta': metrics.get('tasa_respuesta'),
            'tasa_confirmacion': metrics.get('tasa_confirmacion'),
            'meses_sin_trabajo': metrics.get('meses_sin_trabajo'),
            'severidad': decision.get('severidad', 'normal'),
            'razones': decision.get('razones', []),
            'estado': decision.get('estado'),
            'score': decision.get('score'),
            'actualizado_en': datetime.now().isoformat(),
        }
        return jsonify({'status': 'success', 'evaluacion': evaluacion, 'timestamp': datetime.now().isoformat()})
    except Exception as e:
        return jsonify({'status': 'error', 'message': str(e)}), 500


def _registro_url_para_invitacion(codigo):
    base = (getattr(get_settings(), 'public_app_url', '') or request.host_url).rstrip('/')
    return f"{base}/invite.html?codigo={codigo}"


@admin_bp.route('/api/admin/invitacion-campanas', methods=['GET'])
@require_admin
def admin_listar_campanas_invitacion():
    """GET /api/admin/invitacion-campanas - Lista codigos multiuso de invitacion."""
    try:
        limite = request.args.get('limite', type=int) or 50
        db = get_db()
        campanas = invitacion_service.listar_campanas_invitacion(db, limite=limite)
        for campana in campanas:
            campana['registro_url'] = _registro_url_para_invitacion(campana.get('codigo', ''))
        return jsonify({'status': 'success', 'campanas': campanas})
    except Exception as e:
        return jsonify({'status': 'error', 'message': str(e)}), 500


@admin_bp.route('/api/admin/aliados-eliminados', methods=['GET'])
@require_admin
def admin_listar_aliados_eliminados():
    """
    GET /api/admin/aliados-eliminados
    Lista el archivo de aliados eliminados definitivamente (solo registro de auditoría).
    """
    try:
        db = get_db()
        aliados = aliado_service.listar_aliados_eliminados(db)
        return jsonify({'status': 'success', 'aliados': aliados}), 200
    except Exception as e:
        return jsonify({'status': 'error', 'message': str(e)}), 500


@admin_bp.route('/api/admin/solicitudes-baja', methods=['GET'])
@require_admin
def admin_listar_solicitudes_baja():
    """GET /api/admin/solicitudes-baja — peticiones de baja/borrado pendientes de gestión."""
    try:
        db = get_db()
        solicitudes = aliado_service.listar_solicitudes_baja_aliado(db)
        return jsonify({'status': 'success', 'solicitudes': solicitudes}), 200
    except Exception as e:
        return jsonify({'status': 'error', 'message': str(e)}), 500


@admin_bp.route('/api/admin/solicitudes-baja/<int:solicitud_id>', methods=['POST'])
@require_admin_escritura
def admin_resolver_solicitud_baja(solicitud_id):
    """POST /api/admin/solicitudes-baja/<id> Body: { estado, notas_admin? }."""
    try:
        data = request.get_json() or {}
        estado = (data.get('estado') or '').strip()
        notas = (data.get('notas_admin') or data.get('notas') or '').strip() or None
        db = get_db()
        result = aliado_service.resolver_solicitud_baja_aliado(
            db,
            solicitud_id,
            estado,
            admin_codigo=_admin_codigo() or None,
            notas_admin=notas,
        )
        status_code = 200 if result.get('status') == 'success' else 400
        return jsonify(result), status_code
    except Exception as e:
        return jsonify({'status': 'error', 'message': str(e)}), 500


@admin_bp.route('/api/admin/grupos', methods=['GET'])
@require_admin
def admin_listar_grupos():
    """
    GET /api/admin/grupos
    Todos los grupos con conteo de aliados activos/total, para visibilidad
    directa de la tabla grupos (id, CP, estado, fecha).
    """
    try:
        db = get_db()
        grupos = grupo_service.listar_grupos_admin(db)
        return jsonify({'status': 'success', 'grupos': grupos, 'total': len(grupos)})
    except Exception as e:
        return jsonify({'status': 'error', 'message': str(e)}), 500


@admin_bp.route('/api/admin/territorio/migracion-check', methods=['GET'])
@require_admin
def admin_territorio_migracion_check():
    """GET aliados sin grupo territorial válido e informe de migración."""
    try:
        from core.services import territorio_migracion_service
        db = get_db()
        return jsonify(territorio_migracion_service.comprobar_migracion(db))
    except Exception as e:
        return jsonify({'status': 'error', 'message': str(e)}), 500


@admin_bp.route('/api/admin/territorio/estado', methods=['GET'])
@require_admin
def admin_territorio_estado():
    """GET estado territorial de aliados por código postal y grupo."""
    try:
        from core.services import territorio_migracion_service
        db = get_db()
        return jsonify(territorio_migracion_service.listar_estado_territorial(db))
    except Exception as e:
        return jsonify({'status': 'error', 'message': str(e)}), 500


@admin_bp.route('/api/admin/grupos/procesar-no-viables', methods=['POST'])
@require_admin_escritura
def admin_procesar_grupos_no_viables():
    """
    POST /api/admin/grupos/procesar-no-viables
    Ejecuta grupo_service.procesar_grupos_no_viables(): para cada grupo activo
    con exactamente 1 aliado activo, intenta fusión con otro grupo compatible
    del mismo CP o disuelve y reubica al aliado.
    """
    try:
        db = get_db()
        resultados = grupo_service.procesar_grupos_no_viables(db)
        admin_service.registrar_evento_sistema(
            db,
            tipo='grupos_procesar_no_viables',
            descripcion=f'Procesados {len(resultados)} grupo(s) no viables',
            actor_tipo='admin',
            actor_codigo=_admin_codigo() or None,
            metadata={'resultados': resultados},
        )
        return jsonify({'status': 'success', 'procesados': len(resultados), 'resultados': resultados})
    except Exception as e:
        return jsonify({'status': 'error', 'message': str(e)}), 500


@admin_bp.route('/api/admin/aliados-sin-grupo', methods=['GET'])
@require_admin
def admin_aliados_sin_grupo():
    """
    GET /api/admin/aliados-sin-grupo
    Aliados activos con grupo_id = NULL.
    """
    try:
        db = get_db()
        aliados = grupo_service.listar_aliados_sin_grupo(db)
        return jsonify({'status': 'success', 'aliados': aliados, 'total': len(aliados)})
    except Exception as e:
        return jsonify({'status': 'error', 'message': str(e)}), 500


@admin_bp.route('/api/admin/aliados-sin-grupo/reasignar', methods=['POST'])
@require_admin_escritura
def admin_reasignar_aliados_sin_grupo():
    """
    POST /api/admin/aliados-sin-grupo/reasignar
    Body opcional: { "codigo": "12345" } para reasignar solo uno.
    Sin body, procesa todos los aliados sin grupo con el criterio de 2 pasos
    (plaza en grupo del invitador → plaza en grupo del mismo CP). No crea
    grupos nuevos; los que no encuentren plaza quedan sin tocar.
    """
    try:
        db = get_db()
        data = request.get_json(silent=True) or {}
        codigo_unico = (data.get('codigo') or '').strip()

        if codigo_unico:
            codigos = [codigo_unico]
        else:
            codigos = [a['codigo'] for a in grupo_service.listar_aliados_sin_grupo(db)]

        resultados = [grupo_service.intentar_reasignar_grupo_varado(db, c) for c in codigos]
        reasignados = [r for r in resultados if r.get('status') == 'reasignado']

        admin_service.registrar_evento_sistema(
            db,
            tipo='aliados_reasignar_sin_grupo',
            descripcion=f'{len(reasignados)} de {len(resultados)} aliado(s) varado(s) reasignados',
            actor_tipo='admin',
            actor_codigo=_admin_codigo() or None,
            metadata={'resultados': resultados},
        )
        return jsonify({
            'status': 'success',
            'total': len(resultados),
            'reasignados': len(reasignados),
            'resultados': resultados,
        })
    except Exception as e:
        return jsonify({'status': 'error', 'message': str(e)}), 500


@admin_bp.route('/api/admin/cron-status', methods=['GET'])
@require_admin
def admin_cron_status():
    """
    GET /api/admin/cron-status
    Última ejecución registrada de los procesos que dependen de un scheduler
    externo (finalizar-vencidas, motor/evaluar-periodico).
    """
    try:
        db = get_db()
        eventos = admin_service.obtener_eventos_recientes(db, limite=200)
        tipos = ('cron_finalizar_vencidas', 'cron_motor_evaluar_periodico')
        ultimos = {}
        for tipo in tipos:
            match = next((e for e in eventos if e.get('tipo') == tipo), None)
            ultimos[tipo] = match
        fin_auto = None
        try:
            from core.services import financial_automation_service as fas
            resumen = fas.obtener_resumen(db)
            fin_auto = resumen.get('ultima_ejecucion')
        except Exception:
            fin_auto = None
        return jsonify({
            'status': 'success',
            'ultimos': ultimos,
            'financial_automation': fin_auto,
        })
    except Exception as e:
        return jsonify({'status': 'error', 'message': str(e)}), 500


@admin_bp.route('/api/admin/grupos/<int:grupo_id>/oficios-cerrados', methods=['GET'])
@require_admin
def admin_grupo_oficios_cerrados(grupo_id):
    """
    GET /api/admin/grupos/<grupo_id>/oficios-cerrados
    Lista oficios cerrados en ese grupo (para modal Abrir plaza → Reabrir plaza cerrada).
    """
    try:
        db = get_db()
        oficios = grupo_service.listar_oficios_cerrados_grupo(db, grupo_id)
        return jsonify({'status': 'success', 'oficios': oficios})
    except Exception as e:
        return jsonify({'status': 'error', 'message': str(e)}), 500


@admin_bp.route('/api/admin/solicitudes', methods=['GET'])
@require_admin
def admin_solicitudes():
    """
    GET /api/admin/solicitudes
    Todas las solicitudes (pendientes y atendidas). Orden created_at DESC.
    """
    try:
        db = get_db()
        lista = solicitud_service.listar_solicitudes_admin_todas(db)
        return jsonify(lista)
    except Exception as e:
        return jsonify({'error': str(e)}), 500


@admin_bp.route('/api/admin/payment-conflicts', methods=['GET'])
@admin_bp.route('/api/admin/conflictos-pago', methods=['GET'])
@require_admin
def admin_payment_conflicts():
    """
    GET /api/admin/payment-conflicts
    Lista conflictos desde payment_conflicts (orden created_at DESC).
    Campos: id, trabajo_id, contratante_nombre, profesional_nombre, importes, estado, prueba_url, created_at.
    """
    try:
        db = get_db()
        lista = pago_service.listar_payment_conflicts_admin(db)
        return jsonify({'status': 'success', 'conflictos': lista, 'total': len(lista)})
    except Exception as e:
        return jsonify({'status': 'error', 'message': str(e)}), 500


@admin_bp.route('/api/admin/payment-conflicts/<int:conflict_id>', methods=['GET'])
@require_admin
def admin_payment_conflict_detail(conflict_id):
    """
    GET /api/admin/payment-conflicts/<id>
    Detalle de un conflicto para el panel admin (datos completos + prueba_url).
    """
    try:
        db = get_db()
        c = pago_service.obtener_payment_conflict(db, conflict_id)
        if not c:
            return jsonify({'status': 'error', 'message': 'Conflicto no encontrado'}), 404
        return jsonify({'status': 'success', 'conflicto': c})
    except Exception as e:
        return jsonify({'status': 'error', 'message': str(e)}), 500


@admin_bp.route('/api/admin/conversations', methods=['GET'])
@admin_bp.route('/api/admin/contactos-conversaciones', methods=['GET'])
@require_admin
def admin_conversations():
    """
    GET /api/admin/conversations
    Lista contactos con: id, solicitante, profesional, servicio, estado, importe,
    total_mensajes, ultimo_mensaje, fecha_inicio, fecha_cierre.
    """
    try:
        db = get_db()
        limite = request.args.get('limite', 10000, type=int)
        limite = min(max(1, limite), 50000)
        raw = chat_service.listar_contactos_recientes_con_chat(db, limite=limite)
        lista = []
        for c in raw:
            lista.append({
                'id': c.get('id'),
                'solicitante': c.get('solicitante_codigo'),
                'profesional': c.get('profesional_codigo'),
                'servicio': c.get('servicio'),
                'estado': c.get('estado'),
                'importe': c.get('importe_final'),
                'total_mensajes': c.get('num_mensajes', 0),
                'ultimo_mensaje': c.get('ultimo_mensaje_en'),
                'fecha_inicio': c.get('creado_en'),
                'fecha_cierre': c.get('fecha_cierre') or c.get('fecha_no_concretado'),
                # Compatibilidad con renderConversaciones
                'solicitante_codigo': c.get('solicitante_codigo'),
                'profesional_codigo': c.get('profesional_codigo'),
                'motivo_contacto': c.get('motivo_contacto'),
                'es_urgente': bool(c.get('es_urgente')),
                'urgente_marcado_en': c.get('urgente_marcado_en'),
                'importe_final': c.get('importe_final'),
                'comision': c.get('comision'),
                'num_mensajes': c.get('num_mensajes'),
                'ultimo_mensaje_en': c.get('ultimo_mensaje_en'),
                'creado_en': c.get('creado_en'),
            })
        return jsonify({'status': 'success', 'contactos': lista})
    except Exception as e:
        return jsonify({'status': 'error', 'message': str(e)}), 500


@admin_bp.route('/api/admin/competencias-activas', methods=['GET'])
@require_admin
def admin_competencias_activas():
    """
    GET /api/admin/competencias-activas
    Lista competencias activas: titular, suplente, grupo origen, scores, tiempo en competencia.
    Ordenado por fecha_inicio ascendente (m?s antiguas arriba).
    """
    try:
        db = get_db()
        try:
            competencia_service.procesar_competencia_automatica(db)
        except Exception:
            pass
        lista = competencia_service.listar_competencias_activas_admin(db)
        return jsonify({'status': 'success', 'competencias': lista})
    except Exception as e:
        return jsonify({'status': 'error', 'message': str(e)}), 500


@admin_bp.route('/api/admin/competencias-pendientes', methods=['GET'])
@require_admin
def admin_competencias_pendientes():
    """GET /api/admin/competencias-pendientes — titulares esperando retador."""
    try:
        db = get_db()
        lista = competencia_service.listar_competencias_pendientes_admin(db)
        return jsonify({'status': 'success', 'pendientes': lista})
    except Exception as e:
        return jsonify({'status': 'error', 'message': str(e)}), 500


@admin_bp.route('/api/admin/competencias-historial', methods=['GET'])
@require_admin
def admin_competencias_historial():
    """GET /api/admin/competencias-historial — auditoría de competencias finalizadas."""
    try:
        limite = request.args.get('limite', 50, type=int)
        db = get_db()
        lista = competencia_service.listar_competencias_historial_admin(db, limite=limite)
        return jsonify({'status': 'success', 'historial': lista})
    except Exception as e:
        return jsonify({'status': 'error', 'message': str(e)}), 500


@admin_bp.route('/api/admin/negociaciones', methods=['GET'])
@admin_bp.route('/api/admin/chats', methods=['GET'])
@require_admin
def admin_negociaciones():
    """
    GET /api/admin/negociaciones — listado de negociaciones guiadas (paginado).
    Alias legacy: /api/admin/chats
    """
    try:
        limite = request.args.get('limite', 10, type=int)
        limite = min(max(1, limite), 100)
        offset = request.args.get('offset', 0, type=int)
        offset = max(0, offset)
        db = get_db()
        raw = negociacion_service.listar_negociaciones_admin(db, limite=limite, offset=offset)
        conversaciones = []
        for c in raw:
            conversaciones.append({
                'contacto_id': c.get('contacto_id'),
                'solicitante': c.get('solicitante_codigo') or '',
                'profesional': c.get('profesional_codigo') or '',
                'estado': c.get('estado') or '',
                'paso_actual': c.get('paso_actual') or '',
                'acuerdo_completo': c.get('acuerdo_completo', False),
                'precio_acordado': c.get('precio_acordado') or '',
                'ultimo_evento': (c.get('ultimo_evento') or '')[:200],
                'fecha_ultimo': c.get('fecha_ultimo'),
                'num_eventos': c.get('num_eventos', 0),
                'es_urgente': c.get('es_urgente', False),
            })
        return jsonify({'status': 'success', 'conversaciones': conversaciones, 'negociaciones': conversaciones})
    except Exception as e:
        return jsonify({'status': 'error', 'message': str(e)}), 500


@admin_bp.route('/api/admin/contactos/<int:contacto_id>/negociacion', methods=['GET'])
@admin_bp.route('/api/admin/contactos/<int:contacto_id>/mensajes', methods=['GET'])
@require_admin
def admin_get_negociacion(contacto_id):
    """Detalle de negociación guiada para admin."""
    try:
        db = get_db()
        contacto = contacto_service.obtener_contacto_resumen(db, contacto_id)
        if not contacto:
            return jsonify({'status': 'error', 'message': 'Contacto no encontrado'}), 404
        eventos = negociacion_service.listar_eventos_negociacion(db, contacto_id)
        from core import negociacion_manager as neg_mgr
        neg = neg_mgr.parse_negociacion(contacto.get('negociacion_json'))
        return jsonify({
            'status': 'success',
            'contacto_id': contacto_id,
            'solicitante': contacto.get('solicitante_codigo'),
            'profesional': contacto.get('profesional_codigo'),
            'estado_contacto': contacto.get('estado'),
            'resumen': neg_mgr.resumen_acuerdo(neg),
            'negociacion': neg,
            'eventos': eventos,
        })
    except Exception as e:
        return jsonify({'status': 'error', 'message': str(e)}), 500


@admin_bp.route('/api/admin/chat-messages', methods=['GET'])
@require_admin
def admin_chat_messages_legacy():
    """Legacy — redirige a negociaciones."""
    return jsonify({
        'status': 'error',
        'message': 'El registro de chat libre fue reemplazado. Usa GET /api/admin/negociaciones',
        'messages': [],
    }), 410


def _resolve_admin_document_access_url(stored_url):
    """Respeta monkeypatch de web.app.resolve_admin_document_access_url en tests."""
    import sys
    for key in ("RUANA.web.app", "web.app"):
        mod = sys.modules.get(key)
        if mod is not None:
            fn = getattr(mod, "resolve_admin_document_access_url", None)
            if callable(fn):
                return fn(stored_url)
    return resolve_admin_document_access_url(stored_url)


@admin_bp.route('/api/admin/documentos/acceso', methods=['GET'])
@require_admin
def admin_documento_acceso():
    """
    GET /api/admin/documentos/acceso?url=<referencia>
    Devuelve una URL temporal para que el admin pueda abrir comprobantes en bucket privado.
    """
    stored_url = (request.args.get('url') or '').strip()
    if not stored_url:
        return jsonify({'status': 'error', 'message': 'Falta la referencia del documento.'}), 400
    try:
        access_url = _resolve_admin_document_access_url(stored_url)
        return jsonify({'status': 'success', 'url': access_url})
    except ValueError as e:
        return jsonify({'status': 'error', 'message': str(e)}), 400
    except Exception as e:
        return jsonify({'status': 'error', 'message': str(e)}), 500


@admin_bp.route('/api/admin/pagos-apoyo', methods=['GET'])
@require_admin
def admin_pagos_apoyo():
    """
    GET /api/admin/pagos-apoyo
    Lista contactos con trabajo_cerrado e importe_final (Apoyo RUANA) para confirmar pagos manuales.
    """
    try:
        db = get_db()
        lista = pago_service.listar_contactos_pagos_apoyo(db)
        return jsonify({'status': 'success', 'pagos': lista})
    except Exception as e:
        return jsonify({'status': 'error', 'message': str(e)}), 500


@admin_bp.route('/api/admin/pagos-en-revision', methods=['GET'])
@require_admin
def admin_pagos_en_revision():
    """
    GET /api/admin/pagos-en-revision
    Lista contactos con estado_pago = en_revision (comprobante subido, pendiente de aprobar/rechazar).
    """
    try:
        db = get_db()
        lista = pago_service.listar_contactos_pagos_en_revision(db)
        return jsonify({'status': 'success', 'pagos': lista})
    except Exception as e:
        return jsonify({'status': 'error', 'message': str(e)}), 500


@admin_bp.route('/api/admin/stripe/resumen', methods=['GET'])
@require_admin
def admin_stripe_resumen():
    """
    GET /api/admin/stripe/resumen
    Onboarding Stripe por aliado, transferencias y importe neto en tránsito.
    """
    try:
        db = get_db()
        result = pago_service.resumen_stripe_admin(db)
        status_code = 200 if result.get('status') == 'success' else 500
        return jsonify(result), status_code
    except Exception as e:
        return jsonify({'status': 'error', 'message': str(e)}), 500



@admin_bp.route('/api/admin/stripe/sincronizar', methods=['POST'])
@require_admin
def admin_stripe_sincronizar():
    """
    POST /api/admin/stripe/sincronizar
    Lee de Stripe el estado real de cada cuenta Connect y refresca los flags locales.
    Devuelve qué le falta a cada aliado (nombres de requisito de Stripe).
    """
    try:
        db = get_db()
        result = pago_service.sincronizar_estado_stripe_todos(db)
        status_code = 200 if result.get('status') in ('success', 'skipped') else 500
        return jsonify(result), status_code
    except Exception as e:
        return jsonify({'status': 'error', 'message': str(e)}), 500

# ---------- Mutaciones admin (control de aliados / plazas / reglas) ----------


@admin_bp.route('/api/admin/forzar-competencia', methods=['POST'])
@admin_bp.route('/api/admin/forzar-suplencia', methods=['POST'])
@require_admin
def admin_forzar_competencia():
    """
    POST /api/admin/forzar-competencia (alias: /api/admin/forzar-suplencia)
    Body: { "grupo_id": int, "oficio": str, "aliado_original_codigo": str, "retador_codigo": str }
    También acepta "suplente_codigo" por compatibilidad.
    """
    try:
        data = request.get_json() or {}
        grupo_id = data.get('grupo_id')
        oficio = (data.get('oficio') or '').strip()
        aliado_original_codigo = (data.get('aliado_original_codigo') or '').strip()
        retador_codigo = (data.get('retador_codigo') or data.get('suplente_codigo') or '').strip()
        if grupo_id is None or not oficio or not aliado_original_codigo or not retador_codigo:
            return jsonify({'status': 'error', 'message': 'Faltan grupo_id, oficio, aliado_original_codigo o retador_codigo'}), 400
        db = get_db()
        admin_codigo = _admin_codigo() or None
        result = competencia_service.forzar_competencia(db, int(grupo_id), oficio, aliado_original_codigo, retador_codigo, admin_codigo=admin_codigo)
        status_code = 200 if result.get('status') == 'success' else 400
        return jsonify(result), status_code
    except Exception as e:
        return jsonify({'status': 'error', 'message': str(e)}), 500


@admin_bp.route('/api/admin/suplentes-espera/<codigo>/incorporar', methods=['POST'])
@require_admin_escritura
def admin_incorporar_suplente_espera(codigo):
    """
    POST /api/admin/suplentes-espera/<codigo>/incorporar
    Body opcional: { "grupo_id": int }
    Incorpora al aliado en_espera: lo activa y asigna a un grupo con plaza libre.
    """
    try:
        data = request.get_json() or {}
        grupo_id = data.get('grupo_id')
        db = get_db()
        admin_codigo = _admin_codigo() or None
        result = aliado_service.incorporar_aliado_espera(db, codigo=codigo,
            grupo_id=int(grupo_id) if grupo_id else None,
            admin_codigo=admin_codigo,
        )
        status_code = 200 if result.get('status') == 'success' else 400
        return jsonify(result), status_code
    except Exception as e:
        return jsonify({'status': 'error', 'message': str(e)}), 500


@admin_bp.route('/api/admin/rechazar-aliado', methods=['POST'])
@require_admin_escritura
def admin_rechazar_aliado():
    """
    POST /api/admin/rechazar-aliado
    Body: { "codigo": "12345" }
    Rechaza un aliado pendiente de validación. Pasa a estado rechazado y no podrá entrar al panel.
    """
    try:
        data = request.get_json() or {}
        codigo = (data.get('codigo') or '').strip()
        if not codigo:
            return jsonify({'status': 'error', 'message': 'C?digo de aliado obligatorio'}), 400
        db = get_db()
        result = db.rechazar_aliado_pendiente(codigo)
        status_code = 200 if result.get('status') == 'success' else 400
        return jsonify(result), status_code
    except Exception as e:
        return jsonify({'status': 'error', 'message': str(e)}), 500


@admin_bp.route('/api/admin/eliminar-aliado', methods=['POST'])
@require_admin_escritura
def admin_eliminar_aliado():
    """
    POST /api/admin/eliminar-aliado
    Body: { "codigo": "12345", "motivo": "opcional" }
    Elimina el perfil de un aliado desde Control de aliados (expulsado/rechazado o borrado si placeholder).
    """
    try:
        data = request.get_json() or {}
        codigo = (data.get('codigo') or '').strip()
        if not codigo:
            return jsonify({'status': 'error', 'message': 'C?digo de aliado obligatorio'}), 400
        motivo = (data.get('motivo') or '').strip() or None
        db = get_db()
        result = aliado_service.eliminar_perfil_aliado_admin(db, codigo,
            motivo=motivo,
            admin_codigo=_admin_codigo() or None,
        )
        if result.get('status') == 'success':
            _ruana_session_invalidate_for_codigo(codigo)
        status_code = 200 if result.get('status') == 'success' else 400
        return jsonify(result), status_code
    except Exception as e:
        return jsonify({'status': 'error', 'message': str(e)}), 500


@admin_bp.route('/api/admin/users/<int:user_id>/activate', methods=['PATCH'])
@require_admin_escritura
def admin_users_activate(user_id):
    """
    PATCH /api/admin/users/{id}/activate
    Activa un aliado pendiente de validación por ID. Actualización en tiempo real.
    """
    try:
        db = get_db()
        result = aliado_service.activar_aliado_por_id(db, user_id)
        status_code = 200 if result.get('status') == 'success' else 400
        return jsonify(result), status_code
    except Exception as e:
        return jsonify({'status': 'error', 'message': str(e)}), 500


@admin_bp.route('/api/admin/aliados/<codigo>/codigo-postal', methods=['POST'])
@require_admin_escritura
def admin_corregir_cp_aliado(codigo):
    """POST /api/admin/aliados/<codigo>/codigo-postal Body: { codigo_postal }. Solo el CP."""
    try:
        from core.services import aliado_admin_estado_service as svc
        data = request.get_json() or {}
        result = svc.corregir_codigo_postal(
            get_db(), codigo, data.get('codigo_postal') or '', admin_codigo=_admin_codigo() or None
        )
        return jsonify(result), (200 if result.get('status') == 'success' else 400)
    except Exception as e:
        return jsonify({'status': 'error', 'message': str(e)}), 500


@admin_bp.route('/api/admin/aliados/<codigo>/baja', methods=['POST'])
@require_admin_escritura
def admin_baja_aliado(codigo):
    """POST /api/admin/aliados/<codigo>/baja Body: { motivo? }. No borra datos (estado inactivo)."""
    try:
        from core.services import aliado_admin_estado_service as svc
        data = request.get_json() or {}
        result = svc.dar_de_baja(
            get_db(), codigo, data.get('motivo') or '', admin_codigo=_admin_codigo() or None
        )
        if result.get('status') == 'success':
            _ruana_session_invalidate_for_codigo(codigo)
        return jsonify(result), (200 if result.get('status') == 'success' else 400)
    except Exception as e:
        return jsonify({'status': 'error', 'message': str(e)}), 500


@admin_bp.route('/api/admin/aliados/<codigo>/reactivar', methods=['POST'])
@require_admin_escritura
def admin_reactivar_aliado(codigo):
    """POST /api/admin/aliados/<codigo>/reactivar. Deshace /baja."""
    try:
        from core.services import aliado_admin_estado_service as svc
        result = svc.reactivar(get_db(), codigo, admin_codigo=_admin_codigo() or None)
        return jsonify(result), (200 if result.get('status') == 'success' else 400)
    except Exception as e:
        return jsonify({'status': 'error', 'message': str(e)}), 500


@admin_bp.route('/api/admin/aliados/<codigo>/score-ajuste', methods=['POST'])
@require_admin_escritura
def admin_score_ajuste_aliado(codigo):
    """POST /api/admin/aliados/<codigo>/score-ajuste
    Body: { "score_objetivo": int, "motivo": str, "dry_run": bool (por defecto true) }.
    Solo sube; un único movimiento en el historial; sin tope diario; sin notificar al aliado.
    """
    from core.services import score_ajuste_admin_service as svc
    data = request.get_json(silent=True)
    try:
        payload = svc.validar_payload(data)
        result = svc.ajustar_score_admin(
            get_db(), codigo, payload['score_objetivo'], payload['motivo'],
            admin_codigo=_admin_codigo() or None, dry_run=payload['dry_run'],
        )
        return jsonify(result), 200
    except svc.AjusteScoreError as e:
        return jsonify({'status': 'error', 'error': e.code, 'message': str(e)}), e.http
    except Exception:
        logging.getLogger(__name__).exception('[RUANA][SCORE_AJUSTE_ADMIN] Fallo en %s', codigo)
        return jsonify({'status': 'error', 'error': 'error_interno',
                        'message': 'No se pudo ajustar el score; no se ha cambiado nada.'}), 500


@admin_bp.route('/api/admin/activar-aliado', methods=['POST'])
@require_admin_escritura
def admin_activar_aliado():
    """
    POST /api/admin/activar-aliado
    Body: { "codigo": "12345" }
    Activa un aliado pendiente de validación (cambia estado a activo).
    """
    try:
        data = request.get_json() or {}
        codigo = (data.get('codigo') or '').strip()
        if not codigo:
            return jsonify({'status': 'error', 'message': 'C?digo de aliado obligatorio'}), 400
        db = get_db()
        result = aliado_service.activar_aliado_pendiente(db, codigo)
        status_code = 200 if result.get('status') == 'success' else 400
        return jsonify(result), status_code
    except Exception as e:
        return jsonify({'status': 'error', 'message': str(e)}), 500


@admin_bp.route('/api/admin/cerrar-oficio', methods=['POST'])
@require_admin_escritura
def admin_cerrar_oficio():
    """
    POST /api/admin/cerrar-oficio
    Body: { "grupo_id": int, "oficio": str }
    """
    try:
        data = request.get_json() or {}
        grupo_id = data.get('grupo_id')
        oficio = (data.get('oficio') or '').strip()
        if grupo_id is None or not oficio:
            return jsonify({'status': 'error', 'message': 'Faltan grupo_id u oficio'}), 400
        db = get_db()
        admin_codigo = _admin_codigo() or None
        result = grupo_service.cerrar_oficio_grupo(db, int(grupo_id), oficio, admin_codigo=admin_codigo)
        status_code = 200 if result.get('status') == 'success' else 400
        return jsonify(result), status_code
    except Exception as e:
        return jsonify({'status': 'error', 'message': str(e)}), 500


@admin_bp.route('/api/admin/abrir-plaza', methods=['POST'])
@require_admin
def admin_abrir_plaza():
    """
    POST /api/admin/abrir-plaza
    Body: { "grupo_id": int, "oficio": str }
    Abre plaza: nueva profesión o reabrir plaza cerrada en el grupo.
    """
    try:
        data = request.get_json() or {}
        grupo_id = data.get('grupo_id')
        oficio = (data.get('oficio') or '').strip()
        if grupo_id is None or not oficio:
            return jsonify({'status': 'error', 'message': 'Faltan grupo_id u oficio'}), 400
        db = get_db()
        admin_codigo = _admin_codigo() or None
        result = grupo_service.abrir_plaza_grupo(db, int(grupo_id), oficio, admin_codigo=admin_codigo)
        status_code = 200 if result.get('status') == 'success' else 400
        return jsonify(result), status_code
    except Exception as e:
        return jsonify({'status': 'error', 'message': str(e)}), 500


@admin_bp.route('/api/admin/generar-reporte', methods=['POST'])
@require_admin
def admin_generar_reporte():
    """
    POST /api/admin/generar-reporte
    Devuelve resumen de aliados, contactos, grupos, competencias, plazas cerradas.
    """
    try:
        db = get_db()
        result = db.generar_reporte()
        return jsonify(result)
    except Exception as e:
        return jsonify({'status': 'error', 'message': str(e)}), 500


@admin_bp.route('/api/admin/cambiar-reglas', methods=['POST'])
@require_admin_escritura
def admin_cambiar_reglas():
    """
    POST /api/admin/cambiar-reglas
    Body: { "clave": str, "valor": int }
    Claves: umbral_competencia, duracion_competencia_dias, purga_mensual_meses_sin_ganar, purga_score_bajo_umbral
    """
    try:
        data = request.get_json() or {}
        clave = (data.get('clave') or '').strip()
        valor = data.get('valor')
        if not clave or valor is None:
            return jsonify({'status': 'error', 'message': 'Faltan clave o valor'}), 400
        db = get_db()
        admin_codigo = _admin_codigo() or None
        result = db.cambiar_regla(clave, valor, admin_codigo=admin_codigo)
        status_code = 200 if result.get('status') == 'success' else 400
        return jsonify(result), status_code
    except Exception as e:
        return jsonify({'status': 'error', 'message': str(e)}), 500

# ---------- Stats / movimiento / cron competencias-purga ----------

@admin_bp.route('/api/stats', methods=['GET'])
@require_admin
def get_stats():
    """
    GET /api/stats
    Retorna estad?sticas generales del dashboard desde SQLite
    """
    try:
        db = get_db()
        stats = evaluacion_service.obtener_estadisticas_evaluaciones(db)

        conteo = aliado_service.contar_aliados_panel(db)
        total = int(conteo.get("total") or 0)
        activos = int(conteo.get("activos") or 0)

        retadores = db.contar_retadores_activos()
        suplentes = retadores  # alias
        en_espera = db.contar_aliados_en_espera() if hasattr(db, 'contar_aliados_en_espera') else 0
        en_riesgo = db.contar_aliados_en_riesgo()
        solicitudes_activas = solicitud_service.contar_solicitudes_activas(db)
        oficios_ocupados = catalogo_service.contar_oficios_ocupados(db)
        grupos_counts = grupo_service.contar_grupos(db)
        if not isinstance(grupos_counts, dict):
            grupos_counts = {'total': 0, 'activos': 0, 'en_competencia': 0, 'disueltos': 0}
        total_grupos = int(grupos_counts.get('total', 0) or 0)
        grupos_activos = int(grupos_counts.get('activos', 0) or 0)
        grupos_en_competencia = int(grupos_counts.get('en_competencia', 0) or 0)
        grupos_disueltos = int(grupos_counts.get('disueltos', 0) or 0)

        # M?tricas de contactos RUANA (contactos abiertos, disputas, etc.)
        contactos_metricas = admin_service.obtener_metricas_contactos(db)
        if isinstance(contactos_metricas, dict) and contactos_metricas.get('status') == 'success':
            contactos_payload = {
                k: v for k, v in contactos_metricas.items()
                if k != 'status'
            }
        else:
            contactos_payload = {}

        # Estado del sistema (Estable / Alerta / Cr?tico) basado en m?tricas reales
        contactos_disputa = contactos_payload.get('contactos_en_disputa', 0) or 0
        contactos_disputa_prolongada = contactos_payload.get('contactos_en_disputa_prolongada', 0) or 0
        pct_riesgo = (en_riesgo / activos * 100) if activos else 0
        if pct_riesgo <= 10 and contactos_disputa <= 2 and contactos_disputa_prolongada == 0:
            estado_sistema = 'Estable'
        elif pct_riesgo <= 25 and contactos_disputa <= 5:
            estado_sistema = 'Alerta'
        else:
            estado_sistema = 'Cr?tico'

        permisos = _admin_permisos_efectivos()
        return jsonify({
            'status': 'success',
            'permisos': permisos or [],
            'total_aliados': total,
            'aliados_activos': activos,
            'retadores': retadores,
            'suplentes': suplentes,  # alias compatibilidad
            'en_espera': en_espera,
            'en_riesgo': en_riesgo,
            'solicitudes_activas': solicitudes_activas,
            'oficios_ocupados': oficios_ocupados,
            'total_grupos': total_grupos,
            'grupos_activos': grupos_activos,
            'grupos_en_competencia': grupos_en_competencia,
            'grupos_disueltos': grupos_disueltos,
            'estado_sistema': estado_sistema,
            'evaluaciones': stats,
            'contactos': contactos_payload,
            'timestamp': datetime.now().isoformat()
        })
        
    except Exception as e:
        return jsonify({
            'status': 'error',
            'message': str(e)
        }), 500


@admin_bp.route('/api/movimiento-24h', methods=['GET'])
@require_admin
def get_movimiento_24h():
    """
    GET /api/movimiento-24h
    Movimiento del sistema en las ?ltimas 24h: solicitudes, invitaciones, contactos, top invitadores.
    Requiere sesi?n admin o JWT.
    """
    try:
        db = get_db()
        movimiento = admin_service.obtener_movimiento_24h(db)
        return jsonify({
            'status': 'success',
            'movimiento': movimiento,
            'timestamp': datetime.now().isoformat()
        })
    except Exception as e:
        return jsonify({'status': 'error', 'message': str(e)}), 500


@admin_bp.route('/api/movimiento-24h-horas', methods=['GET'])
@require_admin
def get_movimiento_24h_horas():
    """
    GET /api/movimiento-24h-horas
    Movimiento en las ?ltimas 24h agrupado por hora (00-23). Siempre devuelve 24 claves con valores num?ricos.
    """
    try:
        db = get_db()
        por_hora = admin_service.obtener_movimiento_24h_por_hora(db)
        return jsonify({
            'status': 'success',
            'por_hora': por_hora,
            'timestamp': datetime.now().isoformat()
        })
    except Exception as e:
        return jsonify({'status': 'error', 'message': str(e)}), 500


@admin_bp.route('/api/metricas-salud', methods=['GET'])
@require_admin
def get_metricas_salud():
    """
    GET /api/metricas-salud
    Cruce aliados, contactos, evaluaciones, invitaciones: ratio solicitud?invitaci?n,
    ratio invitaci?n?registro, oficios saturados/disponibles, zona mayor demanda, tasa retenci?n.
    Requiere sesi?n admin o JWT.
    """
    try:
        db = get_db()
        metricas = admin_service.obtener_metricas_salud(db)
        return jsonify({
            'status': 'success',
            'metricas': metricas,
            'timestamp': datetime.now().isoformat()
        })
    except Exception as e:
        return jsonify({'status': 'error', 'message': str(e)}), 500


@admin_bp.route('/api/eventos-recientes', methods=['GET'])
@require_admin
def get_eventos_recientes():
    """
    GET /api/eventos-recientes
    Devuelve las ?ltimas acciones relevantes registradas en el sistema (trazabilidad).
    Requiere sesi?n admin o JWT.
    """
    try:
        limite_raw = (request.args.get('limit') or '').strip()
        try:
            limite = int(limite_raw) if limite_raw else 10
        except Exception:
            limite = 10

        db = get_db()
        eventos = admin_service.obtener_eventos_recientes(db, limite)
        return jsonify({
            'status': 'success',
            'eventos': eventos,
            'timestamp': datetime.now().isoformat()
        })
    except Exception as e:
        return jsonify({'status': 'error', 'message': str(e)}), 500


@admin_bp.route('/api/competencia/finalizar-vencidas', methods=['POST'])
@require_admin_escritura_or_cron
def finalizar_competencia_vencidas():
    """
    POST /api/competencia/finalizar-vencidas
    Finaliza competencias cuya fecha_fin_prevista ha pasado. Mayor score permanece, el otro sale.
    Pensado para cron o ejecuci?n peri?dica.
    """
    try:
        db = get_db()
        resultados = competencia_service.finalizar_competencia_activas_vencidas(db)
        admin_service.registrar_evento_sistema(
            db,
            tipo='cron_finalizar_vencidas',
            descripcion=f'{len(resultados)} competencia(s) finalizada(s)',
            actor_tipo='cron' if _cron_secret_valid() else 'admin',
            metadata={'total': len(resultados)},
        )
        return jsonify({
            'status': 'success',
            'finalizadas': len(resultados),
            'resultados': resultados,
            'timestamp': datetime.now().isoformat()
        })
    except Exception as e:
        return jsonify({'status': 'error', 'message': str(e)}), 500


@admin_bp.route('/api/purga/mensual', methods=['POST'])
@require_admin_escritura_or_cron
def purga_mensual():
    """
    POST /api/purga/mensual
    Ejecuta la purga mensual de calidad: finaliza competencias vencidas y aplica reglas de pool.
    Aliados en pool (1 derrota) que no ganan competencia en N meses o mantienen score bajo
    ? expulsi?n temporal (suspendido_temporal). No permite acumulaci?n indefinida.
    Pensado para cron mensual.
    """
    try:
        db = get_db()
        resultado = competencia_service.purga_mensual(db)
        return jsonify({
            **resultado,
            'timestamp': datetime.now().isoformat()
        })
    except Exception as e:
        return jsonify({'status': 'error', 'message': str(e)}), 500


_admin_bp_logger = logging.getLogger(__name__)


def _recordatorios_contactos_24h(db, dry_run: bool = False):
    """Recordatorio 24 h de contactos en «iniciado» sin mensajes (app + correo, una vez)."""
    try:
        res = aviso_contacto_service.enviar_recordatorios_contactos_parados(db, dry_run=dry_run)
        if res.get('status') == 'success' and not dry_run and res.get('total'):
            admin_service.registrar_evento_sistema(
                db,
                tipo='recordatorio_contactos_24h',
                descripcion=f"{res.get('total', 0)} contacto(s) parado(s) recordados",
                actor_tipo='cron' if _cron_secret_valid() else 'admin',
                metadata={
                    'avisos_app': res.get('avisos_app', 0),
                    'correos': res.get('correos', 0),
                    'contactos': [d.get('contacto_id') for d in res.get('detalle', [])],
                },
            )
        return res
    except Exception:
        _admin_bp_logger.exception("Fallo en recordatorios de contactos 24 h")
        return {'status': 'error', 'message': 'Fallo en recordatorios de contactos'}


@admin_bp.route('/api/admin/contactos/recordatorios-24h', methods=['POST'])
@require_admin_escritura_or_cron
def admin_recordatorios_contactos_24h():
    """
    POST /api/admin/contactos/recordatorios-24h  {"dry_run": true|false}
    Lo mismo que hace el motor periódico tras evaluar: avisa una sola vez a las
    dos partes de cada contacto en «iniciado» sin mensajes desde hace 24 h
    (máx. 7 días, solicitud aún abierta). dry_run por defecto: solo lista.
    """
    data = request.get_json(silent=True) or {}
    dry_run = data.get('dry_run', True) not in (False, 0, '0', 'false', 'False')
    res = _recordatorios_contactos_24h(get_db(), dry_run=dry_run)
    code = 200 if res.get('status') == 'success' else 500
    return jsonify({**res, 'timestamp': datetime.now().isoformat()}), code


@admin_bp.route('/api/admin/motor/evaluar-periodico', methods=['POST'])
@require_admin_escritura_or_cron
def admin_motor_evaluar_periodico():
    """
    POST /api/admin/motor/evaluar-periodico
    Ejecuta el motor de evaluación v0.2 para todos los aliados activos.
    Pensado para Cloud Scheduler (X-Ruana-Cron-Secret) o admin con escritura.
    """
    try:
        db = get_db()
        resultado = evaluacion_service.ejecutar_motor_periodico(db)
        # Paso aparte del motor: recordatorio único a las 24 h de contactos
        # parados. No toca el Score y un fallo aquí no afecta al motor.
        recordatorios = _recordatorios_contactos_24h(db)
        if recordatorios is not None:
            resultado = {**resultado, 'recordatorios_contactos': recordatorios}
        if resultado.get('status') == 'success':
            admin_service.registrar_evento_sistema(
                db,
                tipo='cron_motor_evaluar_periodico',
                descripcion=f"{resultado.get('evaluados', 0)} aliado(s) evaluados",
                actor_tipo='cron' if _cron_secret_valid() else 'admin',
                metadata=resultado.get('resumen_estados', {}),
            )
        status_code = 200 if resultado.get('status') == 'success' else 500
        if status_code != 200:
            _admin_bp_logger.error("Motor periódico devolvió error: %s", resultado)
        return jsonify({**resultado, 'timestamp': datetime.now().isoformat()}), status_code
    except Exception:
        _admin_bp_logger.exception("Error ejecutando motor periódico (evaluar-periodico)")
        return jsonify({'status': 'error', 'message': 'Error interno ejecutando el motor periódico'}), 500


@admin_bp.route('/api/admin/contactos/<int:contacto_id>/negociacion', methods=['DELETE'])
@require_admin
def admin_eliminar_negociacion(contacto_id):
    """Elimina contacto y toda su negociación."""
    try:
        admin_codigo = _admin_codigo() or ''
        db = get_db()
        result = negociacion_service.eliminar_negociacion_admin(db, contacto_id, admin_codigo)
        code = 200 if result.get('status') == 'success' else 400
        return jsonify(result), code
    except Exception as e:
        return jsonify({'status': 'error', 'message': str(e)}), 500

