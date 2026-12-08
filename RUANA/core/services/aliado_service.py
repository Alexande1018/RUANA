"""Servicio de dominio aliado (Campamento Base).

Extracción progresiva desde DBManager. Las fachadas permanecen en DBManager.
SQL de aliados vía AliadoRepo.
"""
from __future__ import annotations

from core.db_constants import ALIADO_FOTO_PERFIL_COLUMN, MAX_GRUPOS_POR_CP, _email_liberado_aliado, _telefono_liberado_aliado
from core.repositories.aliado_repo import AliadoRepo, _format_nombre_aliado_eliminado
from core.services import grupo_service
from core.services import territorio_service


from datetime import datetime, timedelta, timezone
import logging
import sqlite3
from typing import Any, Dict, List, Optional, Tuple

logger = logging.getLogger(__name__)

_repo = AliadoRepo()

COMO_NOS_CONOCISTE_OPCIONES = (
    "Recomendación de un aliado",
    "Búsqueda en internet",
    "Redes sociales",
    "Anuncio en Instagram",
    "Otro",
)
_ORIGEN_MAX = 100


def _texto_origen(value: Any, max_len: int = _ORIGEN_MAX) -> Optional[str]:
    """Recorta texto de atribución. Vacío o no imprimible → None."""
    if value is None:
        return None
    text = "".join(ch for ch in str(value) if ch.isprintable()).strip()
    if not text:
        return None
    return text[:max_len]


def normalizar_origen_registro(data: Dict[str, Any]) -> Dict[str, Any]:
    """Valida UTMs y la respuesta de «¿Cómo conociste RUANA?»."""
    raw_como = _texto_origen(data.get("como_nos_conociste"))
    como = None
    if raw_como:
        canon = {opcion.casefold(): opcion for opcion in COMO_NOS_CONOCISTE_OPCIONES}
        como = canon.get(raw_como.casefold())
        if not como:
            return {"error": "Elige una opción válida en «¿Cómo conociste RUANA?»."}
    return {
        "utm_source": _texto_origen(data.get("utm_source")),
        "utm_medium": _texto_origen(data.get("utm_medium")),
        "utm_campaign": _texto_origen(data.get("utm_campaign")),
        "como_nos_conociste": como,
    }


def guardar_origen_registro(db, codigo: str, origen: Dict[str, Any]) -> None:
    """Persiste atribución de alta. No-op si no hay ningún valor."""
    campos = ("utm_source", "utm_medium", "utm_campaign", "como_nos_conociste")
    if not codigo or not any(origen.get(campo) for campo in campos):
        return
    with db._lock:
        conn = db._connect()
        try:
            cursor = conn.cursor()
            _repo.update_origen_registro(
                cursor,
                codigo,
                origen.get("utm_source"),
                origen.get("utm_medium"),
                origen.get("utm_campaign"),
                origen.get("como_nos_conociste"),
            )
            conn.commit()
        finally:
            conn.close()



def _bienvenida_comunidad(db, codigo: Optional[str]) -> None:
    """Entre aliados: saludo automático tras quedar activo (después del commit).

    Nunca rompe el alta: cualquier fallo se queda en el log.
    """
    try:
        from core.services import comunidad_menciones_service
        comunidad_menciones_service.dar_bienvenida(db, str(codigo or "").strip())
    except Exception:
        logger.warning("Fallo en la bienvenida de Entre aliados", extra={"aliado_codigo": codigo}, exc_info=True)


def _codigo_por_id(db, aliado_id: int) -> Optional[str]:
    with db._lock:
        conn = db._connect()
        try:
            cursor = conn.cursor()
            row = _repo.select_activacion_por_id(cursor, int(aliado_id))
            if not row:
                return None
            return str(row["codigo"] if not isinstance(row, tuple) else row[1])
        finally:
            conn.close()


def activar_aliado_por_id(db, aliado_id: int) -> Dict[str, Any]:
    """Activa aliado por ID numérico (pendiente_validacion → activo) y asigna grupo."""
    result = _activar_aliado_por_id_tx(db, aliado_id)
    if isinstance(result, dict) and result.get('status') == 'success':
        try:
            _bienvenida_comunidad(db, _codigo_por_id(db, aliado_id))
        except Exception:
            logger.warning("Fallo localizando el aliado para la bienvenida", exc_info=True)
    return result


def activar_aliado_pendiente(db, codigo: str) -> Dict[str, Any]:
    """Cambia pendiente_validacion → activo y asigna grupo del invitador si hay plaza."""
    result = _activar_aliado_pendiente_tx(db, codigo)
    if isinstance(result, dict) and result.get('status') == 'success':
        _bienvenida_comunidad(db, codigo)
    return result


def incorporar_aliado_espera(db, codigo: str, grupo_id: Optional[int] = None,
                              admin_codigo: Optional[str] = None) -> Dict[str, Any]:
    """Incorpora un aliado en_espera a un grupo: estado → activo, asigna grupo."""
    result = _incorporar_aliado_espera_tx(db, codigo, grupo_id, admin_codigo)
    if isinstance(result, dict) and result.get('status') == 'success':
        _bienvenida_comunidad(db, codigo)
    return result

# --- Extraído de DBManager (aliado) ---

def crear_aliado(db, codigo: str, nombre: str, marca: str = "",
                oficio: str = "", codigo_postal: str = "",
                email: str = "", telefono: str = "",
                estado: str = "activo", score: int = 50,
                especializaciones: Optional[List[str]] = None,
                especializacion: Optional[str] = None,
                descripcion_servicio: Optional[str] = None,
                grupo_id_invitacion: Optional[int] = None) -> Dict[str, Any]:
    """
    Crea un nuevo aliado en la BD.
    Plaza por oficio principal (especializacion ignorada).
    Si CP lleno y oficio ocupado en todos → estado en_espera (lista de Suplentes).
    """
    with db._lock:
        conn = None
        try:
            conn = db._connect()
            cursor = conn.cursor()

            if _repo.select_id_por_codigo(cursor, codigo) is not None:
                return {'status': 'error', 'message': f'Código {codigo} ya existe'}

            if _repo.select_id_por_email_ocupado(cursor, email) is not None:
                return {'status': 'error', 'message': 'Este email ya está registrado'}

            if _repo.select_id_por_telefono_ocupado(cursor, telefono) is not None:
                return {'status': 'error', 'message': 'Este teléfono ya está registrado'}

            if not codigo or len(codigo) != 5 or not codigo.isdigit():
                return {'status': 'error', 'message': 'El código debe ser un número de 5 dígitos (error de validación backend)'}

            if not nombre or len(nombre) < 3:
                return {'status': 'error', 'message': 'El nombre es obligatorio y debe tener al menos 3 caracteres (error de validación backend)'}

            if not email or '@' not in email:
                return {'status': 'error', 'message': 'El email es obligatorio y debe ser válido (error de validación backend)'}

            import re
            digitos_telefono = re.sub(r'\D', '', telefono)
            if not telefono or len(digitos_telefono) < 7:
                return {'status': 'error', 'message': 'El teléfono es obligatorio y debe tener al menos 7 dígitos (error de validación backend)'}

            oficio_stripped = str(oficio).strip() if oficio else ''
            catalogo_oficial = {str(o).strip() for o in db.get_catalogo_oficios_ruana() if o and str(o).strip()}
            oficio_canonico = db._resolver_en_conjunto_catalogo(oficio_stripped, catalogo_oficial) if oficio_stripped else None
            en_catalogo = oficio_canonico is not None
            if oficio_canonico:
                oficio_stripped = oficio_canonico
            estado_final = estado
            if oficio_stripped and not en_catalogo and estado != 'pendiente_completar':
                estado_final = 'pendiente_validacion'

            # Asignación de grupo: solo si oficio en catálogo
            grupo_preferido_id = None
            mensaje_lista_espera = None
            ya_territorial = False
            if codigo_postal:
                ya_territorial = db.contar_grupos_activos_por_cp(codigo_postal) > 0
            if en_catalogo and oficio_stripped and estado_final not in ('pendiente_validacion', 'pendiente_completar'):
                grupo_preferido_id, estado_asig, mensaje_lista_espera = grupo_service.resolver_asignacion_registro(
                    db, cursor, codigo_postal, oficio_stripped, grupo_id_invitacion
                )
                if estado_asig == 'en_espera':
                    estado_final = 'en_espera'

            aliado_id = _repo.insertar(
                cursor, codigo, nombre, marca, oficio_stripped or oficio, codigo_postal, email, telefono,
                estado_final, score, descripcion_servicio,
            )
            conn.commit()

            # Asignar grupo
            if estado_final not in ('pendiente_validacion', 'pendiente_completar', 'en_espera'):
                if grupo_preferido_id:
                    _repo.update_grupo_id(cursor, grupo_preferido_id, aliado_id)
                    conn.commit()
                elif codigo_postal and en_catalogo and oficio_stripped:
                    ubic = territorio_service.resolver_ciudad(db, codigo_postal)
                    grupo_service.asignar_territorial_post_insert(
                        db,
                        cursor,
                        aliado_id,
                        codigo_postal,
                        oficio_stripped,
                        (ubic or {}).get("ciudad") or "",
                        (ubic or {}).get("provincia") or "",
                    )
                    conn.commit()
                try:
                    if ya_territorial and codigo_postal and en_catalogo and oficio_stripped:
                        ubic = territorio_service.resolver_ciudad(db, codigo_postal)
                        grupo_service.registrar_elegible_cp(
                            db,
                            codigo_postal,
                            (ubic or {}).get("ciudad") or "",
                            (ubic or {}).get("provincia") or "",
                        )
                except Exception as e:
                    logger.warning(
                        "Fallo al registrar histórico de CP elegible",
                        extra={"aliado_codigo": codigo, "error": str(e)},
                        exc_info=True,
                    )

            row = _repo.select_fila_basica_por_id(cursor, aliado_id)
            if row and hasattr(row, 'keys'):
                aliado_row = dict(row)
            elif row and isinstance(row, (list, tuple)):
                cols = ('id', 'codigo', 'nombre', 'marca', 'oficio', 'codigo_postal', 'grupo_id', 'email', 'telefono', 'estado', 'score', 'descripcion_servicio', 'creado_en', 'actualizado_en')
                aliado_row = dict(zip(cols, row))
            else:
                aliado_row = {
                    'id': aliado_id, 'codigo': codigo, 'nombre': nombre, 'marca': marca, 'oficio': oficio,
                    'codigo_postal': codigo_postal, 'grupo_id': None, 'email': email, 'telefono': telefono,
                    'estado': estado_final, 'score': score, 'creado_en': datetime.now().isoformat(), 'actualizado_en': None
                }

            out = {'status': 'success', **aliado_row}
            if mensaje_lista_espera:
                out['mensaje_lista_espera'] = mensaje_lista_espera
                try:
                    db._procesar_competencias_pendientes(codigo_postal, oficio_stripped)
                except Exception as e:
                    logger.warning(
                        "Fallo al procesar competencias pendientes tras lista de espera",
                        extra={"aliado_codigo": codigo, "error": str(e)},
                        exc_info=True,
                    )
            return out

        except sqlite3.IntegrityError as e:
            logger.error(
                "Fallo de integridad al crear aliado",
                extra={"aliado_codigo": codigo, "error": str(e)},
                exc_info=True,
            )
            try:
                if conn is not None:
                    conn.rollback()
            except Exception:
                pass
            return {'status': 'error', 'message': f'Error de integridad: {e}'}
        except Exception as e:
            logger.error(
                "Fallo al crear aliado",
                extra={"aliado_codigo": codigo, "error": str(e)},
                exc_info=True,
            )
            try:
                if conn is not None:
                    conn.rollback()
            except Exception:
                pass
            return {'status': 'error', 'message': str(e)}
        finally:
            if conn is not None:
                conn.close()

