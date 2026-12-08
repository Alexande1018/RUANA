"""Servicio de dominio grupo (Campamento Base).

Extracción progresiva desde DBManager. Las fachadas permanecen en DBManager.
SQL de grupos vía GrupoRepo.
"""
from __future__ import annotations

import string
import os


def _modo_provincial() -> bool:
    return os.environ.get('RUANA_MODO_PROVINCIAL', '0').strip().lower() in ('1', 'true', 'yes')

from core.db_constants import (
    CP_NUEVO_GRUPO_MIN_ALIADOS,
    MAX_GRUPOS_POR_CP,
    SUFIJOS_GRUPO,
    ESTADOS_GRUPO,
    TIPO_GRUPO_MADRE,
)
from core.repositories.grupo_repo import GrupoRepo
from core.repositories.territorio_repo import TerritorioRepo

import sqlite3
import random
from typing import Any, Dict, List, Optional, Tuple

_repo = GrupoRepo()
_territorio_repo = TerritorioRepo()

# --- Extraído de DBManager (grupo) ---

def _generar_id_unico_grupo(db) -> str:
    """Genera un ID alfanumérico no secuencial (8 caracteres) para el nombre del grupo."""
    caracteres = string.ascii_uppercase + string.digits
    return ''.join(random.choices(caracteres, k=8))

def _generar_nombre_grupo(db, cursor) -> str:
    """
    Genera nombre único en BD con formato RUANA-<ID_UNICO>-<SUFIJO>.
    Valida unicidad global (incluye grupos disueltos; nombres retirados no se reutilizan).
    Reintenta si hay colisión.
    """
    intentos_max = 50
    for _ in range(intentos_max):
        id_part = db._generar_id_unico_grupo()
        sufijo = random.choice(SUFIJOS_GRUPO)
        nombre = f"RUANA-{id_part}-{sufijo}"
        if not _repo.existe_nombre(cursor, nombre):
            return nombre
    raise RuntimeError("No se pudo generar nombre único para el grupo tras varios intentos")


def _insertar_grupo_nombre_unico(
    db,
    cursor,
    codigo_postal: str,
    ciudad: str = "",
    provincia: str = "",
) -> int:
    if _modo_provincial():
        gid = _grupo_provincial(db, cursor, codigo_postal)
        if gid is None:
            raise ValueError("Código postal sin provincia")
        return gid
    """
    Inserta un grupo con nombre autogenerado. Nunca reutiliza un nombre ya existente
    (activo, disuelto o en competencia). Reintenta ante colisión o UNIQUE en BD.
    """
    intentos_max = 50
    for _ in range(intentos_max):
        nombre = db._generar_nombre_grupo(cursor)
        try:
            return int(
                _repo.insertar_grupo(cursor, nombre, codigo_postal, ciudad, provincia)
            )
        except (ValueError, sqlite3.IntegrityError):
            continue
    raise RuntimeError("No se pudo insertar grupo con nombre único tras varios intentos")


def obtener_grupos_activos_por_cp(db, codigo_postal: str) -> List[Dict[str, Any]]:
    """Lista grupos activos en el código postal (datos desde BD, sin listas abstractas)."""
    with db._lock:
        try:
            conn = db._connect()
            conn.row_factory = sqlite3.Row
            cursor = conn.cursor()
            return [dict(row) for row in _repo.listar_activos_por_cp(cursor, codigo_postal)]
        except Exception:
            return []
        finally:
            conn.close()

def _grupo_tiene_oficio(db, cursor, grupo_id: int, oficio: str) -> bool:
    if _modo_provincial():
        """True si ya existe un aliado activo en el grupo con ese oficio. Compatible con plaza (oficio, especializacion)."""
        if not oficio or not grupo_id:
            return False
        cursor.execute('SELECT nombre FROM grupos WHERE id = ?', (grupo_id,))
        row = cursor.fetchone()
        if row and (row[0] or '').startswith('RUANA '):
            return False
        return _repo.tiene_oficio(cursor, grupo_id, oficio.strip())
    """True si ya existe un aliado activo en el grupo con ese oficio. Compatible con plaza (oficio, especializacion)."""
    if not oficio or not grupo_id:
        return False
    return _repo.tiene_oficio(cursor, grupo_id, oficio.strip())


def plaza_ocupada_por_otro(db, cursor, grupo_id: int, oficio: str, codigo_excluir: str) -> bool:
    if _modo_provincial():
        if not oficio or not grupo_id:
            return False
        cursor.execute("SELECT nombre FROM grupos WHERE id = ?", (grupo_id,))
        row = cursor.fetchone()
        if row and (row[0] or "").startswith("RUANA "):
            return False
        return _repo.tiene_oficio_de_otro(cursor, grupo_id, oficio.strip(), (codigo_excluir or "").strip())
    """True si otro aliado activo (no codigo_excluir) ya ocupa la plaza del oficio."""
    if not oficio or not grupo_id:
        return False
    return _repo.tiene_oficio_de_otro(
        cursor, grupo_id, oficio.strip(), (codigo_excluir or "").strip()
    )


def _grupo_tiene_plaza(db, cursor, grupo_id: int, oficio_principal: str, especializacion: Optional[str] = None) -> bool:
    """True si la plaza (oficio_principal) ya está ocupada en el grupo. Plaza por oficio principal únicamente."""
    if not grupo_id or not oficio_principal:
        return False
    return db._grupo_tiene_oficio(cursor, grupo_id, oficio_principal.strip())

