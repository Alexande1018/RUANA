"""Ajuste manual de score por un admin (30 nov 2026).

Caso de uso: medida excepcional para subir a un score objetivo a aliados
concretos. Reutiliza ``score_service.aplicar_cambio_score`` (mismo historial
``score_movimientos``) con dos diferencias explícitas, solo en este camino:

* ``respetar_tope_diario=False``: el tope ±10/día no recorta el ajuste.
* ``notificar=False``: no crea notificación al aliado ni aviso al grupo.

Reglas:
* Solo sube. Si el aliado ya está en el objetivo o por encima, no hace nada
  (idempotente: repetir la misma llamada da delta 0).
* No toca a aliados en competencia activa (el resultado se decide por score).
* Si tras el ajuste queda >= umbral de competencia y tenía una competencia
  pendiente, la cancela en la MISMA transacción (CompetenciaRepo.cancelar_pendiente,
  la misma consulta que usa competencia_service._cancelar_competencia_pendiente).
* ``dry_run`` no escribe nada.
* Deja traza en ``eventos_sistema`` (tipo ``score_ajuste_admin``) con el admin.
"""
from __future__ import annotations

import logging
import zlib
from datetime import datetime, timezone
from typing import Any, Dict, Optional

from core.repositories.competencia_repo import CompetenciaRepo
from core.repositories.score_repo import ScoreRepo
from core.services import score_service

logger = logging.getLogger(__name__)

TIPO_MOVIMIENTO = "ajuste_admin"
TIPO_EVENTO = "score_ajuste_admin"
MOTIVO_MIN = 3
MOTIVO_MAX = 200


class AjusteScoreError(ValueError):
    """Error de validación o de estado con código HTTP sugerido."""

    def __init__(self, message: str, http: int = 400, code: str = "invalido"):
        super().__init__(message)
        self.http = http
        self.code = code


def validar_payload(data: Any) -> Dict[str, Any]:
    """Valida ``{score_objetivo, motivo, dry_run}``. dry_run es True si falta."""
    if not isinstance(data, dict):
        raise AjusteScoreError("El cuerpo debe ser un JSON con score_objetivo y motivo", code="json_requerido")
    obj = data.get("score_objetivo")
    if isinstance(obj, bool) or not isinstance(obj, int):
        raise AjusteScoreError("score_objetivo debe ser un número entero", code="score_objetivo_invalido")
    if obj < score_service._SCORE_MIN or obj > score_service._SCORE_MAX:
        raise AjusteScoreError(
            f"score_objetivo debe estar entre {score_service._SCORE_MIN} y {score_service._SCORE_MAX}",
            code="score_objetivo_fuera_de_rango",
        )
    motivo = data.get("motivo")
    if not isinstance(motivo, str) or len(motivo.strip()) < MOTIVO_MIN:
        raise AjusteScoreError(
            f"motivo es obligatorio (mínimo {MOTIVO_MIN} caracteres)", code="motivo_requerido"
        )
    motivo = " ".join(motivo.split())
    if len(motivo) > MOTIVO_MAX:
        raise AjusteScoreError(f"motivo admite como máximo {MOTIVO_MAX} caracteres", code="motivo_largo")
    dry_run = data.get("dry_run", True)
    if not isinstance(dry_run, bool):
        raise AjusteScoreError("dry_run debe ser true o false", code="dry_run_invalido")
    return {"score_objetivo": int(obj), "motivo": motivo, "dry_run": dry_run}


def _bloquear_aliado(cursor, db, codigo: str) -> None:
    """Serializa ajustes del mismo aliado entre procesos (dentro del proceso ya está db._lock)."""
    if getattr(db, "backend", "") == "postgres":
        clave = zlib.crc32(f"ruana-score-ajuste:{codigo}".encode("utf-8")) & 0x7FFFFFFF
        cursor.execute("SELECT pg_advisory_xact_lock(?)", (int(clave),))
        # Bloqueo de fila: cualquier otro cambio de score espera a nuestro commit.
        cursor.execute("SELECT score FROM aliados WHERE codigo = ? FOR UPDATE", (codigo,))
        cursor.fetchall()
        return
    cursor.execute("BEGIN IMMEDIATE")


def _estado_aliado(cursor, codigo: str) -> Optional[str]:
    cursor.execute("SELECT estado FROM aliados WHERE codigo = ?", (codigo,))
    row = cursor.fetchone()
    if not row:
        return None
    val = row["estado"] if hasattr(row, "keys") else row[0]
    return str(val or "").strip().lower()