def completar_aliado_pendiente(db, codigo: str, nombre: str, marca: str = "",
                               oficio: str = "", codigo_postal: str = "",
                               email: str = "", telefono: str = "",
                               estado: str = "activo", score: int = 50,
                               especializaciones: Optional[List[str]] = None,
                               especializacion: Optional[str] = None,
                               descripcion_servicio: Optional[str] = None,
                               grupo_id_invitacion: Optional[int] = None) -> Dict[str, Any]:
    """Completa un aliado placeholder creado por invitacion y conserva su codigo.
    especializaciones y especializacion ignorados (plaza solo por oficio).
    """
    codigo = (codigo or "").strip()
    with db._lock:
        conn = None
        try:
            conn = db._connect()
            cursor = conn.cursor()

            row = _repo.select_id_estado_por_codigo(cursor, codigo)
            if not row:
                return {'status': 'error', 'message': 'Codigo de invitacion no encontrado'}
            aliado_id = row[0]
            estado_actual = (row[1] or '').strip()
            if estado_actual != 'pendiente_completar':
                return {'status': 'error', 'message': 'Codigo de invitacion ya usado'}

            if _repo.select_id_por_email_ocupado_excluyendo(cursor, email, codigo) is not None:
                return {'status': 'error', 'message': f'El email {email} ya esta registrado'}

            if _repo.select_id_por_telefono_ocupado_excluyendo(cursor, telefono, codigo) is not None:
                return {'status': 'error', 'message': f'El telefono {telefono} ya esta registrado'}

            if not codigo or len(codigo) != 5 or not codigo.isdigit():
                return {'status': 'error', 'message': 'El codigo de invitacion debe ser un numero de 5 digitos'}
            if not nombre or len(nombre) < 3:
                return {'status': 'error', 'message': 'El nombre es obligatorio y debe tener al menos 3 caracteres'}
            if not email or '@' not in email:
                return {'status': 'error', 'message': 'El email es obligatorio y debe ser valido'}

            import re
            digitos_telefono = re.sub(r'\D', '', telefono)
            if not telefono or len(digitos_telefono) < 7:
                return {'status': 'error', 'message': 'El telefono es obligatorio y debe tener al menos 7 digitos'}

            oficio_stripped = str(oficio).strip() if oficio else ''
            catalogo_oficial = {str(o).strip() for o in db.get_catalogo_oficios_ruana() if o and str(o).strip()}
            oficio_canonico = db._resolver_en_conjunto_catalogo(oficio_stripped, catalogo_oficial) if oficio_stripped else None
            en_catalogo = oficio_canonico is not None
            if oficio_canonico:
                oficio_stripped = oficio_canonico
            estado_final = estado
            if oficio_stripped and not en_catalogo:
                estado_final = 'pendiente_validacion'

            # Asignación de grupo
            grupo_preferido_id = None
            mensaje_lista_espera = None
            ya_territorial = False
            if codigo_postal:
                ya_territorial = db.contar_grupos_activos_por_cp(codigo_postal) > 0
            if en_catalogo and oficio_stripped and estado_final not in ('pendiente_validacion',):
                grupo_preferido_id, estado_asig, mensaje_lista_espera = grupo_service.resolver_asignacion_registro(
                    db, cursor, codigo_postal, oficio_stripped, grupo_id_invitacion
                )
                if estado_asig == 'en_espera':
                    estado_final = 'en_espera'

            if _repo.update_completar_pendiente(
                cursor, aliado_id, nombre, marca, oficio_stripped or oficio, codigo_postal, email, telefono,
                estado_final, score, descripcion_servicio,
            ) != 1:
                conn.rollback()
                return {'status': 'error', 'message': 'Codigo de invitacion ya usado'}
            conn.commit()

            if en_catalogo and oficio_stripped and estado_final not in ('pendiente_validacion', 'en_espera'):
                if grupo_preferido_id:
                    _repo.update_grupo_id(cursor, grupo_preferido_id, aliado_id)
                    conn.commit()
                elif codigo_postal:
                    ubic = territorio_service.resolver_ciudad(db, codigo_postal)
                    grupo_service.asignar_territorial_post_insert(
                        db,
                        cursor,
                        aliado_id,
                        codigo_postal,
                        oficio_stripped,
                        (ubic or {}).get("ciudad") or "",
                        (ubic or {}).get("provincia") or "",
                    )
                    conn.commit()
                try:
                    if ya_territorial and codigo_postal and en_catalogo and oficio_stripped:
                        ubic = territorio_service.resolver_ciudad(db, codigo_postal)
                        grupo_service.registrar_elegible_cp(
                            db,
                            codigo_postal,
                            (ubic or {}).get("ciudad") or "",
                            (ubic or {}).get("provincia") or "",
                        )
                except Exception as e:
                    logger.warning(
                        "Fallo al registrar histórico de CP elegible",
                        extra={"aliado_codigo": codigo, "error": str(e)},
                        exc_info=True,
                    )

            row = _repo.select_fila_basica_por_id(cursor, aliado_id)
            if row and hasattr(row, 'keys'):
                aliado_row = dict(row)
            elif row and isinstance(row, (list, tuple)):
                cols = ('id', 'codigo', 'nombre', 'marca', 'oficio', 'codigo_postal', 'grupo_id', 'email', 'telefono', 'estado', 'score', 'descripcion_servicio', 'creado_en', 'actualizado_en')
                aliado_row = dict(zip(cols, row))
            else:
                aliado_row = {
                    'id': aliado_id, 'codigo': codigo, 'nombre': nombre, 'marca': marca, 'oficio': oficio,
                    'codigo_postal': codigo_postal, 'grupo_id': None, 'email': email, 'telefono': telefono,
                    'estado': estado_final, 'score': score, 'creado_en': datetime.now().isoformat(), 'actualizado_en': None
                }

            out = {'status': 'success', **aliado_row}
            if mensaje_lista_espera:
                out['mensaje_lista_espera'] = mensaje_lista_espera
                try:
                    db._procesar_competencias_pendientes(codigo_postal, oficio_stripped)
                except Exception as e:
                    logger.warning(
                        "Fallo al procesar competencias pendientes tras lista de espera",
                        extra={"aliado_codigo": codigo, "error": str(e)},
                        exc_info=True,
                    )
            return out
        except sqlite3.IntegrityError as e:
            logger.error(
                "Fallo de integridad al completar aliado pendiente",
                extra={"aliado_codigo": codigo, "error": str(e)},
                exc_info=True,
            )
            return {'status': 'error', 'message': f'Error de integridad: {e}'}
        except Exception as e:
            logger.error(
                "Fallo al completar aliado pendiente",
                extra={"aliado_codigo": codigo, "error": str(e)},
                exc_info=True,
            )
            return {'status': 'error', 'message': str(e)}
        finally:
            if conn:
                conn.close()

