"""
Repositorio de Solicitudes (Campamento Base).

Acceso a datos de solicitudes (y lecturas auxiliares de aliados/invitaciones/grupos
ligadas al ciclo de solicitud).
Sin reglas de negocio: solo lectura/escritura.
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional, Sequence, Tuple


def _normalizar_provincia(valor: Any) -> str:
    """No trata una etiqueta genérica de prueba como una provincia real."""
    texto = str(valor or "").strip()
    if texto.casefold() in {"provincia", "sin provincia", "n/a", "na", "null", "none", "test"}:
        return ""
    return texto


def _row_profesional(r: Any) -> Dict[str, Any]:
    if hasattr(r, "keys"):
        data = dict(r)
        return {
            "codigo": str(data.get("codigo") or "").strip(),
            "nombre": data.get("nombre"),
            "oficio": data.get("oficio"),
            "codigo_postal": data.get("codigo_postal"),
            "grupo_id": data.get("grupo_id"),
        }
    return {
        "codigo": str(r[0] or "").strip(),
        "nombre": r[1],
        "oficio": r[2],
        "codigo_postal": r[3],
        "grupo_id": r[4] if len(r) > 4 else None,
    }


class SolicitudRepo:
    """Operaciones de persistencia del dominio solicitud."""

    def columnas_solicitudes(self, cursor) -> List[str]:
        cursor.execute("PRAGMA table_info(solicitudes)")
        return [r[1] for r in cursor.fetchall()]

    def select_grupo_estado(self, cursor, solicitud_id: int) -> Optional[Tuple[Any, Any]]:
        cursor.execute(
            "SELECT grupo_id, estado FROM solicitudes WHERE id = ?",
            (int(solicitud_id),),
        )
        row = cursor.fetchone()
        return (row[0], row[1]) if row else None

    def select_aliado_grupo_nombre(
        self, cursor, codigo: str
    ) -> Optional[Tuple[Any, Any]]:
        cursor.execute(
            "SELECT grupo_id, nombre FROM aliados WHERE TRIM(CAST(codigo AS TEXT)) = TRIM(?)",
            (str(codigo or "").strip(),),
        )
        row = cursor.fetchone()
        if not row:
            return None
        return (row[0], row[1] or "")

    def select_aliado_contexto(
        self, cursor, codigo: str
    ) -> Optional[Dict[str, Any]]:
        cursor.execute(
            """
            SELECT a.grupo_id, a.nombre,
                   TRIM(COALESCE(NULLIF(TRIM(a.codigo_postal), ''), g.codigo_postal, '')),
                   TRIM(COALESCE(g.provincia, ''))
            FROM aliados a
            LEFT JOIN grupos g ON g.id = a.grupo_id
            WHERE a.codigo = ?
            """,
            (codigo,),
        )
        row = cursor.fetchone()
        if not row:
            return None
        return {
            "grupo_id": row[0],
            "nombre": row[1] or "",
            "codigo_postal": (row[2] or "").strip() if row[2] is not None else "",
            "provincia": _normalizar_provincia(row[3]) if len(row) > 3 else "",
        }

    def select_grupo_provincia(self, cursor, grupo_id: Any) -> str:
        cursor.execute(
            "SELECT TRIM(COALESCE(provincia, '')) FROM grupos WHERE id = ?",
            (grupo_id,),
        )
        row = cursor.fetchone()
        return _normalizar_provincia(row[0]) if row else ""

    def select_aliado_provincia_nombre(self, cursor, codigo: str) -> Optional[Tuple[str, str]]:
        cursor.execute(
            """
            SELECT TRIM(COALESCE(g.provincia, '')), COALESCE(a.nombre, '')
            FROM aliados a LEFT JOIN grupos g ON g.id = a.grupo_id
            WHERE TRIM(CAST(a.codigo AS TEXT)) = TRIM(?)
            """,
            (str(codigo or "").strip(),),
        )
        row = cursor.fetchone()
        return (_normalizar_provincia(row[0]), str(row[1] or "")) if row else None

    def select_aliado_grupo_id(self, cursor, codigo: str) -> Optional[Any]:
        cursor.execute("SELECT grupo_id FROM aliados WHERE codigo = ?", (codigo,))
        row = cursor.fetchone()
        return row[0] if row else None

    def select_aliado_codigo_nombre_por_id(
        self, cursor, aliado_id: int
    ) -> Optional[Tuple[Any, Any]]:
        cursor.execute(
            "SELECT codigo, nombre FROM aliados WHERE id = ?",
            (int(aliado_id),),
        )
        row = cursor.fetchone()
        return (row[0], row[1] or "") if row else None

    def select_aliado_codigo_nombre(
        self, cursor, codigo: str
    ) -> Optional[Any]:
        cursor.execute(
            "SELECT codigo, nombre FROM aliados WHERE codigo = ?",
            (codigo,),
        )
        return cursor.fetchone()

    def update_candidato_pendiente(
        self, cursor, solicitud_id: int, codigo_proponente: str, nombre: str
    ) -> int:
        cursor.execute(
            """
            UPDATE solicitudes
            SET estado = 'candidato_pendiente',
                candidato_por_codigo = ?,
                candidato_por_nombre = ?,
                candidato_at = CURRENT_TIMESTAMP
            WHERE id = ? AND estado = 'pendiente'
            """,
            (codigo_proponente, nombre, int(solicitud_id)),
        )
        return cursor.rowcount

    def select_invitacion_solicitud_id(
        self, cursor, codigo_invitacion: str
    ) -> Optional[Any]:
        cursor.execute(
            """
            SELECT i.solicitud_id, i.codigo
            FROM invitaciones i
            WHERE i.codigo = ?
            """,
            (codigo_invitacion,),
        )
        return cursor.fetchone()

    def select_solicitud_basica(self, cursor, solicitud_id: int) -> Optional[Any]:
        cursor.execute(
            """
            SELECT id, oficio, descripcion, estado, solicitante_codigo
            FROM solicitudes WHERE id = ?
            """,
            (int(solicitud_id),),
        )
        return cursor.fetchone()

    def update_asignar_y_pendiente(
        self,
        cursor,
        solicitud_id: int,
        codigo: str,
        nombre: str,
    ) -> None:
        cursor.execute(
            """
            UPDATE solicitudes
            SET estado = 'pendiente',
                asignada_a_codigo = ?,
                asignada_a_nombre = ?
            WHERE id = ?
            """,
            (codigo, nombre or "", int(solicitud_id)),
        )

    def update_asignar_si_vacio(
        self,
        cursor,
        solicitud_id: int,
        codigo: str,
        nombre: str,
    ) -> None:
        cursor.execute(
            """
            UPDATE solicitudes
            SET asignada_a_codigo = COALESCE(asignada_a_codigo, ?),
                asignada_a_nombre = COALESCE(asignada_a_nombre, ?)
            WHERE id = ?
            """,
            (codigo, nombre or "", int(solicitud_id)),
        )

    def insertar_pendiente(
        self,
        cursor,
        grupo_id: Any,
        codigo: str,
        nombre: str,
        oficio: str,
        descripcion: str,
        asignada_a_codigo: Optional[str] = None,
        asignada_a_nombre: Optional[str] = None,
        destino: Optional[str] = None,
        proximidad_codigo: Optional[str] = None,
        proximidad_nombre: Optional[str] = None,
        proximidad_cp: Optional[str] = None,
        proximidad_zona: Optional[str] = None,
        proximidad_estado: Optional[str] = None,
    ) -> Any:
        cursor.execute(
            """
            INSERT INTO solicitudes (
                grupo_id, solicitante_codigo, solicitante_nombre, oficio, descripcion, estado,
                asignada_a_codigo, asignada_a_nombre, destino,
                proximidad_codigo, proximidad_nombre, proximidad_cp, proximidad_zona, proximidad_estado
            )
            VALUES (?, ?, ?, ?, ?, 'pendiente', ?, ?, ?, ?, ?, ?, ?, ?)
            RETURNING id
            """,
            (
                grupo_id,
                codigo,
                nombre,
                oficio,
                descripcion,
                str(asignada_a_codigo).strip() if asignada_a_codigo else None,
                asignada_a_nombre or "",
                destino,
                proximidad_codigo,
                proximidad_nombre,
                proximidad_cp,
                proximidad_zona,
                proximidad_estado,
            ),
        )
        row = cursor.fetchone()
        if row is None:
            return cursor.lastrowid
        try:
            return int(row[0] if not isinstance(row, dict) else row.get("id"))
        except (TypeError, ValueError, KeyError):
            return cursor.lastrowid

    def select_enrutamiento(self, cursor, solicitud_id: int) -> Optional[Dict[str, Any]]:
        cursor.execute(
            """
            SELECT id, grupo_id, estado, oficio, descripcion,
                   solicitante_codigo, solicitante_nombre,
                   asignada_a_codigo, asignada_a_nombre, destino,
                   proximidad_codigo, proximidad_nombre, proximidad_cp,
                   proximidad_zona, proximidad_estado
            FROM solicitudes
            WHERE id = ?
            """,
            (int(solicitud_id),),
        )
        row = cursor.fetchone()
        return dict(row) if row else None

    def select_profesional_grupo_oficio(
        self, cursor, grupo_id: Any, excluir_codigo: str
    ) -> List[Dict[str, Any]]:
        cursor.execute(
            """
            SELECT codigo, nombre, oficio, codigo_postal, grupo_id
            FROM aliados
            WHERE grupo_id = ?
              AND LOWER(TRIM(COALESCE(estado, ''))) IN ('activo', 'pendiente_validacion')
              AND codigo != ?
            ORDER BY id
            """,
            (grupo_id, excluir_codigo),
        )
        out = []
        for r in cursor.fetchall():
            out.append(_row_profesional(r))
        return out

    def select_profesional_provincia_oficio(
        self, cursor, provincia: str, excluir_codigo: str
    ) -> List[Dict[str, Any]]:
        cursor.execute(
            """
            SELECT a.codigo, a.nombre, a.oficio, a.codigo_postal, a.grupo_id
            FROM aliados a
            JOIN grupos g ON g.id = a.grupo_id
            WHERE LOWER(TRIM(COALESCE(g.provincia, ''))) = LOWER(TRIM(?))
              AND g.estado = 'activo'
              AND LOWER(TRIM(COALESCE(a.estado, ''))) = 'activo'
              AND TRIM(CAST(a.codigo AS TEXT)) != TRIM(?)
            ORDER BY a.id
            """,
            (provincia, excluir_codigo),
        )
        return [_row_profesional(r) for r in cursor.fetchall()]

    def listar_codigos_activos_provincia(
        self, cursor, provincia: str, excluir_codigo: Optional[str] = None
    ) -> List[str]:
        sql = """
            SELECT a.codigo
            FROM aliados a JOIN grupos g ON g.id = a.grupo_id
            WHERE LOWER(TRIM(COALESCE(g.provincia, ''))) = LOWER(TRIM(?))
              AND g.estado = 'activo' AND a.estado = 'activo'
        """
        params = [provincia]
        if excluir_codigo:
            sql += " AND TRIM(CAST(a.codigo AS TEXT)) != TRIM(?)"
            params.append(excluir_codigo)
        cursor.execute(sql, tuple(params))
        return [str(r[0]).strip() for r in cursor.fetchall() if r[0]]

    def select_profesional_mismo_cp(
        self, cursor, codigo_postal: str, excluir_codigo: str
    ) -> List[Dict[str, Any]]:
        cp = (codigo_postal or "").strip()
        cursor.execute(
            """
            SELECT a.codigo, a.nombre, a.oficio, a.codigo_postal, a.grupo_id
            FROM aliados a
            LEFT JOIN grupos g ON g.id = a.grupo_id
            WHERE (
                    TRIM(COALESCE(a.codigo_postal, '')) = ?
                    OR TRIM(COALESCE(g.codigo_postal, '')) = ?
                  )
              AND LOWER(TRIM(COALESCE(a.estado, ''))) IN ('activo', 'pendiente_validacion')
              AND a.codigo != ?
            ORDER BY a.id
            """,
            (cp, cp, excluir_codigo),
        )
        return [_row_profesional(r) for r in cursor.fetchall()]

    def listar_codigos_activos_grupo(
        self, cursor, grupo_id: Any, excluir_codigo: Optional[str] = None
    ) -> List[str]:
        if excluir_codigo:
            cursor.execute(
                """
                SELECT codigo FROM aliados
                WHERE grupo_id = ? AND estado = 'activo' AND codigo != ?
                """,
                (grupo_id, excluir_codigo),
            )
        else:
            cursor.execute(
                """
                SELECT codigo FROM aliados
                WHERE grupo_id = ? AND estado = 'activo'
                """,
                (grupo_id,),
            )
        return [str(r[0]).strip() for r in cursor.fetchall() if r[0]]

    def aceptar_proximidad(
        self,
        cursor,
        solicitud_id: int,
        profesional_codigo: str,
        profesional_nombre: str,
    ) -> int:
        cursor.execute(
            """
            UPDATE solicitudes
            SET asignada_a_codigo = ?,
                asignada_a_nombre = ?,
                destino = 'proximidad',
                proximidad_estado = 'aceptada'
            WHERE id = ?
              AND estado = 'pendiente'
              AND COALESCE(proximidad_estado, '') = 'pendiente_aprobacion'
            """,
            (profesional_codigo, profesional_nombre or "", int(solicitud_id)),
        )
        return cursor.rowcount

    def pedir_recomendacion_grupo(self, cursor, solicitud_id: int) -> int:
        cursor.execute(
            """
            UPDATE solicitudes
            SET asignada_a_codigo = NULL,
                asignada_a_nombre = NULL,
                destino = 'buscando_ayuda',
                proximidad_estado = 'rechazada'
            WHERE id = ?
              AND estado = 'pendiente'
              AND COALESCE(proximidad_estado, '') = 'pendiente_aprobacion'
            """,
            (int(solicitud_id),),
        )
        return cursor.rowcount

    def listar_activas_provincia(
        self, cursor, codigo: str, provincia: str
    ) -> List[Dict[str, Any]]:
        cursor.execute(
            """
            SELECT s.id, s.grupo_id, s.solicitante_codigo, s.solicitante_nombre,
                   s.oficio, s.descripcion, s.estado, s.created_at,
                   s.asignada_a_codigo, s.asignada_a_nombre, s.destino,
                   s.proximidad_codigo, s.proximidad_nombre, s.proximidad_cp,
                   s.proximidad_zona, s.proximidad_estado
            FROM solicitudes s JOIN grupos g ON g.id = s.grupo_id
            WHERE s.estado = 'pendiente'
              AND COALESCE(s.proximidad_estado, '') != 'pendiente_aprobacion'
              AND TRIM(CAST(s.solicitante_codigo AS TEXT)) != TRIM(?)
              AND (
                   TRIM(CAST(s.asignada_a_codigo AS TEXT)) = TRIM(?)
                   OR (
                       LOWER(TRIM(COALESCE(g.provincia, ''))) = LOWER(TRIM(?))
                       AND s.destino = 'buscando_ayuda'
                       AND TRIM(COALESCE(CAST(s.asignada_a_codigo AS TEXT), '')) = ''
                   )
              )
            ORDER BY s.created_at DESC
            """,
            (codigo, codigo, provincia),
        )
        return [dict(r) for r in cursor.fetchall()]

    def _listar_historial_visible(
        self, cursor, codigo: str, limite: int, extra_cols: str,
        provincia: Optional[str] = None, grupo_id: Optional[int] = None,
    ) -> List[Dict[str, Any]]:
        if not str(codigo or "").strip():
            return []
        # La audiencia no se deduce del estado. Los registros sin destino
        # explícito y los ya asignados no se comparten con el territorio.
        alcance = (
            "LOWER(TRIM(COALESCE(g.provincia, ''))) = LOWER(TRIM(?))"
            if provincia is not None else "s.grupo_id = ?"
        )
        territorio = provincia if provincia is not None else grupo_id
        cursor.execute(
            f"""
            SELECT s.id, s.grupo_id, s.solicitante_codigo, s.solicitante_nombre,
                   s.oficio, s.descripcion, s.estado, s.created_at,
                   s.atendido_por_codigo, s.atendido_por_nombre, s.atendido_at{extra_cols}
            FROM solicitudes s LEFT JOIN grupos g ON g.id = s.grupo_id
            WHERE s.estado IN ('atendida', 'candidato_pendiente', 'contestada')
              AND (
                   TRIM(?) IN (
                       TRIM(COALESCE(CAST(s.solicitante_codigo AS TEXT), '')),
                       TRIM(COALESCE(CAST(s.asignada_a_codigo AS TEXT), '')),
                       TRIM(COALESCE(CAST(s.atendido_por_codigo AS TEXT), ''))
                   )
                   OR (
                       {alcance}
                       AND s.destino = 'buscando_ayuda'
                       AND TRIM(COALESCE(CAST(s.asignada_a_codigo AS TEXT), '')) = ''
                   )
              )
            ORDER BY s.created_at DESC LIMIT ?
            """,
            (codigo, territorio, limite),
        )
        return [dict(r) for r in cursor.fetchall()]

    def listar_historial_provincia(
        self, cursor, codigo: str, provincia: str, limite: int, extra_cols: str = ""
    ) -> List[Dict[str, Any]]:
        return self._listar_historial_visible(
            cursor, codigo, limite, extra_cols, provincia=provincia
        )

    def listar_activas_grupo_o_asignada(
        self, cursor, codigo: str, grupo_id: Any
    ) -> List[Dict[str, Any]]:
        cursor.execute(
            """
            SELECT id, grupo_id, solicitante_codigo, solicitante_nombre, oficio, descripcion, estado, created_at,
                   asignada_a_codigo, asignada_a_nombre, destino,
                   proximidad_codigo, proximidad_nombre, proximidad_cp, proximidad_zona, proximidad_estado
            FROM solicitudes
            WHERE estado = 'pendiente'
              AND TRIM(CAST(solicitante_codigo AS TEXT)) != TRIM(?)
              AND (
                TRIM(CAST(COALESCE(asignada_a_codigo, '') AS TEXT)) = TRIM(?)
                OR (
                  TRIM(CAST(COALESCE(asignada_a_codigo, '') AS TEXT)) = ''
                  AND grupo_id = ?
                  AND COALESCE(proximidad_estado, '') != 'pendiente_aprobacion'
                )
              )
            ORDER BY created_at DESC
            """,
            (codigo, codigo, grupo_id),
        )
        return [dict(r) for r in cursor.fetchall()]

    def listar_activas_grupo(
        self, cursor, codigo: str, grupo_id: Any
    ) -> List[Dict[str, Any]]:
        cursor.execute(
            """
            SELECT id, grupo_id, solicitante_codigo, solicitante_nombre, oficio, descripcion, estado, created_at
            FROM solicitudes
            WHERE grupo_id = ? AND estado = 'pendiente' AND solicitante_codigo != ?
            ORDER BY created_at DESC
            """,
            (grupo_id, codigo),
        )
        return [dict(r) for r in cursor.fetchall()]

    def listar_activas_asignadas(
        self, cursor, codigo: str
    ) -> List[Dict[str, Any]]:
        cursor.execute(
            """
            SELECT id, grupo_id, solicitante_codigo, solicitante_nombre, oficio, descripcion, estado, created_at,
                   asignada_a_codigo, asignada_a_nombre, destino,
                   proximidad_codigo, proximidad_nombre, proximidad_cp, proximidad_zona, proximidad_estado
            FROM solicitudes
            WHERE estado = 'pendiente'
              AND TRIM(CAST(COALESCE(asignada_a_codigo, '') AS TEXT)) = TRIM(?)
            ORDER BY created_at DESC
            """,
            (codigo,),
        )
        return [dict(r) for r in cursor.fetchall()]

    def listar_propias(
        self, cursor, grupo_id: Any, codigo: str, extra_cols: str = ""
    ) -> List[Dict[str, Any]]:
        cursor.execute(
            f"""
            SELECT id, grupo_id, solicitante_codigo, solicitante_nombre, oficio, descripcion, estado, created_at,
                   atendido_por_codigo, atendido_por_nombre, atendido_at{extra_cols}
            FROM solicitudes
            WHERE grupo_id = ? AND solicitante_codigo = ?
            ORDER BY created_at DESC
            """,
            (grupo_id, codigo),
        )
        return [dict(r) for r in cursor.fetchall()]

    def listar_historial_grupo(
        self, cursor, codigo: str, grupo_id: Any, limite: int, extra_cols: str = ""
    ) -> List[Dict[str, Any]]:
        return self._listar_historial_visible(
            cursor, codigo, limite, extra_cols, grupo_id=grupo_id
        )

    def listar_pendientes_por_cp(
        self, cursor, codigo_postal: str
    ) -> List[Dict[str, Any]]:
        cursor.execute(
            """
            SELECT s.id, s.grupo_id, s.solicitante_codigo, s.solicitante_nombre, s.oficio, s.descripcion,
                   s.estado, s.created_at, g.nombre AS grupo_nombre
            FROM solicitudes s
            JOIN grupos g ON g.id = s.grupo_id
            WHERE g.codigo_postal = ? AND g.estado = 'activo'
              AND COALESCE(g.tipo, 'territorial') = 'territorial'
              AND s.estado = 'pendiente'
            ORDER BY s.created_at DESC
            """,
            (codigo_postal,),
        )
        return [dict(r) for r in cursor.fetchall()]

    def listar_pendientes_por_grupo(
        self, cursor, grupo_id: int
    ) -> List[Dict[str, Any]]:
        cursor.execute(
            """
            SELECT s.id, s.grupo_id, s.solicitante_codigo, s.solicitante_nombre, s.oficio, s.descripcion,
                   s.estado, s.created_at, g.nombre AS grupo_nombre
            FROM solicitudes s
            JOIN grupos g ON g.id = s.grupo_id
            WHERE s.grupo_id = ? AND g.estado = 'activo' AND s.estado = 'pendiente'
            ORDER BY s.created_at DESC
            """,
            (int(grupo_id),),
        )
        return [dict(r) for r in cursor.fetchall()]

    def update_atendida(
        self, cursor, solicitud_id: int, codigo: str, nombre: str
    ) -> int:
        cursor.execute(
            """
            UPDATE solicitudes
            SET estado = 'atendida', atendido_por_codigo = ?, atendido_por_nombre = ?, atendido_at = CURRENT_TIMESTAMP
            WHERE id = ? AND estado = 'pendiente'
            """,
            (codigo, nombre, solicitud_id),
        )
        return cursor.rowcount

    def select_atendido_info(
        self, cursor, solicitud_id: int
    ) -> Optional[Tuple[Any, Any, Any, Any]]:
        cursor.execute(
            "SELECT id, estado, atendido_por_codigo, atendido_at FROM solicitudes WHERE id = ?",
            (solicitud_id,),
        )
        row = cursor.fetchone()
        return (row[0], row[1], row[2], row[3]) if row else None

    def update_atendida_admin(
        self, cursor, solicitud_id: int, codigo: str, nombre: str
    ) -> None:
        cursor.execute(
            """
            UPDATE solicitudes
            SET estado = 'atendida', atendido_por_codigo = ?, atendido_por_nombre = ?, atendido_at = CURRENT_TIMESTAMP
            WHERE id = ?
            """,
            (codigo, nombre, solicitud_id),
        )

    def update_rellenar_atendido_admin(
        self, cursor, solicitud_id: int, codigo: str, nombre: str
    ) -> None:
        cursor.execute(
            """
            UPDATE solicitudes
            SET atendido_por_codigo = ?, atendido_por_nombre = ?, atendido_at = COALESCE(atendido_at, CURRENT_TIMESTAMP)
            WHERE id = ?
            """,
            (codigo, nombre, solicitud_id),
        )

    def listar_admin_todas(self, cursor) -> List[Dict[str, Any]]:
        cursor.execute(
            """
            SELECT s.id, s.grupo_id, s.solicitante_codigo, s.solicitante_nombre, s.oficio, s.descripcion,
                   s.estado, s.atendido_por_codigo, s.atendido_por_nombre, s.created_at, s.atendido_at,
                   g.nombre AS grupo_nombre
            FROM solicitudes s
            LEFT JOIN grupos g ON g.id = s.grupo_id
            ORDER BY s.created_at DESC
            """
        )
        return [dict(r) for r in cursor.fetchall()]

    def contar_pendientes(self, cursor) -> int:
        cursor.execute(
            "SELECT COUNT(*) FROM solicitudes WHERE estado = 'pendiente'"
        )
        return cursor.fetchone()[0] or 0

    def contar_enviadas_por_estado(
        self, cursor, codigo: str, estado: str
    ) -> int:
        cursor.execute(
            "SELECT COUNT(*) FROM solicitudes WHERE solicitante_codigo = ? AND estado = ?",
            (codigo, estado),
        )
        return cursor.fetchone()[0] or 0

    def listar_ids_candidatos_vencidos(self, cursor, horas: int) -> List[int]:
        # Literal en SQL: datetime('now', ?) no se traduce en Postgres y tumba el GET.
        horas = max(1, int(horas))
        cursor.execute(
            f"""
            SELECT id FROM solicitudes
            WHERE estado = 'candidato_pendiente'
              AND candidato_at IS NOT NULL
              AND datetime(candidato_at) <= datetime('now', '-{horas} hours')
            """
        )
        return [int(r[0]) for r in cursor.fetchall()]

    def revertir_candidato_a_pendiente(self, cursor, solicitud_id: int) -> int:
        cursor.execute(
            """
            UPDATE solicitudes
            SET estado = 'pendiente',
                candidato_por_codigo = NULL,
                candidato_por_nombre = NULL,
                candidato_at = NULL
            WHERE id = ? AND estado = 'candidato_pendiente'
            """,
            (int(solicitud_id),),
        )
        return cursor.rowcount