def plaza_ocupada_en_grupo(db, grupo_id: int, oficio_principal: str, especializacion: Optional[str] = None) -> bool:
    """True si la plaza (oficio_principal) ya está ocupada en el grupo. Thread-safe. especializacion ignorado."""
    if not grupo_id or not oficio_principal:
        return False
    with db._lock:
        try:
            conn = db._connect()
            cursor = conn.cursor()
            return db._grupo_tiene_oficio(cursor, grupo_id, oficio_principal.strip())
        except Exception:
            return True
        finally:
            conn.close()

def buscar_grupo_sin_oficio(db, codigo_postal: str, oficio: str, especializacion: Optional[str] = None) -> Optional[Dict[str, Any]]:
    if _modo_provincial():
        cp = (codigo_postal or "").strip()
        if len(cp) != 5 or not cp.isdigit():
            return None
        with db._lock:
            conn = db._connect()
            try:
                conn.row_factory = sqlite3.Row
                cursor = conn.cursor()
                cursor.execute("SELECT * FROM grupos WHERE SUBSTR(codigo_postal,1,2)=? AND estado='activo' AND nombre LIKE 'RUANA %' ORDER BY id LIMIT 1", (cp[:2],))
                row = cursor.fetchone()
                return dict(row) if row else None
            finally:
                conn.close()
    """Devuelve un grupo activo en ese CP donde el oficio esté libre. especializacion ignorado."""
    if not codigo_postal or not oficio:
        return None
    with db._lock:
        try:
            conn = db._connect()
            conn.row_factory = sqlite3.Row
            cursor = conn.cursor()
            for row in _repo.listar_activos_por_cp(cursor, codigo_postal):
                g = dict(row)
                if not db._grupo_tiene_oficio(cursor, g['id'], oficio):
                    return g
            return None
        except Exception:
            return None
        finally:
            conn.close()


def buscar_grupo_formacion_en_cp(db, codigo_postal: str, oficio: str) -> Optional[Dict[str, Any]]:
    """
    Grupo activo en el CP con menos aliados activos donde la plaza del oficio esté libre.
    Usado para reubicar al perdedor de una competencia (grupo en formación).
    """
    if not codigo_postal or not oficio:
        return None
    with db._lock:
        try:
            conn = db._connect()
            conn.row_factory = sqlite3.Row
            cursor = conn.cursor()
            candidatos = []
            for row in _repo.listar_activos_por_cp_con_n_aliados(cursor, codigo_postal):
                g = dict(row)
                if not db._grupo_tiene_oficio(cursor, g['id'], oficio):
                    candidatos.append(g)
            return candidatos[0] if candidatos else None
        except Exception:
            return None
        finally:
            conn.close()

def contar_grupos_activos_por_cp(db, codigo_postal: str) -> int:
    if _modo_provincial():
        return int(buscar_grupo_sin_oficio(db, codigo_postal, "") is not None)
    """Cuenta grupos activos en el código postal (límite máximo MAX_GRUPOS_POR_CP)."""
    with db._lock:
        try:
            conn = db._connect()
            cursor = conn.cursor()
            return _repo.contar_activos_por_cp(cursor, codigo_postal)
        except Exception:
            return 0
        finally:
            conn.close()


def crear_grupo_en_cp(db, codigo_postal: str, ciudad: str = "", provincia: str = "") -> Dict[str, Any]:
    """Crea siempre un nuevo grupo en el CP (nombre automático). No comprueba límite; llamador debe asegurar < MAX_GRUPOS_POR_CP."""
    with db._lock:
        try:
            conn = db._connect()
            conn.row_factory = sqlite3.Row
            cursor = conn.cursor()
            gid = _insertar_grupo_nombre_unico(db, cursor, codigo_postal, ciudad, provincia)
            conn.commit()
            return dict(_repo.select_grupo_por_id(cursor, gid))
        except Exception as e:
            return {'status': 'error', 'message': str(e)}
        finally:
            conn.close()

def contar_aliados_activos_grupo(db, grupo_id: int) -> int:
    """Cuenta aliados activos en el grupo. Grupo viable = mínimo 2."""
    with db._lock:
        try:
            conn = db._connect()
            cursor = conn.cursor()
            return _repo.contar_aliados_activos(cursor, grupo_id)
        except Exception:
            return 0
        finally:
            conn.close()

def info_grupo_para_panel(
    db, grupo_id: int, codigo_aliado: Optional[str] = None
) -> Optional[Dict[str, Any]]:
    """
    Información del grupo para el panel del aliado (sin scores ni métricas de otros).
    Devuelve: nombre, estado, num_oficios, oficios_faltantes, aliados y crecimiento.
    """
    from core.services import grupo_crecimiento_service

    grupo = db.obtener_grupo_por_id(grupo_id)
    if not grupo:
        return None
    oficios_en_grupo = db.obtener_oficios_grupo(grupo_id)
    catalogo = db.get_catalogo_oficios_ruana()
    oficios_faltantes = sorted([o for o in catalogo if o and o not in oficios_en_grupo])
    num_aliados = db.contar_aliados_activos_grupo(grupo_id)
    en_creacion = grupo_crecimiento_service.es_grupo_en_creacion(num_aliados)
    info = {
        'nombre': grupo.get('nombre') or '---',
        'estado': grupo.get('estado') or 'activo',
        'tipo': grupo.get('tipo') or 'territorial',
        'ciudad': grupo.get('ciudad') or '',
        'num_oficios': len(oficios_en_grupo),
        'oficios_faltantes': oficios_faltantes,
        'num_aliados': num_aliados,
        'en_creacion': en_creacion,
    }
    if en_creacion and codigo_aliado and (grupo.get('tipo') or 'territorial') != TIPO_GRUPO_MADRE:
        info['crecimiento'] = grupo_crecimiento_service.info_progreso_invitador(
            db, codigo_aliado
        )
    return info