def crear_aliado_seed(db, codigo: str, nombre: str, marca: str = "",
                      oficio: str = "", codigo_postal: str = "",
                      email: str = "", telefono: str = "",
                      estado: str = "activo", score: int = 50) -> Dict[str, Any]:
    """
    Crea un aliado de *semilla* en la BD.

    Uso previsto:
    - Scripts de inicialización de datos (por ejemplo, aliados ALFA01/BETA02/GAMA03/DELTA04).
    - Permite códigos no numéricos (legacy o alfanuméricos) siempre que sean únicos.

    Importante:
    - Mantiene TODAS las validaciones de unicidad y formato de email/teléfono.
    - No se usa en el flujo normal de registro; sólo para seeds controlados.

    Args:
        codigo: Código único (puede ser alfanumérico).
        nombre: Nombre completo del aliado.
        marca: Marca personal o comercial.
        oficio: Oficio/profesión.
        codigo_postal: Código postal.
        email: Correo electrónico.
        telefono: Teléfono de contacto.
        estado: Estado del aliado (activo, inactivo, etc.).
        score: Score inicial.

    Returns:
        Dict con datos del aliado creado o error.
    """
    with db._lock:
        try:
            conn = db._connect()
            cursor = conn.cursor()

            # Verificar unicidad del código (independiente de su formato)
            if _repo.select_id_por_codigo(cursor, codigo) is not None:
                return {
                    'status': 'error',
                    'message': f'Código {codigo} ya existe'
                }

            # Reutilizar las mismas validaciones de email/teléfono que crear_aliado
            if _repo.select_id_por_email_ocupado(cursor, email) is not None:
                return {
                    'status': 'error',
                    'message': f'El email {email} ya está registrado'
                }

            if _repo.select_id_por_telefono_ocupado(cursor, telefono) is not None:
                return {
                    'status': 'error',
                    'message': f'El teléfono {telefono} ya está registrado'
                }

            if not nombre or len(nombre) < 3:
                return {
                    'status': 'error',
                    'message': 'El nombre es obligatorio y debe tener al menos 3 caracteres (error de validación backend)'
                }

            if not email or '@' not in email:
                return {
                    'status': 'error',
                    'message': 'El email es obligatorio y debe ser válido (error de validación backend)'
                }

            import re
            digitos_telefono = re.sub(r'\\D', '', telefono)
            if not telefono or len(digitos_telefono) < 7:
                return {
                    'status': 'error',
                    'message': 'El teléfono es obligatorio y debe tener al menos 7 dígitos (error de validación backend)'
                }

            aliado_id = _repo.insertar_seed(
                cursor, codigo, nombre, marca, oficio, codigo_postal, email, telefono, estado, score,
            )
            conn.commit()

            # Asignación automática de grupo (misma lógica que registro; seeds no rechazan por límite 5)
            grupo_id_final = None
            if codigo_postal and oficio and str(oficio).strip():
                grupo_asignar = db.buscar_grupo_sin_oficio(codigo_postal, oficio)
                if grupo_asignar:
                    _repo.update_grupo_id(cursor, grupo_asignar['id'], aliado_id)
                    grupo_id_final = grupo_asignar['id']
                elif db.contar_grupos_activos_por_cp(codigo_postal) == 0:
                    nuevo_grupo = db.crear_grupo_en_cp(codigo_postal)
                    if isinstance(nuevo_grupo, dict) and 'id' in nuevo_grupo:
                        _repo.update_grupo_id(cursor, nuevo_grupo['id'], aliado_id)
                        grupo_id_final = nuevo_grupo['id']
                if grupo_id_final is not None:
                    conn.commit()

            return {
                'status': 'success',
                'id': aliado_id,
                'codigo': codigo,
                'nombre': nombre,
                'marca': marca,
                'oficio': oficio,
                'codigo_postal': codigo_postal,
                'grupo_id': grupo_id_final,
                'email': email,
                'telefono': telefono,
                'estado': estado,
                'score': score,
                'creado_en': datetime.now().isoformat()
            }
        except sqlite3.IntegrityError as e:
            logger.error(
                "Fallo de integridad al crear aliado seed",
                extra={"aliado_codigo": codigo, "error": str(e)},
                exc_info=True,
            )
            return {'status': 'error', 'message': f'Error de integridad: {e}'}
        except Exception as e:
            logger.error(
                "Fallo al crear aliado seed",
                extra={"aliado_codigo": codigo, "error": str(e)},
                exc_info=True,
            )
            return {'status': 'error', 'message': str(e)}
        finally:
            conn.close()

def obtener_aliado_por_codigo(db, codigo: str) -> Optional[Dict[str, Any]]:
    """
    Obtiene datos de un aliado por su código
    
    Args:
        codigo: Código del aliado (str o int; se normaliza a string para búsqueda)
        
    Returns:
        Dict con datos del aliado o None si no existe
    """
    codigo_str = str(codigo or "").strip() if codigo is not None else ""
    if not codigo_str:
        return None
    with db._lock:
        try:
            conn = db._connect()
            conn.row_factory = sqlite3.Row
            cursor = conn.cursor()
            # Comparar como string para que 85776 y "85776" coincidan (codigo en BD suele ser TEXT)
            row = _repo.select_todo_por_codigo(cursor, codigo_str)
            
            if not row:
                return None

            item = dict(row)
            if (item.get('estado') or '').strip().lower() == 'eliminado':
                return None
            return item
            
        except Exception as e:
            logger.error(
                "Fallo al obtener aliado por código",
                extra={"aliado_codigo": codigo_str, "error": str(e)},
                exc_info=True,
            )
            return None
        finally:
            conn.close()

def obtener_aliado_por_id(db, aliado_id: int) -> Optional[Dict[str, Any]]:
    """Obtiene aliado por ID interno"""
    with db._lock:
        try:
            conn = db._connect()
            conn.row_factory = sqlite3.Row
            cursor = conn.cursor()
            
            row = _repo.select_todo_por_id(cursor, aliado_id)
            
            return dict(row) if row else None
            
        except Exception as e:
            logger.error(
                "Fallo al obtener aliado por ID",
                extra={"aliado_id": aliado_id, "error": str(e)},
                exc_info=True,
            )
            return None
        finally:
            conn.close()

def _oficios_equivalentes(db, actual: str, nuevo: str) -> bool:
    """True si ambos textos son el mismo oficio (exacto o sin acentos), como en el catálogo."""
    a = (actual or "").strip()
    b = (nuevo or "").strip()
    if a == b:
        return True
    if not a or not b:
        return False
    return db._normalizar_texto_catalogo(a) == db._normalizar_texto_catalogo(b)