def ajustar_score_admin(
    db,
    codigo: str,
    score_objetivo: int,
    motivo: str,
    admin_codigo: Optional[str] = None,
    dry_run: bool = True,
) -> Dict[str, Any]:
    """Lleva el score del aliado a ``score_objetivo`` con un único movimiento.

    Devuelve dict ``status=success`` o lanza ``AjusteScoreError`` (404/409/400).
    """
    codigo = (codigo or "").strip()
    if not codigo:
        raise AjusteScoreError("Código de aliado obligatorio", code="codigo_requerido")

    score_repo = ScoreRepo()
    comp_repo = CompetenciaRepo()
    umbral = db._get_umbral_competencia()

    with db._lock:
        conn = db._connect()
        try:
            cursor = conn.cursor()
            if not dry_run:
                _bloquear_aliado(cursor, db, codigo)

            estado = _estado_aliado(cursor, codigo)
            if estado is None:
                raise AjusteScoreError(f"Aliado {codigo} no encontrado", http=404, code="aliado_no_encontrado")
            if estado == "sistema":
                raise AjusteScoreError("No se ajusta el score de un aliado del sistema", http=409, code="aliado_sistema")

            score_actual = int(score_repo.obtener_score(cursor, codigo) or 0)
            delta = int(score_objetivo) - score_actual
            col_retador = db._columna_retador_competencia(cursor)
            en_activa = comp_repo.en_competencia_activa(cursor, col_retador, codigo)
            pendiente = comp_repo.tiene_pendiente(cursor, codigo)

            quedaria_sobre_umbral = umbral is not None and int(score_objetivo) >= int(umbral)
            base = {
                "status": "success",
                "codigo": codigo,
                "dry_run": bool(dry_run),
                "score_actual": score_actual,
                "score_objetivo": int(score_objetivo),
                "delta": delta,
                "estado_score_actual": score_service.score_a_estado(score_actual),
                "estado_score_objetivo": score_service.score_a_estado(score_objetivo),
                "umbral_competencia": umbral,
                "cruza_umbral": bool(
                    umbral is not None and score_actual < int(umbral) <= int(score_objetivo)
                ),
                "competencia_activa": en_activa,
                "competencia_pendiente": pendiente,
                "cancelaria_competencia_pendiente": bool(delta > 0 and pendiente and quedaria_sobre_umbral),
                "aplicado": 0,
                "score_final": score_actual,
                "competencia_pendiente_cancelada": False,
            }

            if delta <= 0:
                base["cancelaria_competencia_pendiente"] = False
                base["accion"] = "sin_cambios"
                base["message"] = (
                    "El aliado ya tiene ese score; no se hace nada."
                    if delta == 0
                    else "El aliado ya está por encima del objetivo; este ajuste solo sube, no se hace nada."
                )
                conn.rollback()
                return base

            if en_activa:
                raise AjusteScoreError(
                    "El aliado está en una competencia activa: su resultado se decide por score, "
                    "no se ajusta a mano.",
                    http=409,
                    code="competencia_activa",
                )

            if dry_run:
                base["accion"] = "simulado"
                base["message"] = f"Simulación: el score pasaría de {score_actual} a {score_objetivo} ({delta:+d})."
                conn.rollback()
                return base

            hoy = datetime.now(timezone.utc).strftime("%Y-%m-%d")
            motivo_mov = f"{TIPO_MOVIMIENTO}_{hoy}: {motivo}"[:255]
            res = score_service.aplicar_cambio_score(
                cursor,
                codigo_aliado=codigo,
                delta=delta,
                motivo=motivo_mov,
                repo=score_repo,
                respetar_tope_diario=False,
                notificar=False,
            )
            if res.get("status") != "success" or int(res.get("aplicado") or 0) != delta:
                raise RuntimeError(f"Ajuste de score incompleto: {res}")
            score_final = int(res["score_final"])

            cancelada = False
            if pendiente and umbral is not None and score_final >= int(umbral):
                cancelada = bool(comp_repo.cancelar_pendiente(cursor, codigo))
                if cancelada:
                    db._insert_evento_sistema(
                        cursor,
                        "competencia_pendiente_cancelada",
                        f"Pendiente cancelada para {codigo}: score_ajuste_admin",
                        "admin",
                        admin_codigo or None,
                        {"aliado_codigo": codigo, "motivo": "score_ajuste_admin"},
                    )

            db._insert_evento_sistema(
                cursor,
                TIPO_EVENTO,
                f"Score de {codigo} ajustado por admin de {score_actual} a {score_final} ({delta:+d})",
                "admin",
                admin_codigo or None,
                {
                    "aliado_codigo": codigo,
                    "score_anterior": score_actual,
                    "score_final": score_final,
                    "delta": delta,
                    "motivo": motivo,
                    "movimiento_id": res.get("movimiento_id"),
                    "competencia_pendiente_cancelada": cancelada,
                    "tope_diario_omitido": True,
                },
            )
            conn.commit()
        except Exception:
            try:
                conn.rollback()
            except Exception:
                pass
            raise
        finally:
            conn.close()

    logger.info(
        "[RUANA][SCORE_AJUSTE_ADMIN] %s %s -> %s por %s", codigo, score_actual, score_final, admin_codigo
    )
    base.update(
        {
            "accion": "aplicado",
            "aplicado": delta,
            "score_final": score_final,
            "movimiento_id": res.get("movimiento_id"),
            "competencia_pendiente_cancelada": cancelada,
            "cancelaria_competencia_pendiente": cancelada,
            "estado_score_final": score_service.score_a_estado(score_final),
            "message": f"Score ajustado de {score_actual} a {score_final} ({delta:+d}).",
        }
    )
    return base