def procesar_viabilidad_grupo(db, grupo_id: int) -> Dict[str, Any]:
    """
    Viabilidad mínima: grupo viable = mínimo 2 aliados activos.
    Si el grupo baja a 1 aliado:
    - Intenta fusión con otro grupo del mismo CP con <3 aliados y sin oficios repetidos; el más antiguo absorbe.
    - Si no es posible fusionar: reasigna el aliado a un grupo compatible, o crea uno nuevo; marca grupo como DISUELTO.
    El nombre del grupo disuelto queda retirado permanentemente (no se reutiliza).
    """
    with db._lock:
        try:
            conn = db._connect()
            conn.row_factory = sqlite3.Row
            cursor = conn.cursor()

            grupo = db.obtener_grupo_por_id(grupo_id)
            if not grupo:
                return {'status': 'error', 'message': 'Grupo no encontrado'}

            if _modo_provincial() and (grupo.get('nombre') or '').startswith('RUANA '):
                return {'status': 'ok', 'message': 'Grupo provincial permanente'}

            if grupo.get('estado') == 'disuelto':
                return {'status': 'ok', 'message': 'Grupo ya disuelto'}

            n = db.contar_aliados_activos_grupo(grupo_id)
            if n >= 2:
                return {'status': 'ok', 'message': 'Grupo viable', 'aliados_activos': n}
            if n == 0:
                _repo.update_estado_disuelto(cursor, grupo_id)
                conn.commit()
                return {'status': 'ok', 'accion': 'disuelto', 'motivo': 'sin aliados activos'}

            # 1 aliado activo: obtener su oficio y CP
            row = _repo.select_aliado_activo_del_grupo(cursor, grupo_id)
            if not row:
                _repo.update_estado_disuelto(cursor, grupo_id)
                conn.commit()
                return {'status': 'ok', 'accion': 'disuelto'}

            aliado_id, codigo_aliado, oficio_aliado, codigo_postal = row[0], row[1], (row[2] or '').strip(), (row[3] or '')
            if not codigo_postal:
                _repo.update_estado_disuelto(cursor, grupo_id)
                conn.commit()
                return {'status': 'ok', 'accion': 'disuelto', 'motivo': 'sin cp'}

            # Intentar fusión: candidato mismo CP, <3 aliados, sin ese oficio
            candidato = db._buscar_candidato_fusion(cursor, grupo_id, codigo_postal, oficio_aliado)
            if candidato:
                # Grupo más antiguo absorbe (comparar fecha_creacion o id)
                try:
                    t_our = grupo.get('fecha_creacion') or ''
                    t_oth = candidato.get('fecha_creacion') or ''
                    id_our = grupo.get('id')
                    id_oth = candidato.get('id')
                except Exception:
                    id_our, id_oth = grupo.get('id'), candidato.get('id')
                if (t_oth < t_our) or (t_oth == t_our and id_oth < id_our):
                    absorbedor_id, disolver_id = candidato['id'], grupo_id
                else:
                    absorbedor_id, disolver_id = grupo_id, candidato['id']
                db._fusionar_grupos_mas_antiguo_absorbe(conn, cursor, absorbedor_id, disolver_id)
                conn.commit()
                return {'status': 'ok', 'accion': 'fusionado', 'absorbedor_id': absorbedor_id, 'disuelto_id': disolver_id}

            # No fusión: reasignar a grupo compatible o crear nuevo
            compatible = db._buscar_grupo_compatible_mismo_cp(cursor, codigo_postal, oficio_aliado, grupo_id)
            if compatible:
                _repo.update_aliado_grupo_id(cursor, compatible['id'], aliado_id)
                _repo.update_estado_disuelto(cursor, grupo_id)
                conn.commit()
                return {'status': 'ok', 'accion': 'reasignado', 'nuevo_grupo_id': compatible['id'], 'disuelto_id': grupo_id}

            # Sin grupo compatible: crear nuevo grupo y asignar aliado
            r = _repo.select_ciudad_provincia(cursor, grupo_id)
            ciudad = r[0] if r and r[0] else ''
            provincia = r[1] if r and r[1] else ''
            conn.commit()
            conn.close()

            nuevo = db.crear_grupo_en_cp(codigo_postal, ciudad, provincia)
            if isinstance(nuevo, dict) and nuevo.get('id'):
                with db._lock:
                    conn2 = db._connect()
                    cursor2 = conn2.cursor()
                    _repo.update_aliado_grupo_id(cursor2, nuevo['id'], aliado_id)
                    _repo.update_estado_disuelto(cursor2, grupo_id)
                    conn2.commit()
                    conn2.close()
                return {'status': 'ok', 'accion': 'reasignado_nuevo_grupo', 'nuevo_grupo_id': nuevo['id'], 'disuelto_id': grupo_id}

            with db._lock:
                conn2 = db._connect()
                cursor2 = conn2.cursor()
                _repo.update_estado_disuelto(cursor2, grupo_id)
                conn2.commit()
                conn2.close()
            return {'status': 'ok', 'accion': 'disuelto', 'motivo': 'sin fusion ni compatible'}

        except Exception as e:
            return {'status': 'error', 'message': str(e)}
        finally:
            try:
                conn.close()
            except Exception:
                pass