def _rechazo_cambio_oficio(db, cursor, codigo: str, campos_update: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """Rechaza cambiar a un oficio del catálogo ya ocupado por otro activo del grupo.

    No bloquea si el oficio no cambia, ni al propio aliado. Durante una competencia
    puede haber dos activos del mismo oficio: eso no se toca aquí.
    No hay endpoint de aliado para apuntarse a la lista de suplentes (en_espera por
    CP y oficio); el mensaje solo informa de esa posibilidad.
    """
    if "oficio" not in campos_update:
        return None
    oficio_in = campos_update.get("oficio")
    oficio_stripped = str(oficio_in).strip() if oficio_in is not None else ""
    catalogo_oficial = {
        str(o).strip() for o in db.get_catalogo_oficios_ruana() if o and str(o).strip()
    }
    oficio_canonico = (
        db._resolver_en_conjunto_catalogo(oficio_stripped, catalogo_oficial)
        if oficio_stripped
        else None
    )
    actual_row = _repo.select_activacion_por_codigo(cursor, codigo)
    oficio_actual = str(actual_row[2] or "").strip() if actual_row else ""
    if not oficio_canonico:
        if oficio_stripped and _oficios_equivalentes(db, oficio_actual, oficio_stripped):
            campos_update["oficio"] = oficio_actual or oficio_stripped
            return None
        return {"status": "error", "message": "El oficio debe ser uno del catálogo."}

    campos_update["oficio"] = oficio_canonico
    if _oficios_equivalentes(db, oficio_actual, oficio_canonico):
        return None

    grupo_id = _repo.select_grupo_id_por_codigo(cursor, codigo)
    if not grupo_id:
        return None
    if grupo_service.plaza_ocupada_por_otro(
        db, cursor, int(grupo_id), oficio_canonico, codigo
    ):
        return {
            "status": "error",
            "message": (
                f"En tu grupo ya hay un {oficio_canonico} titular. "
                "Si quieres, te apuntamos a la lista de espera de ese oficio en tu zona."
            ),
        }
    return None


def actualizar_aliado(db, codigo: str, **kwargs) -> Dict[str, Any]:
    """
    Actualiza datos de un aliado
    
    Args:
        codigo: Código del aliado
        **kwargs: Campos a actualizar (nombre, oficio, estado, score, etc.)
        
    Returns:
        Dict con resultado de la operación
    """
    with db._lock:
        # Campos permitidos para actualizar (qr_paypal_path, bizum_num para notificaciones Apoyo RUANA)
        campos_permitidos = {
            'nombre', 'marca', 'oficio', 'codigo_postal', 'email',
            'telefono', 'descripcion_servicio',
            'qr_paypal_path', 'bizum_num', ALIADO_FOTO_PERFIL_COLUMN,
        }
        campos_update = {k: v for k, v in kwargs.items()
                       if k in campos_permitidos}
        if not campos_update:
            return {'status': 'error', 'message': 'No fields to update'}

        if 'codigo_postal' in campos_update:
            from core.services.codigo_postal import validar_codigo_postal_es
            cp_norm, cp_err = validar_codigo_postal_es(
                campos_update.get('codigo_postal'), obligatorio=True
            )
            if cp_err:
                return {'status': 'error', 'message': cp_err}
            campos_update['codigo_postal'] = cp_norm

        try:
            with db._connect() as conn:
                cursor = conn.cursor()
                rechazo = _rechazo_cambio_oficio(db, cursor, codigo, campos_update)
                if rechazo:
                    return rechazo
                # Obtener grupo_id anterior por si hay que revisar viabilidad
                grupo_id_prev = _repo.select_grupo_id_por_codigo(cursor, codigo)
                grupo_id_anterior = grupo_id_prev if grupo_id_prev else None

                rowcount = _repo.update_campos_por_codigo(cursor, campos_update, codigo)

                conn.commit()

                if rowcount == 0:
                    return {'status': 'error', 'message': f'Aliado {codigo} no encontrado'}

            # Si el aliado salió del grupo (estado inactivo o cambio de grupo), revisar viabilidad
            if grupo_id_anterior and ('estado' in campos_update or 'grupo_id' in campos_update):
                db.procesar_viabilidad_grupo(grupo_id_anterior)

            return {
                'status': 'success',
                'message': 'Aliado actualizado'
            }

        except Exception as e:
            logger.error(
                "Fallo al actualizar aliado",
                extra={"aliado_codigo": codigo, "error": str(e)},
                exc_info=True,
            )
            return {'status': 'error', 'message': str(e)}

def listar_aliados_en_pool(db) -> List[Dict[str, Any]]:
    """Aliados en pool = activos con exactamente 1 derrota en competencia (segunda oportunidad)."""
    with db._lock:
        try:
            conn = db._connect()
            conn.row_factory = sqlite3.Row
            cursor = conn.cursor()
            return [dict(row) for row in _repo.listar_en_pool(cursor)]
        except Exception as e:
            logger.error(
                "Fallo al listar aliados en pool",
                extra={"error": str(e)},
                exc_info=True,
            )
            return []
        finally:
            conn.close()

def contar_aliados_panel(db) -> Dict[str, int]:
    """Mismos aliados que lista el panel, contados sin la SQL pesada de listar_admin.

    La usa el resumen (`total_users` / `active_users`) y `/api/stats`
    (`total_aliados` / `aliados_activos`) para que las dos pantallas no
    diverjan. No incluye sistema, pendiente_completar, eliminado, expulsado
    ni suspendido_temporal. Un COUNT(*) sin filtro sí los incluiría.
    """
    with db._lock:
        conn = None
        try:
            conn = db._connect()
            cursor = conn.cursor()
            total, activos = _repo.contar_visibles_panel(cursor)
            return {"total": total, "activos": activos}
        except Exception as e:
            logger.error(
                "Fallo al contar aliados del panel",
                extra={"error": str(e)},
                exc_info=True,
            )
            return {"total": 0, "activos": 0}
        finally:
            if conn is not None:
                try:
                    conn.close()
                except Exception:
                    pass


def listar_aliados(db, filtro_postal: str = None) -> List[Dict[str, Any]]:
    """
    Lista todos los aliados, opcionalmente filtrados por código postal
    
    Args:
        filtro_postal: Código postal para filtrar (opcional)
        
    Returns:
        Lista de aliados
    """
    # El backfill de linaje es un job de reparación (cron / login admin), no el GET.
    with db._lock:
        try:
            conn = db._connect()
            conn.row_factory = sqlite3.Row
            cursor = conn.cursor()
            col_retador = db._columna_retador_competencia(cursor)
            rows = _repo.listar_admin(cursor, col_retador, filtro_postal)

            aliados: List[Dict[str, Any]] = []
            for row in rows:
                item = dict(row)

                # Zona legible para el panel (usa código postal por ahora)
                item['zona'] = item.get('codigo_postal') or ''

                # Linaje (padre / hijos) para Control de Aliados
                invitado_por = (item.get('invitado_por_codigo') or item.get('invitado_por_codigo_join') or '').strip()
                item['invitado_por_codigo'] = invitado_por or None
                item['invitado_por_nombre'] = (item.get('invitado_por_nombre') or '').strip()
                origen = (item.get('invitado_origen') or '').strip()
                item['invitado_origen'] = origen
                item['invitado_origen_label'] = db.etiqueta_origen_referido(origen)
                try:
                    item['hijos_directos_count'] = int(item.get('hijos_directos_count') or 0)
                except (TypeError, ValueError):
                    item['hijos_directos_count'] = 0

                # Score de referencia para el panel (evaluación > aliado.score)
                # Score de referencia para el panel: el de RUANA (`aliados.score`),
                # que es el que gobierna estado, bandas y competencia
                # (`score_service.score_a_estado`). El motor de evaluación guarda su
                # propia puntuación en `eval_score`, otra escala: mezclarla hacía que
                # un aliado con score 48 apareciera con 333 y como ÉLITE en el panel,
                # mientras el KPI de riesgo lo contaba como 1.
                try:
                    score_panel = float(item.get('score') or 0)
                except (TypeError, ValueError):
                    score_panel = 0.0
                item['score_panel'] = score_panel

                # Estado de panel: prioriza estado real de BD (activo / pendiente_validacion / en_espera).
                # Estado de panel: manda el estado real de BD (activo / pendiente_validacion
                # / en_espera). Para un aliado activo, la banda sale del score de RUANA,
                # el mismo que usa el KPI de riesgo y la ficha del aliado.
                # pendiente_completar no se lista (placeholders de invitación se excluyen arriba).
                estado_bd = (item.get('estado') or 'activo').strip().lower()
                estado_panel = 'activos'
                if estado_bd == 'pendiente_validacion':
                    estado_panel = 'pendientes'
                elif estado_bd == 'en_espera':
                    estado_panel = 'suplentes_espera'
                elif estado_bd in ('expulsado', 'suspendido_temporal', 'rechazado'):
                    estado_panel = estado_bd
                else:
                    if 15 <= score_panel < 50:
                        estado_panel = 'observacion'
                    elif score_panel < 15:
                        estado_panel = 'riesgo'
                    else:
                        estado_panel = 'activos'

                item['estado_panel'] = estado_panel

                # Retador activo: en competencia como retador; alias es_suplente_activo para compat
                item['es_retador_activo'] = bool(item.get('es_retador_activo'))
                item['es_suplente_activo'] = item['es_retador_activo']  # alias compatibilidad
                # Titular en competencia: 1 si es el aliado original en competencia
                item['es_titular_en_competencia'] = bool(item.get('es_titular_en_competencia'))

                aliados.append(item)

            return aliados
            
        except Exception as e:
            logger.error(
                "Fallo al listar aliados",
                extra={"error": str(e)},
                exc_info=True,
            )
            return []
        finally:
            conn.close()

def listar_aliados_directorio_grupo(db, codigo_aliado: str) -> List[Dict[str, Any]]:
    """
    Lista profesionales activos de la misma ciudad y provincia, aunque pertenezcan
    a distintos grupos territoriales. Si el grupo no tiene ciudad completa,
    conserva el filtro territorial por grupo y código postal.
    Excluye al propio aliado. Solo activos / pendiente_validacion.
    """
    codigo_busqueda = (codigo_aliado or '').strip()
    aliado = db.obtener_aliado_por_codigo(codigo_busqueda)
    if not aliado:
        return []
    grupo_id = aliado.get('grupo_id')
    codigo_postal = (aliado.get('codigo_postal') or '').strip()
    codigo_excluir = (aliado.get('codigo') or codigo_busqueda or '').strip()

    with db._lock:
        try:
            conn = db._connect()
            conn.row_factory = sqlite3.Row
            cursor = conn.cursor()
            estados_ok = ('activo', 'pendiente_validacion')
            select_cols = (
                f"a.id, a.codigo, a.nombre, a.marca, a.oficio, a.codigo_postal, a.grupo_id, "
                f"a.estado, a.score, a.descripcion_servicio, a.{ALIADO_FOTO_PERFIL_COLUMN}, a.creado_en"
            )

            if grupo_service._modo_provincial():
                # El CP del aliado, no el del grupo legado, determina su provincia.
                prefijo = codigo_postal[:2]
                if len(codigo_postal) != 5 or not codigo_postal.isdigit() or not 1 <= int(prefijo) <= 52:
                    return []
                cursor.execute(
                    f"SELECT {select_cols} FROM aliados a "
                    "WHERE SUBSTR(TRIM(a.codigo_postal), 1, 2) = ? "
                    "AND a.codigo != ? AND a.estado IN (?, ?) "
                    "ORDER BY a.nombre, a.id",
                    (prefijo, codigo_excluir, *estados_ok),
                )
                rows = cursor.fetchall()
            else:
                cp_filtro = codigo_postal
                ciudad_filtro = provincia_filtro = ''
                if grupo_id is not None:
                    grupo_ubicacion = _repo.select_ciudad_provincia_grupo(cursor, grupo_id)
                    if grupo_ubicacion:
                        ciudad_filtro = (grupo_ubicacion[0] or '').strip()
                        provincia_filtro = (grupo_ubicacion[1] or '').strip()
                    cp_grupo = _repo.select_codigo_postal_grupo(cursor, grupo_id)
                    if cp_grupo and str(cp_grupo).strip() and str(cp_grupo).strip() != '__MADRE__':
                        cp_filtro = str(cp_grupo).strip()
    
                if grupo_id is not None and ciudad_filtro and provincia_filtro:
                    rows = _repo.listar_directorio_ciudad(
                        cursor, select_cols, codigo_excluir, ciudad_filtro, provincia_filtro, estados_ok,
                    )
                elif grupo_id is not None and cp_filtro:
                    rows = _repo.listar_directorio_grupo_con_cp(
                        cursor, select_cols, codigo_excluir, grupo_id, cp_filtro, estados_ok,
                    )
                elif grupo_id is not None:
                    rows = _repo.listar_directorio_solo_grupo(
                        cursor, grupo_id, codigo_excluir, estados_ok,
                    )
                elif cp_filtro:
                    rows = _repo.listar_directorio_por_cp(
                        cursor, cp_filtro, codigo_excluir, estados_ok,
                    )
                else:
                    return []
            result = []
            for row in rows:
                item = dict(row)
                item['zona'] = item.get('codigo_postal') or ''
                item['estado_ruana'] = db.score_a_estado(item.get('score'))
                nombre = (item.get('nombre') or '').strip()
                oficio = (item.get('oficio') or '').strip()
                estado = (item.get('estado') or '').strip()
                item['perfil_incompleto'] = (
                    estado == 'pendiente_completar'
                    or nombre.startswith('Nuevo Aliado -')
                    or not nombre
                    or oficio.lower() == 'pendiente'
                    or not oficio
                )
                result.append(item)
            return result
        except Exception as e:
            logger.error(
                "Fallo al listar directorio de grupo",
                extra={"aliado_codigo": codigo_aliado, "error": str(e)},
                exc_info=True,
            )
            return []
        finally:
            conn.close()

def listar_aliados_pendiente_validacion(db) -> List[Dict[str, Any]]:
    """Lista aliados con estado pendiente_validacion (oficio fuera de catálogo, requieren activación manual)."""
    with db._lock:
        try:
            conn = db._connect()
            conn.row_factory = sqlite3.Row
            cursor = conn.cursor()
            rows = _repo.listar_pendiente_validacion(cursor)
            return [dict(r) for r in rows] if rows else []
        except Exception as e:
            logger.error(
                "Fallo al listar aliados pendientes de validación",
                extra={"error": str(e)},
                exc_info=True,
            )
            return []
        finally:
            conn.close()

def _activar_aliado_pendiente_interno(db, cursor, aliado: Dict[str, Any]) -> Dict[str, Any]:
    """Activa pendiente_validacion y asigna grupo (priorizando el del invitador)."""
    codigo = (aliado.get('codigo') or '').strip()
    aliado_id = aliado.get('id')
    if not codigo or aliado_id is None:
        return {'status': 'error', 'message': 'Aliado no válido'}

    grupo_id = db._obtener_grupo_activacion_pendiente(cursor, aliado)
    if grupo_id:
        rowcount = _repo.update_activar_con_grupo(cursor, grupo_id, int(aliado_id))
    else:
        rowcount = _repo.update_activar_sin_grupo(cursor, int(aliado_id))

    if rowcount == 0:
        return {
            'status': 'error',
            'message': f'Aliado {codigo} no encontrado o no está pendiente de validación',
        }

    if grupo_id:
        grupo_nombre = _repo.select_nombre_grupo(cursor, grupo_id) or f'#{grupo_id}'
        return {
            'status': 'success',
            'message': f'Aliado {codigo} activado e incorporado al grupo {grupo_nombre}',
            'grupo_id': grupo_id,
        }

    return {
        'status': 'success',
        'message': (
            f'Aliado {codigo} activado correctamente. '
            'No había plaza disponible en ningún grupo del CP.'
        ),
        'grupo_id': None,
    }

def _activar_aliado_por_id_tx(db, aliado_id: int) -> Dict[str, Any]:
    """Activa aliado por ID numérico (pendiente_validacion → activo) y asigna grupo."""
    with db._lock:
        try:
            conn = db._connect()
            conn.row_factory = sqlite3.Row
            cursor = conn.cursor()
            row = _repo.select_activacion_por_id(cursor, int(aliado_id))
            if not row:
                return {'status': 'error', 'message': f'Aliado con ID {aliado_id} no encontrado'}
            if (row['estado'] or '').strip().lower() != 'pendiente_validacion':
                return {
                    'status': 'error',
                    'message': f'Aliado con ID {aliado_id} no está pendiente de validación',
                }
            result = db._activar_aliado_pendiente_interno(cursor, dict(row))
            conn.commit()
            return result
        except Exception as e:
            logger.error(
                "Fallo al activar aliado pendiente por ID",
                extra={"aliado_id": aliado_id, "error": str(e)},
                exc_info=True,
            )
            return {'status': 'error', 'message': str(e)}
        finally:
            conn.close()

def _activar_aliado_pendiente_tx(db, codigo: str) -> Dict[str, Any]:
    """Cambia pendiente_validacion → activo y asigna grupo del invitador si hay plaza."""
    with db._lock:
        try:
            conn = db._connect()
            conn.row_factory = sqlite3.Row
            cursor = conn.cursor()
            row = _repo.select_activacion_por_codigo(cursor, codigo.strip())
            if not row:
                return {'status': 'error', 'message': f'Aliado {codigo} no encontrado'}
            if (row['estado'] or '').strip().lower() != 'pendiente_validacion':
                return {
                    'status': 'error',
                    'message': f'Aliado {codigo} no está pendiente de validación',
                }
            result = db._activar_aliado_pendiente_interno(cursor, dict(row))
            conn.commit()
            return result
        except Exception as e:
            logger.error(
                "Fallo al activar aliado pendiente",
                extra={"aliado_codigo": codigo, "error": str(e)},
                exc_info=True,
            )
            return {'status': 'error', 'message': str(e)}
        finally:
            conn.close()

def pausar_aliado(db, codigo_aliado: str, razon: Optional[str] = None, admin_codigo: Optional[str] = None) -> Dict[str, Any]:
    """
    Pausa manualmente un aliado (lo saca temporalmente del pool).
    Implementación: marca estado = 'suspendido_temporal' en la tabla aliados.
    """
    with db._lock:
        try:
            conn = db._connect()
            cursor = conn.cursor()

            row = _repo.select_id_estado_por_codigo(cursor, codigo_aliado)
            if not row:
                return {'status': 'error', 'message': f'Aliado {codigo_aliado} no encontrado'}

            # Si ya está expulsado, no tiene sentido pausar
            estado_actual = row[1]
            if estado_actual == 'expulsado':
                return {
                    'status': 'error',
                    'message': f'Aliado {codigo_aliado} ya está expulsado y no se puede pausar'
                }

            _repo.update_suspendido_temporal(cursor, codigo_aliado)

            # Opcional: registrar en histórico de evaluaciones si existe alguna
            if razon:
                try:
                    _repo.insertar_historico_pausa(cursor, razon, codigo_aliado)
                except Exception as e:
                    logger.warning(
                        "Fallo al registrar histórico de pausa de aliado",
                        extra={"aliado_codigo": codigo_aliado, "error": str(e)},
                        exc_info=True,
                    )

            # Registrar evento de sistema dentro de la misma transacción
            try:
                db._insert_evento_sistema(
                    cursor,
                    tipo="aliado_pausado",
                    descripcion=f"Aliado {codigo_aliado} pausado manualmente",
                    actor_tipo="admin",
                    actor_codigo=admin_codigo,
                    metadata={"codigo_aliado": codigo_aliado, "razon": razon},
                )
            except Exception as e:
                logger.warning(
                    "Fallo al registrar evento de pausa de aliado",
                    extra={"aliado_codigo": codigo_aliado, "admin_codigo": admin_codigo, "error": str(e)},
                    exc_info=True,
                )

            conn.commit()

            return {
                'status': 'success',
                'codigo_aliado': codigo_aliado,
                'nuevo_estado': 'suspendido_temporal',
            }
        except Exception as e:
            logger.error(
                "Fallo al pausar aliado",
                extra={"aliado_codigo": codigo_aliado, "admin_codigo": admin_codigo, "error": str(e)},
                exc_info=True,
            )
            return {'status': 'error', 'message': str(e)}
        finally:
            try:
                conn.close()
            except Exception:
                pass

def listar_aliados_eliminados(db, limite: int = 200) -> List[Dict[str, Any]]:
    """Lista el archivo de aliados eliminados definitivamente (solo registro de auditoría)."""
    with db._lock:
        try:
            conn = db._connect()
            conn.row_factory = sqlite3.Row
            cursor = conn.cursor()
            rows = _repo.listar_eliminados(cursor, limite)
            return [dict(r) for r in rows] if rows else []
        except Exception as e:
            logger.error(
                "Fallo al listar aliados eliminados",
                extra={"error": str(e)},
                exc_info=True,
            )
            return []
        finally:
            try:
                conn.close()
            except Exception:
                pass

def eliminar_perfil_aliado_admin(db,
    codigo_aliado: str,
    motivo: Optional[str] = None,
    admin_codigo: Optional[str] = None,
) -> Dict[str, Any]:
    """
    Elimina el perfil de un aliado de forma definitiva desde el panel admin.
    Purga todos los datos relacionados, libera email/teléfono/código y archiva
    un único registro en aliados_eliminados para auditoría.
    """
    codigo = (codigo_aliado or '').strip()
    if not codigo:
        return {'status': 'error', 'message': 'Código de aliado obligatorio'}

    with db._lock:
        try:
            conn = db._connect()
            cursor = conn.cursor()
            row = _repo.select_para_eliminar(cursor, codigo)
            if not row:
                return {'status': 'error', 'message': f'Aliado {codigo} no encontrado'}

            aliado_id = row[0]
            estado_actual = (row[1] or '').strip().lower()
            nombre = row[2] or ''
            marca = row[3] or ''
            oficio = row[4] or ''
            codigo_postal = row[5] or ''
            email = row[6] or ''
            telefono = row[7] or ''

            if estado_actual == 'sistema':
                return {'status': 'error', 'message': 'No se puede eliminar un aliado del sistema'}

            motivo_txt = (motivo or '').strip() or 'Eliminado desde panel de administración'

            db._purga_datos_aliado_completa(cursor, codigo, aliado_id)

            _repo.insertar_eliminado(
                cursor,
                codigo, nombre, marca, oficio, codigo_postal, email, telefono,
                estado_actual, motivo_txt, admin_codigo,
            )

            if _repo.soft_delete_por_codigo(cursor, codigo, nombre) <= 0:
                return {'status': 'error', 'message': f'No se pudo eliminar el perfil de {codigo}'}

            try:
                db._insert_evento_sistema(
                    cursor,
                    tipo="aliado_perfil_eliminado",
                    descripcion=f"Perfil de aliado {codigo} ({nombre}) eliminado definitivamente por admin",
                    actor_tipo="admin",
                    actor_codigo=admin_codigo,
                    metadata={
                        "codigo_aliado": codigo,
                        "estado_anterior": estado_actual,
                        "accion": "eliminado",
                        "motivo": motivo_txt,
                    },
                )
            except Exception as e:
                logger.warning(
                    "Fallo al registrar evento de perfil de aliado eliminado",
                    extra={"aliado_codigo": codigo, "admin_codigo": admin_codigo, "error": str(e)},
                    exc_info=True,
                )

            conn.commit()
            return {
                'status': 'success',
                'message': f'Perfil de {codigo} eliminado definitivamente',
                'codigo_aliado': codigo,
                'accion': 'eliminado',
                'nuevo_estado': 'eliminado',
            }
        except Exception as e:
            logger.error(
                "Fallo al eliminar perfil de aliado (admin)",
                extra={"aliado_codigo": codigo, "admin_codigo": admin_codigo, "error": str(e)},
                exc_info=True,
            )
            try:
                conn.rollback()
            except Exception:
                pass
            return {'status': 'error', 'message': str(e)}
        finally:
            try:
                conn.close()
            except Exception:
                pass

def listar_aliados_en_espera(db) -> List[Dict[str, Any]]:
    """Lista aliados con estado en_espera (Suplentes). Para panel admin."""
    with db._lock:
        try:
            conn = db._connect()
            conn.row_factory = sqlite3.Row
            cursor = conn.cursor()
            return [dict(row) for row in _repo.listar_en_espera(cursor)]
        except Exception as e:
            logger.error(
                "Fallo al listar aliados en espera",
                extra={"error": str(e)},
                exc_info=True,
            )
            return []
        finally:
            conn.close()

def _incorporar_aliado_espera_tx(db, codigo: str, grupo_id: Optional[int] = None,
                              admin_codigo: Optional[str] = None) -> Dict[str, Any]:
    """Incorpora un aliado en_espera a un grupo: estado → activo, asigna grupo."""
    codigo = (codigo or '').strip()
    if not codigo:
        return {'status': 'error', 'message': 'Código obligatorio'}
    with db._lock:
        conn = None
        try:
            conn = db._connect()
            conn.row_factory = sqlite3.Row
            cursor = conn.cursor()
            row = _repo.select_espera_por_codigo(cursor, codigo)
            if not row:
                return {'status': 'error', 'message': 'Aliado no encontrado'}
            aliado = dict(row)
            if aliado['estado'] != 'en_espera':
                return {'status': 'error', 'message': 'El aliado no está en lista de espera'}
            aliado_id = aliado['id']
            oficio = (aliado.get('oficio') or '').strip()
            codigo_postal = (aliado.get('codigo_postal') or '').strip()
            grupo_asignado = None
            if grupo_id:
                g = _repo.select_grupo_activo_por_id(cursor, grupo_id)
                if not g:
                    return {'status': 'error', 'message': 'Grupo no encontrado o no activo'}
                if oficio and db._grupo_tiene_oficio(cursor, grupo_id, oficio):
                    return {'status': 'error', 'message': f'El grupo ya tiene un aliado con oficio {oficio}'}
                grupo_asignado = grupo_id
            elif oficio and codigo_postal:
                g_pref, estado_asig, _ = grupo_service.resolver_asignacion_registro(
                    db, cursor, codigo_postal, oficio, None
                )
                if g_pref:
                    grupo_asignado = g_pref
                else:
                    g = db.buscar_grupo_sin_oficio(codigo_postal, oficio)
                    if g:
                        grupo_asignado = g['id']
                    elif db.contar_grupos_activos_por_cp(codigo_postal) == 0:
                        ubic = territorio_service.resolver_ciudad(db, codigo_postal)
                        nuevo = db.crear_grupo_en_cp(
                            codigo_postal,
                            (ubic or {}).get("ciudad") or "",
                            (ubic or {}).get("provincia") or "",
                        )
                        if isinstance(nuevo, dict) and nuevo.get('id'):
                            grupo_asignado = nuevo['id']
            if grupo_asignado is None:
                return {'status': 'error', 'message': 'No hay plaza disponible. Especifica grupo_id o espera a que se libere una plaza.'}
            _repo.update_incorporar_espera(cursor, grupo_asignado, aliado_id)
            conn.commit()
            try:
                db.registrar_evento_sistema(
                    'incorporar_espera',
                    f'Aliado {codigo} incorporado desde lista de espera al grupo {grupo_asignado}',
                    actor_tipo='admin',
                    actor_codigo=admin_codigo,
                    metadata={'codigo': codigo, 'grupo_id': grupo_asignado},
                )
            except Exception as e:
                logger.warning(
                    "Fallo al registrar evento al incorporar aliado en espera",
                    extra={"aliado_codigo": codigo, "admin_codigo": admin_codigo, "error": str(e)},
                    exc_info=True,
                )
            try:
                aliado_row = db.obtener_aliado_por_codigo(codigo)
                if aliado_row:
                    cp = (aliado_row.get('codigo_postal') or '').strip()
                    of = (aliado_row.get('oficio') or '').strip()
                    if cp and of:
                        db._procesar_competencias_pendientes(cp, of)
            except Exception as e:
                logger.warning(
                    "Fallo al procesar competencias pendientes al incorporar aliado en espera",
                    extra={"aliado_codigo": codigo, "error": str(e)},
                    exc_info=True,
                )
            return {'status': 'success', 'message': 'Aliado incorporado correctamente', 'grupo_id': grupo_asignado}
        except Exception as e:
            logger.error(
                "Fallo al incorporar aliado en espera",
                extra={"aliado_codigo": codigo, "admin_codigo": admin_codigo, "error": str(e)},
                exc_info=True,
            )
            return {'status': 'error', 'message': str(e)}
        finally:
            if conn:
                conn.close()
# --- Extraído de DBManager (aliado) ---

def codigo_existe(db, codigo: str) -> bool:
    """Verifica si un código ya existe como aliado."""
    with db._lock:
        conn = None
        try:
            conn = db._connect()
            cursor = conn.cursor()
            return _repo.existe_codigo(cursor, codigo)
        except Exception as e:
            logger.error(
                "Fallo al verificar si existe el código de aliado",
                extra={"aliado_codigo": codigo, "error": str(e)},
                exc_info=True,
            )
            return False
        finally:
            if conn:
                conn.close()

def codigo_disponible_para_asignar(db, codigo: str) -> bool:
    """True si el código no choca con aliados ni con invitaciones existentes."""
    codigo = (codigo or '').strip()
    if not codigo:
        return False
    return (not db.codigo_existe(codigo)) and (not db.invitacion_codigo_existe(codigo))

def registrar_acceso_login(db,
    codigo_aliado: str,
    dia: Optional[str] = None,
) -> Dict[str, Any]:
    """
    Registra un día de login (máx. 1 fila/día) y evalúa Regla 8.
    Antes de insertar el acceso de hoy aplica Penalización 6 (semanas sin entrar).
    Solo debe llamarse desde POST /api/aliado/login.
    """
    codigo_aliado = (codigo_aliado or '').strip()
    if not codigo_aliado:
        return {'status': 'error', 'message': 'Código obligatorio'}
    dia_val = (dia or '').strip() or db._dia_hoy_servidor()
    if len(dia_val) != 10 or dia_val[4] != '-' or dia_val[7] != '-':
        return {'status': 'error', 'message': 'Día inválido'}

    # Penalización 6 ANTES de registrar el acceso de hoy (si no, MAX(dia)=hoy y no penaliza)
    try:
        db.aplicar_penalizacion_sin_acceso_semanal(codigo_aliado, dia_ref=dia_val)
    except Exception as e:
        logger.error(
            "Fallo al aplicar penalización por semanas sin acceso",
            extra={"aliado_codigo": codigo_aliado, "error": str(e)},
            exc_info=True,
        )

    with db._lock:
        conn = None
        try:
            conn = db._connect()
            cursor = conn.cursor()
            if not _repo.existe_codigo_limit(cursor, codigo_aliado):
                return {'status': 'error', 'message': 'Aliado no encontrado'}
            _repo.insertar_acceso_dia(cursor, codigo_aliado, dia_val)
            conn.commit()
        except Exception as e:
            logger.error(
                "Fallo al registrar acceso de login",
                extra={"aliado_codigo": codigo_aliado, "error": str(e)},
                exc_info=True,
            )
            return {'status': 'error', 'message': str(e)}
        finally:
            if conn is not None:
                try:
                    conn.close()
                except Exception:
                    pass

    aplicado = False
    motivo = None
    try:
        hito = db.evaluar_regla8_racha_7dias(codigo_aliado, dia_fin=dia_val)
        if hito:
            db.aplicar_cambio_score(hito[0], hito[1], hito[2])
            aplicado = True
            motivo = hito[2]
    except Exception as e:
        logger.error(
            "Fallo al aplicar cambio de score de Regla 8",
            extra={"aliado_codigo": codigo_aliado, "error": str(e)},
            exc_info=True,
        )
    return {
        'status': 'success',
        'codigo': codigo_aliado,
        'dia': dia_val,
        'regla8_aplicada': aplicado,
        'motivo': motivo,
    }


def rechazar_aliado_pendiente(db, codigo: str) -> Dict[str, Any]:
    """Rechaza un aliado en pendiente_validacion: estado pasa a rechazado. No podrá entrar al panel."""
    codigo = (codigo or '').strip()
    with db._lock:
        try:
            conn = db._connect()
            cursor = conn.cursor()
            cursor.execute(
                f"""
                UPDATE aliados
                SET estado = 'rechazado',
                    email = ?,
                    telefono = ?,
                    qr_paypal_path = NULL,
                    bizum_num = NULL,
                    {ALIADO_FOTO_PERFIL_COLUMN} = NULL,
                    actualizado_en = CURRENT_TIMESTAMP
                WHERE codigo = ? AND estado = 'pendiente_validacion'
                """,
                (
                    _email_liberado_aliado(codigo),
                    _telefono_liberado_aliado(codigo),
                    codigo,
                ),
            )
            conn.commit()
            if cursor.rowcount > 0:
                return {'status': 'success', 'message': f'Aliado {codigo} rechazado. No podrá acceder al panel.'}
            return {'status': 'error', 'message': f'Aliado {codigo} no encontrado o no está pendiente de validación'}
        except Exception as e:
            logger.error(
                "Fallo al rechazar aliado pendiente",
                extra={"aliado_codigo": codigo, "error": str(e)},
                exc_info=True,
            )
            return {'status': 'error', 'message': str(e)}
        finally:
            conn.close()


LEGAL_DOCUMENT_VERSION = "v1-2026-09"
_CAMPOS_PERFIL_EXCLUIDOS_EXPORT = frozenset({"pin_hash"})
_ESTADOS_SOLICITUD_BAJA = frozenset({"pendiente", "en_revision", "completada", "rechazada"})
_VALORES_AFIRMATIVOS = frozenset({"true", "1", "on", "yes", "si", "sí"})


def _row_as_dict(row: Any) -> Optional[Dict[str, Any]]:
    if row is None:
        return None
    if isinstance(row, dict):
        return dict(row)
    if hasattr(row, "keys"):
        return {k: row[k] for k in row.keys()}
    return None


def _rows_as_dicts(rows: Optional[List[Any]]) -> List[Dict[str, Any]]:
    out: List[Dict[str, Any]] = []
    for row in rows or []:
        item = _row_as_dict(row)
        if item is not None:
            out.append(item)
    return out


def _valor_afirmativo(val: Any) -> bool:
    """Misma verdad que el checkbox de consentimiento: True, 1 o string afirmativo."""
    if val is True:
        return True
    if val == 1:
        return True
    if isinstance(val, str) and val.strip().lower() in _VALORES_AFIRMATIVOS:
        return True
    return False


def consentimiento_registro_aceptado(data: Optional[Dict[str, Any]]) -> bool:
    """True solo si el aliado marcó explícitamente el checkbox (nunca premarcado)."""
    if not isinstance(data, dict):
        return False
    val = data.get("acepta_privacidad_y_terminos", data.get("acepta_terminos"))
    return _valor_afirmativo(val)


def declara_mayoria_edad_aceptada(data: Optional[Dict[str, Any]]) -> bool:
    """True solo si el aliado declaró ser mayor de 18 años (nunca premarcado)."""
    if not isinstance(data, dict):
        return False
    return _valor_afirmativo(data.get("declara_mayoria_edad"))


def registrar_consentimiento_aliado(
    db,
    codigo_aliado: str,
    version_documento: Optional[str] = None,
) -> Dict[str, Any]:
    codigo = (codigo_aliado or "").strip()
    version = (version_documento or LEGAL_DOCUMENT_VERSION).strip() or LEGAL_DOCUMENT_VERSION
    if not codigo:
        return {"status": "error", "message": "Código de aliado obligatorio"}
    with db._lock:
        conn = None
        try:
            conn = db._connect()
            cursor = conn.cursor()
            _repo.insertar_consentimiento(cursor, codigo, version)
            conn.commit()
            row = _repo.select_ultimo_consentimiento(cursor, codigo)
            item = _row_as_dict(row) or {
                "codigo_aliado": codigo,
                "version_documento": version,
            }
            return {"status": "success", "consentimiento": item}
        except Exception as e:
            logger.error(
                "Fallo al registrar consentimiento de aliado",
                extra={"aliado_codigo": codigo, "error": str(e)},
                exc_info=True,
            )
            return {"status": "error", "message": str(e)}
        finally:
            if conn is not None:
                conn.close()


def deshacer_alta_sin_consentimiento(db, codigo_aliado: str) -> None:
    """Borra el aliado recién creado si no se pudo registrar el consentimiento."""
    codigo = (codigo_aliado or "").strip()
    if not codigo:
        return
    with db._lock:
        conn = None
        try:
            conn = db._connect()
            cursor = conn.cursor()
            try:
                cursor.execute(
                    "DELETE FROM consentimientos_aliado WHERE codigo_aliado = ?",
                    (codigo,),
                )
            except Exception:
                pass
            _repo.delete_por_codigo(cursor, codigo)
            conn.commit()
        except Exception as e:
            logger.error(
                "Fallo al deshacer el alta sin consentimiento",
                extra={"aliado_codigo": codigo, "error": str(e)},
                exc_info=True,
            )
            if conn is not None:
                try:
                    conn.rollback()
                except Exception:
                    pass
            raise
        finally:
            if conn is not None:
                conn.close()


def exportar_datos_aliado(db, codigo_aliado: str) -> Dict[str, Any]:
    codigo = (codigo_aliado or "").strip()
    if not codigo:
        return {"status": "error", "message": "Código de aliado obligatorio"}
    with db._lock:
        conn = None
        try:
            conn = db._connect()
            conn.row_factory = sqlite3.Row
            cursor = conn.cursor()
            perfil_row = _repo.select_todo_por_codigo(cursor, codigo)
            perfil = _row_as_dict(perfil_row)
            if not perfil:
                return {"status": "error", "message": f"Aliado {codigo} no encontrado"}
            for campo in _CAMPOS_PERFIL_EXCLUIDOS_EXPORT:
                perfil.pop(campo, None)
            perfil["catalogo_servicios"] = _rows_as_dicts(_repo.select_catalogo_export(cursor, codigo))
            perfil["consentimientos"] = _rows_as_dicts(_repo.select_consentimientos_por_codigo(cursor, codigo))
            encargos = _rows_as_dicts(_repo.select_encargos_export(cursor, codigo))
            mensajes = {
                "chat": _rows_as_dicts(_repo.select_mensajes_chat_export(cursor, codigo)),
                "negociacion": _rows_as_dicts(_repo.select_mensajes_negociacion_export(cursor, codigo)),
                "soporte": _rows_as_dicts(_repo.select_mensajes_soporte_export(cursor, codigo)),
            }
            return {
                "status": "success",
                "datos": {
                    "exportado_en": datetime.now(timezone.utc).isoformat(),
                    "version_documento": LEGAL_DOCUMENT_VERSION,
                    "perfil": perfil,
                    "encargos": encargos,
                    "mensajes": mensajes,
                },
            }
        except Exception as e:
            logger.error(
                "Fallo al exportar datos de aliado",
                extra={"aliado_codigo": codigo, "error": str(e)},
                exc_info=True,
            )
            return {"status": "error", "message": str(e)}
        finally:
            if conn is not None:
                conn.close()


def crear_solicitud_baja_aliado(
    db,
    codigo_aliado: str,
    motivo: Optional[str] = None,
) -> Dict[str, Any]:
    codigo = (codigo_aliado or "").strip()
    if not codigo:
        return {"status": "error", "message": "Código de aliado obligatorio"}
    motivo_txt = (motivo or "").strip() or None
    with db._lock:
        conn = None
        try:
            conn = db._connect()
            conn.row_factory = sqlite3.Row
            cursor = conn.cursor()
            if _repo.select_todo_por_codigo(cursor, codigo) is None:
                return {"status": "error", "message": f"Aliado {codigo} no encontrado"}
            existente = _row_as_dict(_repo.select_solicitud_baja_pendiente(cursor, codigo))
            if existente:
                return {
                    "status": "success",
                    "ya_existia": True,
                    "solicitud": existente,
                    "message": "Ya hay una solicitud de baja pendiente de gestión por un administrador.",
                }
            _repo.insertar_solicitud_baja(cursor, codigo, motivo_txt)
            conn.commit()
            creada = _row_as_dict(_repo.select_solicitud_baja_pendiente(cursor, codigo))
            return {
                "status": "success",
                "ya_existia": False,
                "solicitud": creada,
                "message": "Solicitud de baja registrada. Un administrador la revisará; la cuenta no se borra de inmediato.",
            }
        except Exception as e:
            logger.error(
                "Fallo al crear solicitud de baja de aliado",
                extra={"aliado_codigo": codigo, "error": str(e)},
                exc_info=True,
            )
            return {"status": "error", "message": str(e)}
        finally:
            if conn is not None:
                conn.close()


def listar_solicitudes_baja_aliado(db, limite: int = 200) -> List[Dict[str, Any]]:
    with db._lock:
        conn = None
        try:
            conn = db._connect()
            conn.row_factory = sqlite3.Row
            cursor = conn.cursor()
            return _rows_as_dicts(_repo.listar_solicitudes_baja(cursor, limite))
        except Exception as e:
            logger.error(
                "Fallo al listar solicitudes de baja de aliado",
                extra={"error": str(e)},
                exc_info=True,
            )
            return []
        finally:
            if conn is not None:
                conn.close()


def resolver_solicitud_baja_aliado(
    db,
    solicitud_id: int,
    estado: str,
    admin_codigo: Optional[str] = None,
    notas_admin: Optional[str] = None,
) -> Dict[str, Any]:
    estado_norm = (estado or "").strip().lower()
    if estado_norm not in _ESTADOS_SOLICITUD_BAJA:
        return {"status": "error", "message": "Estado de solicitud no válido"}
    with db._lock:
        conn = None
        try:
            conn = db._connect()
            conn.row_factory = sqlite3.Row
            cursor = conn.cursor()
            row = _repo.select_solicitud_baja_por_id(cursor, int(solicitud_id))
            if not row:
                return {"status": "error", "message": "Solicitud de baja no encontrada"}
            _repo.update_solicitud_baja(
                cursor,
                int(solicitud_id),
                estado_norm,
                (admin_codigo or "").strip() or None,
                (notas_admin or "").strip() or None,
            )
            conn.commit()
            actualizada = _row_as_dict(_repo.select_solicitud_baja_por_id(cursor, int(solicitud_id)))
            return {"status": "success", "solicitud": actualizada}
        except Exception as e:
            logger.error(
                "Fallo al resolver solicitud de baja de aliado",
                extra={"admin_codigo": admin_codigo, "error": str(e)},
                exc_info=True,
            )
            return {"status": "error", "message": str(e)}
        finally:
            if conn is not None:
                conn.close()

