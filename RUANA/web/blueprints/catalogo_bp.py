"""Blueprint de catálogo / filtros / health (extraído de web/app.py)."""

from __future__ import annotations

from datetime import datetime

from flask import Blueprint, jsonify, request

from core.db_manager import get_db
from web.catalogo_utils import _catalogo_oficios_desde_archivo

catalogo_bp = Blueprint('catalogo_bp', __name__)


@catalogo_bp.route('/api/catalogo/oficios', methods=['GET'])
def get_catalogo_oficios():
    """
    GET /api/catalogo/oficios
    Retorna el catálogo oficial de oficios RUANA en formato jerárquico.
    Cada oficio tiene nombre y lista de especializaciones (una plaza por especialización por grupo).
    """
    try:
        oficios = _catalogo_oficios_desde_archivo()
        if oficios:
            return jsonify({
                'status': 'success',
                'oficios': oficios,
                'timestamp': datetime.now().isoformat()
            })
        db = get_db()
        oficios = db.get_catalogo_oficios_jerarquico()
        return jsonify({
            'status': 'success',
            'oficios': oficios,
            'timestamp': datetime.now().isoformat()
        })
    except Exception as e:
        return jsonify({'status': 'error', 'message': str(e)}), 500


@catalogo_bp.route('/api/catalogo/oficios-raw', methods=['GET'])
def get_catalogo_oficios_raw():
    """Devuelve el catálogo leyendo solo el archivo config (sin BD). Fallback para el frontend."""
    oficios = _catalogo_oficios_desde_archivo()
    return jsonify({'status': 'success', 'oficios': oficios})


@catalogo_bp.route('/api/filtros', methods=['GET'])
def get_filtros():
    """
    GET /api/filtros
    Retorna opciones disponibles para filtros (extra?das de SQLite)
    """
    try:
        db = get_db()
        aliados = db.listar_aliados()

        zonas = sorted(list(set(a.get('codigo_postal', '') for a in aliados if a.get('codigo_postal'))))
        oficios = sorted(list(set(a.get('oficio', '') for a in aliados if a.get('oficio'))))

        return jsonify({
            'status': 'success',
            'zonas': zonas,
            'oficios': oficios,
            'estados': ['activo', 'inactivo'],
            'timestamp': datetime.now().isoformat()
        })

    except Exception as e:
        return jsonify({
            'status': 'error',
            'message': str(e)
        }), 500


@catalogo_bp.route('/api/health', methods=['GET'])
def health():
    """
    GET /api/health
    Verifica estado del servidor. No toca la BD (keepalive de Cloud Scheduler).

    GET /api/health?db=1 → además abre la BD del worker (dispara el init de
    esquema si es la primera vez) y devuelve cómo fue: ``fast_path`` (marca al
    día, 1 consulta) o el resultado del init completo. Para medir el arranque
    en frío; no expone datos.
    """
    body = {
        'status': 'healthy',
        'timestamp': datetime.now().isoformat()
    }
    if str(request.args.get('db') or '').strip() in ('1', 'true'):
        try:
            db = get_db()
            body['db'] = 'ok'
            body['backend'] = getattr(db, 'backend', None)
            body['schema_init'] = getattr(db, 'schema_init_result', None)
            body['schema_init_ms'] = getattr(db, 'schema_init_ms', None)
        except Exception as exc:
            body['db'] = 'error'
            body['db_error'] = type(exc).__name__
            return jsonify(body), 503
    return jsonify(body)

@catalogo_bp.route('/api/grupos/especializaciones-disponibles', methods=['GET'])
def get_especializaciones_disponibles():
    """
    GET /api/grupos/especializaciones-disponibles?codigo_postal=...&oficio_principal=...&grupo_id=...
    Deprecado: la plaza es por oficio principal, no por especialización.
    Devuelve el oficio como única opción con disponibilidad real.
    """
    try:
        codigo_postal = (request.args.get('codigo_postal') or '').strip()
        oficio_principal = (request.args.get('oficio_principal') or '').strip()
        grupo_id_raw = request.args.get('grupo_id')
        if not oficio_principal:
            return jsonify({'status': 'success', 'especializaciones': [], 'grupos': [], 'timestamp': datetime.now().isoformat()})
        db = get_db()
        grupos_a_consultar = []
        if grupo_id_raw and str(grupo_id_raw).isdigit():
            grupos_a_consultar = [{'id': int(grupo_id_raw)}]
        elif codigo_postal:
            grupos_a_consultar = db.obtener_grupos_activos_por_cp(codigo_postal)
        disponible = any(
            not db.plaza_ocupada_en_grupo(g.get('id') if isinstance(g, dict) else g, oficio_principal)
            for g in grupos_a_consultar
        )
        return jsonify({
            'status': 'success',
            'especializaciones': [{'nombre': oficio_principal, 'disponible': disponible}],
            'grupos': [g.get('id') if isinstance(g, dict) else g for g in grupos_a_consultar],
            'timestamp': datetime.now().isoformat()
        })
    except Exception as e:
        return jsonify({'status': 'error', 'message': str(e)}), 500