def obtener_avisos_grupo(db, grupo_id: int, tipo: Optional[str] = None) -> List[Dict[str, Any]]:
    """Avisos del grupo (ej. competencia). No incluye scores individuales."""
    with db._lock:
        try:
            conn = db._connect()
            conn.row_factory = sqlite3.Row
            cursor = conn.cursor()
            return [dict(row) for row in _repo.listar_avisos(cursor, grupo_id, tipo)]
        except Exception:
            return []
        finally:
            conn.close()

def cerrar_oficio_grupo(db, grupo_id: int, oficio: str, admin_codigo: Optional[str] = None) -> Dict[str, Any]:
    """Marca la plaza (grupo + oficio) como cerrada; no se asignan nuevos aliados a esa plaza."""
    with db._lock:
        try:
            conn = db._connect()
            cursor = conn.cursor()
            oficio_s = (oficio or '').strip()
            if not oficio_s:
                return {'status': 'error', 'message': 'Oficio obligatorio'}
            if not _repo.existe_grupo_activo(cursor, grupo_id):
                return {'status': 'error', 'message': 'Grupo no encontrado o no activo'}
            _repo.insertar_oficio_cerrado(cursor, grupo_id, oficio_s)
            conn.commit()
            try:
                db.registrar_evento_sistema(
                    'cerrar_oficio',
                    f'Oficio {oficio_s} cerrado en grupo {grupo_id}',
                    actor_tipo='admin',
                    actor_codigo=admin_codigo,
                    metadata={'grupo_id': grupo_id, 'oficio': oficio_s},
                )
            except Exception:
                pass
            return {'status': 'success', 'message': f'Oficio {oficio_s} cerrado en el grupo'}
        except Exception as e:
            return {'status': 'error', 'message': str(e)}
        finally:
            try:
                conn.close()
            except Exception:
                pass

def abrir_plaza_grupo(db, grupo_id: int, oficio: str, admin_codigo: Optional[str] = None) -> Dict[str, Any]:
    """Reabre la plaza (quita el cierre de grupo + oficio)."""
    with db._lock:
        try:
            conn = db._connect()
            cursor = conn.cursor()
            oficio_s = (oficio or '').strip()
            if not oficio_s:
                return {'status': 'error', 'message': 'Oficio obligatorio'}
            _repo.delete_oficio_cerrado(cursor, grupo_id, oficio_s)
            conn.commit()
            try:
                db.registrar_evento_sistema(
                    'abrir_plaza',
                    f'Plaza reabierta: grupo {grupo_id}, oficio {oficio_s}',
                    actor_tipo='admin',
                    actor_codigo=admin_codigo,
                    metadata={'grupo_id': grupo_id, 'oficio': oficio_s},
                )
            except Exception:
                pass
            return {'status': 'success', 'message': f'Plaza abierta para oficio {oficio_s} en el grupo'}
        except Exception as e:
            return {'status': 'error', 'message': str(e)}
        finally:
            try:
                conn.close()
            except Exception:
                pass

def listar_oficios_cerrados_grupo(db, grupo_id: int) -> List[str]:
    """Lista los oficios cerrados (en grupo_oficio_cerrado) para un grupo. Para uso en admin «Reabrir plaza»."""
    if not grupo_id:
        return []
    with db._lock:
        try:
            conn = db._connect()
            cursor = conn.cursor()
            return [row[0].strip() for row in _repo.listar_oficios_cerrados(cursor, grupo_id) if row[0]]
        except Exception:
            return []
        finally:
            conn.close()

def contar_grupos(db) -> Dict[str, int]:
    """
    Cuenta grupos territoriales: total (todos), activos, en_competencia, disueltos.
    Dinámico según se creen o disuelvan.
    """
    conn = None
    with db._lock:
        try:
            conn = db._connect()
            cursor = conn.cursor()
            total = _repo.contar_total(cursor)
            activos = _repo.contar_por_estado(cursor, 'activo')
            en_competencia = _repo.contar_por_estado(cursor, 'en_competencia')
            disueltos = _repo.contar_por_estado(cursor, 'disuelto')
            return {
                'total': total,
                'activos': activos,
                'en_competencia': en_competencia,
                'disueltos': disueltos,
            }
        except Exception:
            return {'total': 0, 'activos': 0, 'en_competencia': 0, 'disueltos': 0}
        finally:
            try:
                if conn is not None:
                    conn.close()
            except Exception:
                pass


def obtener_especializaciones_ocupadas(db, grupo_id: int, oficio_principal: str) -> set:
    """Devuelve los oficios ya ocupados en el grupo (deprecado: solo devuelve el oficio si está ocupado)."""
    if not grupo_id or not oficio_principal:
        return set()
    if db.plaza_ocupada_en_grupo(grupo_id, oficio_principal):
        return {oficio_principal.strip()}
    return set()


def sugerir_cp_adyacente(db, codigo_postal: str) -> Optional[str]:
    """Sugiere un CP alternativo desde la BD (misma zona: dos primeros dígitos). No usa listas abstractas."""
    if not codigo_postal or len(codigo_postal) < 2:
        return None
    prefijo = codigo_postal[:2]
    with db._lock:
        try:
            conn = db._connect()
            cursor = conn.cursor()
            cursor.execute("""
                SELECT codigo_postal FROM grupos
                WHERE codigo_postal != ? AND codigo_postal LIKE ?
                GROUP BY codigo_postal
                ORDER BY codigo_postal LIMIT 1
            """, (codigo_postal, prefijo + '%'))
            row = cursor.fetchone()
            return row[0] if row else None
        except Exception:
            return None
        finally:
            conn.close()


def obtener_o_crear_grupo(db, codigo_postal: str, ciudad: str = "", provincia: str = "") -> Dict[str, Any]:
    if _modo_provincial():
        return crear_grupo_en_cp(db, codigo_postal, ciudad, provincia)
    """
    Obtiene el primer grupo activo del CP o crea uno si no hay ninguno.
    Nombre generado: RUANA-<ID_UNICO>-<SUFIJO>. Estado por defecto: activo.
    """
    with db._lock:
        try:
            conn = db._connect()
            conn.row_factory = sqlite3.Row
            cursor = conn.cursor()
            cursor.execute(
                "SELECT id, nombre, codigo_postal, ciudad, provincia, estado, fecha_creacion FROM grupos WHERE codigo_postal = ? AND estado = 'activo' ORDER BY id LIMIT 1",
                (codigo_postal,),
            )
            row = cursor.fetchone()
            if row:
                return dict(row)
            gid = _insertar_grupo_nombre_unico(db, cursor, codigo_postal, ciudad, provincia)
            conn.commit()
            cursor.execute(
                "SELECT id, nombre, codigo_postal, ciudad, provincia, estado, fecha_creacion FROM grupos WHERE id = ?",
                (gid,),
            )
            return dict(cursor.fetchone())
        except Exception as e:
            return {'status': 'error', 'message': str(e)}
        finally:
            conn.close()


def obtener_grupo_por_codigo_postal(db, codigo_postal: str) -> Optional[Dict[str, Any]]:
    """Obtiene el primer grupo activo por código postal."""
    grupos = db.obtener_grupos_activos_por_cp(codigo_postal)
    return grupos[0] if grupos else None


def obtener_grupo_por_id(db, grupo_id: int) -> Optional[Dict[str, Any]]:
    """Obtiene un grupo por su id."""
    with db._lock:
        try:
            conn = db._connect()
            conn.row_factory = sqlite3.Row
            cursor = conn.cursor()
            cursor.execute(
                """
                SELECT id, nombre, codigo_postal, ciudad, provincia, estado, fecha_creacion,
                       COALESCE(tipo, 'territorial') AS tipo, grupo_madre_id
                FROM grupos WHERE id = ?
                """,
                (grupo_id,),
            )
            row = cursor.fetchone()
            return dict(row) if row else None
        except Exception:
            return None
        finally:
            conn.close()


def _buscar_candidato_fusion(db, cursor, grupo_id: int, codigo_postal: str, oficio_aliado_solo: str) -> Optional[Dict[str, Any]]:
    """
    Busca otro grupo activo en el mismo CP con <3 aliados activos y sin ese oficio.
    Solo fusionar si no hay oficios repetidos. Devuelve el grupo candidato (el que podría absorber o ser absorbido).
    """
    cursor.execute(
        """SELECT id, nombre, codigo_postal, ciudad, provincia, estado, fecha_creacion
           FROM grupos WHERE codigo_postal = ? AND estado = 'activo' AND id != ? ORDER BY fecha_creacion, id""",
        (codigo_postal, grupo_id),
    )
    for row in cursor.fetchall():
        g = dict(row)
        if db._grupo_tiene_oficio(cursor, g['id'], oficio_aliado_solo):
            continue
        cursor.execute(
            "SELECT COUNT(*) FROM aliados WHERE grupo_id = ? AND estado = 'activo'",
            (g['id'],),
        )
        n = cursor.fetchone()[0] or 0
        if n < 3:
            return g
    return None


def _fusionar_grupos_mas_antiguo_absorbe(db, conn, cursor, grupo_absorbedor_id: int, grupo_a_disolver_id: int) -> None:
    """Mueve todos los aliados activos del grupo a disolver al absorbedor y marca el grupo como disuelto. No reutiliza nombres."""
    cursor.execute(
        "UPDATE aliados SET grupo_id = ? WHERE grupo_id = ? AND estado = 'activo'",
        (grupo_absorbedor_id, grupo_a_disolver_id),
    )
    cursor.execute("UPDATE grupos SET estado = 'disuelto' WHERE id = ?", (grupo_a_disolver_id,))


def _buscar_grupo_compatible_mismo_cp(db, cursor, codigo_postal: str, oficio: str, excluir_grupo_id: int) -> Optional[Dict[str, Any]]:
    """Grupo activo en el mismo CP que no tiene ese oficio y no es el excluido."""
    cursor.execute(
        """SELECT id, nombre, codigo_postal, ciudad, provincia, estado, fecha_creacion
           FROM grupos WHERE codigo_postal = ? AND estado = 'activo' AND id != ? ORDER BY id""",
        (codigo_postal, excluir_grupo_id),
    )
    for row in cursor.fetchall():
        g = dict(row)
        if not db._grupo_tiene_oficio(cursor, g['id'], oficio):
            return g
    return None


def procesar_grupos_no_viables(db) -> List[Dict[str, Any]]:
    """Ejecuta procesar_viabilidad_grupo para todos los grupos activos con exactamente 1 aliado activo."""
    with db._lock:
        try:
            conn = db._connect()
            cursor = conn.cursor()
            cursor.execute(
                """SELECT g.id FROM grupos g
                   WHERE g.estado = 'activo'
                   AND (SELECT COUNT(*) FROM aliados a WHERE a.grupo_id = g.id AND a.estado = 'activo') = 1"""
            )
            ids = [row[0] for row in cursor.fetchall()]
            conn.close()
        except Exception:
            return []
    resultados = []
    for gid in ids:
        r = db.procesar_viabilidad_grupo(gid)
        resultados.append({'grupo_id': gid, **r})
    return resultados


def obtener_grupo_invitador_por_codigo_invitacion(db, codigo_invitacion: str) -> Optional[Dict[str, Any]]:
    """
    Devuelve el grupo del invitador para un código de invitación (tabla invitaciones).
    Usado al registrarse con código "Conozco a alguien" para asignar al nuevo aliado al mismo grupo si cumple reglas.
    """
    codigo = (codigo_invitacion or '').strip()
    if not codigo:
        return None
    with db._lock:
        try:
            conn = db._connect()
            conn.row_factory = sqlite3.Row
            cursor = conn.cursor()
            cursor.execute(
                "SELECT invitador_aliado_id FROM invitaciones WHERE codigo = ?",
                (codigo,)
            )
            row = cursor.fetchone()
            if not row:
                return None
            invitador_id = row[0] if hasattr(row, '__getitem__') else row['invitador_aliado_id']
            cursor.execute(
                "SELECT grupo_id, codigo_postal FROM aliados WHERE id = ?",
                (invitador_id,)
            )
            r2 = cursor.fetchone()
            if not r2 or not r2[0]:
                return None
            grupo_id = r2[0] if hasattr(r2, '__getitem__') else r2['grupo_id']
            codigo_postal = r2[1] if hasattr(r2, '__getitem__') else r2['codigo_postal']
            return {'grupo_id': grupo_id, 'codigo_postal': codigo_postal or ''}
        except Exception:
            return None
        finally:
            try:
                conn.close()
            except Exception:
                pass


def _obtener_grupo_activacion_pendiente(db, cursor, aliado: Dict[str, Any]) -> Optional[int]:
    """Resuelve grupo territorial al activar un aliado pendiente_validacion."""
    oficio = (aliado.get('oficio') or '').strip()
    codigo_postal = (aliado.get('codigo_postal') or '').strip()
    if not oficio or not codigo_postal:
        return None

    grupo_id_invitacion = None
    invitador_codigo = (aliado.get('invitado_por_codigo') or '').strip()
    if invitador_codigo:
        cursor.execute(
            "SELECT grupo_id FROM aliados WHERE codigo = ?",
            (invitador_codigo,),
        )
        inv_row = cursor.fetchone()
        if inv_row and inv_row[0]:
            grupo_id_invitacion = int(inv_row[0])

    g_pref, estado, _ = resolver_asignacion_registro(
        db, cursor, codigo_postal, oficio, grupo_id_invitacion
    )
    if g_pref:
        return g_pref
    if estado == 'en_espera':
        return None
    if _repo.contar_activos_por_cp(cursor, codigo_postal) == 0:
        return _insertar_grupo_nombre_unico(db, cursor, codigo_postal)
    return None


def listar_grupos_admin(db) -> List[Dict[str, Any]]:
    """Lista todos los grupos con conteo de aliados activos, para el panel admin."""
    with db._lock:
        conn = None
        try:
            conn = db._connect()
            conn.row_factory = sqlite3.Row
            cursor = conn.cursor()
            cursor.execute("""
                SELECT g.id, g.nombre, g.codigo_postal, g.ciudad, g.provincia,
                       g.estado, g.fecha_creacion,
                       COALESCE(g.tipo, 'territorial') AS tipo,
                       (SELECT COUNT(*) FROM aliados a WHERE a.grupo_id = g.id AND a.estado = 'activo') AS aliados_activos,
                       (SELECT COUNT(*) FROM aliados a WHERE a.grupo_id = g.id) AS aliados_total
                FROM grupos g
                WHERE (? = 0 OR g.estado != 'disuelto')
                ORDER BY g.codigo_postal, g.id
            """, (int(_modo_provincial()),))
            return [dict(row) for row in cursor.fetchall()]
        except Exception as e:
            print(f"Error listando grupos admin: {e}")
            return []
        finally:
            if conn:
                conn.close()


def listar_aliados_sin_grupo(db) -> List[Dict[str, Any]]:
    """Aliados activos sin grupo asignado (varados desde activación manual)."""
    with db._lock:
        conn = None
        try:
            conn = db._connect()
            conn.row_factory = sqlite3.Row
            cursor = conn.cursor()
            cursor.execute("""
                SELECT codigo, nombre, oficio, codigo_postal, invitado_por_codigo, creado_en
                FROM aliados
                WHERE estado = 'activo' AND grupo_id IS NULL
                ORDER BY creado_en
            """)
            return [dict(row) for row in cursor.fetchall()]
        except Exception as e:
            print(f"Error listando aliados sin grupo: {e}")
            return []
        finally:
            if conn:
                conn.close()


def intentar_reasignar_grupo_varado(db, codigo_aliado: str) -> Dict[str, Any]:
    """
    Intenta reasignar un aliado con grupo_id=NULL siguiendo 2 pasos, en orden:
      1. Plaza libre en el grupo de quien lo invitó.
      2. Plaza libre en cualquier grupo activo del mismo CP.
    Si ninguno aplica, no se toca al aliado (sigue varado). No crea grupo nuevo.
    """
    with db._lock:
        conn = None
        try:
            conn = db._connect()
            conn.row_factory = sqlite3.Row
            cursor = conn.cursor()
            cursor.execute(
                "SELECT codigo, oficio, codigo_postal, invitado_por_codigo, grupo_id "
                "FROM aliados WHERE codigo = ? AND estado = 'activo'",
                (codigo_aliado,),
            )
            row = cursor.fetchone()
            if not row:
                return {'codigo': codigo_aliado, 'status': 'no_encontrado'}
            aliado = dict(row)
            if aliado.get('grupo_id'):
                return {'codigo': codigo_aliado, 'status': 'ya_tiene_grupo'}

            oficio = (aliado.get('oficio') or '').strip()
            codigo_postal = (aliado.get('codigo_postal') or '').strip()
            invitador_codigo = (aliado.get('invitado_por_codigo') or '').strip()
            if not oficio or not codigo_postal:
                return {'codigo': codigo_aliado, 'status': 'sin_oficio_o_cp'}

            grupo_destino = None

            if invitador_codigo:
                cursor.execute(
                    "SELECT grupo_id FROM aliados WHERE codigo = ?",
                    (invitador_codigo,),
                )
                inv_row = cursor.fetchone()
                if inv_row and inv_row['grupo_id']:
                    grupo_id_inv = int(inv_row['grupo_id'])
                    cursor.execute("SELECT estado FROM grupos WHERE id = ?", (grupo_id_inv,))
                    g_row = cursor.fetchone()
                    if g_row and (g_row['estado'] or '').strip().lower() == 'activo':
                        if not db._grupo_tiene_oficio(cursor, grupo_id_inv, oficio):
                            grupo_destino = grupo_id_inv

            if not grupo_destino:
                cursor.execute(
                    """SELECT id FROM grupos
                       WHERE codigo_postal = ? AND estado = 'activo'
                       ORDER BY id""",
                    (codigo_postal,),
                )
                for g_row in cursor.fetchall():
                    grupo_id = int(g_row[0])
                    if not db._grupo_tiene_oficio(cursor, grupo_id, oficio):
                        grupo_destino = grupo_id
                        break

            if not grupo_destino:
                return {'codigo': codigo_aliado, 'status': 'sin_plaza_disponible'}

            cursor.execute(
                "UPDATE aliados SET grupo_id = ? WHERE codigo = ?",
                (grupo_destino, codigo_aliado),
            )
            conn.commit()
            return {'codigo': codigo_aliado, 'status': 'reasignado', 'grupo_id': grupo_destino}
        except Exception as e:
            return {'codigo': codigo_aliado, 'status': 'error', 'message': str(e)}
        finally:
            if conn:
                conn.close()


def resolver_asignacion_registro(
    db,
    cursor,
    codigo_postal: str,
    oficio: str,
    grupo_id_invitacion: Optional[int] = None,
) -> Tuple[Optional[int], str, Optional[str]]:
    if _modo_provincial():
        """Asignación provincial; las invitaciones no alteran la provincia."""
        return _grupo_provincial(db, cursor, codigo_postal), "activo", None
    """Asignación territorial directa por CP. Nunca crea ni usa Grupo Madre."""
    estado_final = "activo"
    mensaje = None
    grupo_preferido_id = None
    cp = (codigo_postal or "").strip()
    of = (oficio or "").strip()
    if grupo_id_invitacion:
        if not _grupo_tiene_oficio(db, cursor, grupo_id_invitacion, of):
            grupo_pref = db.obtener_grupo_por_id(grupo_id_invitacion)
            if grupo_pref and (grupo_pref.get("estado") or "") == "activo":
                if (grupo_pref.get("tipo") or "territorial") != TIPO_GRUPO_MADRE:
                    grupo_preferido_id = grupo_id_invitacion
        if grupo_preferido_id is None and cp:
            g = db.buscar_grupo_sin_oficio(cp, of)
            if g:
                grupo_preferido_id = g["id"]
    if grupo_preferido_id is None and cp:
        g = db.buscar_grupo_sin_oficio(cp, of)
        if g:
            grupo_preferido_id = g["id"]
        elif _repo.contar_activos_por_cp(cursor, cp) == 0:
            pass
        else:
            estado_final = "en_espera"
            mensaje = db.MENSAJE_LISTA_ESPERA
    return grupo_preferido_id, estado_final, mensaje


def _grupo_provincial(db, cursor, codigo_postal: str) -> Optional[int]:
    cp = (codigo_postal or "").strip()
    if len(cp) != 5 or not cp.isdigit() or not 1 <= int(cp[:2]) <= 52:
        return None
    provincia = ["Álava","Albacete","Alicante","Almería","Ávila","Badajoz","Baleares","Barcelona","Burgos","Cáceres","Cádiz","Castellón","Ciudad Real","Córdoba","A Coruña","Cuenca","Girona","Granada","Guadalajara","Guipúzcoa","Huelva","Huesca","Jaén","León","Lleida","La Rioja","Lugo","Madrid","Málaga","Murcia","Navarra","Ourense","Asturias","Palencia","Las Palmas","Pontevedra","Salamanca","Santa Cruz de Tenerife","Cantabria","Segovia","Sevilla","Soria","Tarragona","Teruel","Toledo","Valencia","Valladolid","Vizcaya","Zamora","Zaragoza","Ceuta","Melilla"][int(cp[:2])-1]
    nombre = "RUANA " + provincia
    # Nombre único en ambos motores; PostgreSQL serializa altas concurrentes.
    cursor.execute(
        "INSERT INTO grupos (nombre, codigo_postal, ciudad, provincia, estado, tipo, fecha_creacion) "
        "VALUES (?, ?, ?, ?, 'activo', 'territorial', CURRENT_TIMESTAMP) "
        "ON CONFLICT (nombre) DO NOTHING",
        (nombre, cp, provincia, provincia),
    )
    cursor.execute("SELECT id FROM grupos WHERE nombre = ? AND estado = 'activo'", (nombre,))
    row = cursor.fetchone()
    if not row:
        raise RuntimeError("Grupo provincial no disponible")
    return int(row[0])



def asignar_territorial_post_insert(
    db, cursor, aliado_id: int, codigo_postal: str, oficio: str, ciudad: str = "", provincia: str = ""
) -> None:
    if _modo_provincial():
        from core.repositories.aliado_repo import AliadoRepo
        gid = _grupo_provincial(db, cursor, codigo_postal)
        if gid is not None:
            AliadoRepo().update_grupo_id(cursor, gid, aliado_id)
        return
    """Tras INSERT: grupo territorial existente con plaza, o bootstrap del primero."""
    from core.repositories.aliado_repo import AliadoRepo

    cp = (codigo_postal or "").strip()
    of = (oficio or "").strip()
    if not cp:
        return
    grupo_asignar = db.buscar_grupo_sin_oficio(cp, of)
    if grupo_asignar:
        AliadoRepo().update_grupo_id(cursor, grupo_asignar["id"], aliado_id)
        return
    if _repo.contar_activos_por_cp(cursor, cp) == 0:
        gid = _insertar_grupo_nombre_unico(db, cursor, cp, ciudad, provincia)
        AliadoRepo().update_grupo_id(cursor, gid, aliado_id)
        _territorio_repo.marcar_cp_territorial(cursor, cp, ciudad or cp)


def evaluar_nuevo_grupo_por_acumulacion(
    db, cursor, codigo_postal: str, ciudad: str = "", provincia: str = ""
) -> Optional[Dict[str, Any]]:
    if _modo_provincial():
        """No abrir grupos extra por acumulación de altas."""
        return None
    cp = (codigo_postal or "").strip()
    if not cp:
        return None
    n = _repo.contar_activos_por_cp(cursor, cp)
    if n == 0 or n >= MAX_GRUPOS_POR_CP:
        return None
    contador = _territorio_repo.obtener_contador_desde_ultimo_grupo(cursor, cp)
    if contador < CP_NUEVO_GRUPO_MIN_ALIADOS:
        return None
    try:
        gid = _insertar_grupo_nombre_unico(db, cursor, cp, ciudad, provincia)
        row = _repo.select_grupo_por_id(cursor, gid)
        _territorio_repo.resetear_contador_desde_ultimo_grupo(cursor, cp)
        return dict(row) if row else {"id": gid}
    except Exception:
        return None


def registrar_elegible_cp(
    db, codigo_postal: str, ciudad: str = "", provincia: str = ""
) -> Dict[str, Any]:
    """Incrementa el contador de elegibles del CP y abre un grupo extra si toca."""
    from core.services import territorio_service

    cp = (codigo_postal or "").strip()
    if not cp:
        return {"status": "skip", "motivo": "sin_cp"}
    if not ciudad:
        ubic = territorio_service.resolver_ciudad(db, cp)
        ciudad = (ubic or {}).get("ciudad") or ""
        provincia = provincia or (ubic or {}).get("provincia") or ""
    with db._lock:
        try:
            conn = db._connect()
            cursor = conn.cursor()
            if _repo.contar_activos_por_cp(cursor, cp) == 0:
                return {"status": "skip", "motivo": "sin_territorial"}
            nuevo_contador = _territorio_repo.incrementar_contador_desde_ultimo_grupo(
                cursor, cp, ciudad or cp
            )
            nuevo_grupo = evaluar_nuevo_grupo_por_acumulacion(
                db, cursor, cp, ciudad, provincia
            )
            conn.commit()
            return {
                "status": "ok",
                "contador": nuevo_contador,
                "nuevo_grupo_id": (nuevo_grupo or {}).get("id"),
            }
        except Exception as e:
            return {"status": "error", "message": str(e)}
        finally:
            conn.close()


def plaza_ocupada_contexto(
    db, grupo_id: int, oficio: str, codigo_postal_aliado: str = "", cursor=None
) -> bool:
    """True si la plaza del oficio ya está ocupada en el grupo territorial."""
    del codigo_postal_aliado
    own_cursor = cursor is None
    if own_cursor:
        conn = db._connect()
        cursor = conn.cursor()
    try:
        return _grupo_tiene_oficio(db, cursor, grupo_id, oficio)
    finally:
        if own_cursor:
            conn.close()

