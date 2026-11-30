"""Avisos ligados a un contacto RUANA (negociación guiada).

* Quién puede recibir avisos (app y correo): misma regla para todos los avisos
  de contacto, incluido el de «Puedo ayudar» de la solicitud semanal.
* Recordatorio único a las 24 h si un contacto sigue en «iniciado» sin ningún
  mensaje ni paso de negociación. Se lanza desde el motor periódico (cron) o a
  mano por admin; nunca desde una petición de aliado.

No toca Score, pagos, comisiones ni competencias.
"""

from __future__ import annotations

import logging
from datetime import date, datetime, timedelta, timezone
from typing import Any, Dict, List, Optional, Tuple

from core.services import notificacion_service

logger = logging.getLogger(__name__)

# Aliados que no deben recibir avisos: cuentas del sistema y aliados fuera
# (baja, expulsión o suspensión). Igual criterio que el resto del código.
ESTADOS_SIN_AVISOS = frozenset(
    {"sistema", "inactivo", "expulsado", "suspendido_temporal"}
)

TIPO_RECORDATORIO = "contacto_recordatorio_24h"
CLAVE_RECORDATORIO = "contacto_recordatorio_24h:{contacto_id}:{codigo}"
HORAS_RECORDATORIO = 24
# Solo contactos recientes: un contacto parado hace semanas no se resucita.
DIAS_MAX_RECORDATORIO = 7
LIMITE_POR_EJECUCION = 50


def _ahora_utc() -> datetime:
    return datetime.now(timezone.utc)


def _row_get(row: Any, key: str, idx: int) -> Any:
    if row is None:
        return None
    if isinstance(row, dict):
        return row.get(key)
    try:
        return row[key]
    except Exception:
        return row[idx]


def _nombre_visible(nombre: Any) -> str:
    return (str(nombre or "")).strip() or "Un aliado"


def url_contacto(contacto_id: Any) -> str:
    """Enlace directo al chat guiado de un contacto (/aliado?contacto_id=N)."""
    from core.settings import get_settings

    base = (get_settings().public_app_url or "https://ruana-4293f.web.app").rstrip("/")
    return f"{base}/aliado?contacto_id={int(contacto_id)}"


def _tiene_baja_pendiente(cursor, codigo: str) -> bool:
    try:
        cursor.execute(
            "SELECT 1 FROM solicitudes_baja_aliado "
            "WHERE TRIM(CAST(codigo_aliado AS TEXT)) = ? "
            "AND estado IN ('pendiente', 'en_revision') LIMIT 1",
            (codigo,),
        )
        return cursor.fetchone() is not None
    except Exception:
        return False


def destinatario_avisos(db, codigo: str) -> Dict[str, Any]:
    """Datos para avisar a un aliado.

    Devuelve {'app': bool, 'email': str, 'nombre': str, 'oficio': str}.
    - Sin avisos (ni app ni correo) si el aliado no existe o está en un estado
      sin avisos (sistema, baja, expulsado, suspendido).
    - Sin correo si no tiene email o si ha pedido la baja (pendiente).
    """
    out = {"app": False, "email": "", "nombre": "", "oficio": ""}
    codigo = (codigo or "").strip()
    if not codigo:
        return out
    conn = None
    with db._lock:
        try:
            conn = db._connect()
            cursor = conn.cursor()
            cursor.execute(
                "SELECT nombre, email, estado, oficio FROM aliados "
                "WHERE TRIM(CAST(codigo AS TEXT)) = ? LIMIT 1",
                (codigo,),
            )
            row = cursor.fetchone()
            if not row:
                return out
            estado = str(_row_get(row, "estado", 2) or "").strip().lower()
            out["nombre"] = str(_row_get(row, "nombre", 0) or "").strip()
            out["oficio"] = str(_row_get(row, "oficio", 3) or "").strip()
            if estado in ESTADOS_SIN_AVISOS:
                return out
            out["app"] = True
            email = str(_row_get(row, "email", 1) or "").strip()
            if email and "@" in email and not _tiene_baja_pendiente(cursor, codigo):
                out["email"] = email
            return out
        except Exception:
            logger.exception("[RUANA][AVISO_CONTACTO] No se pudo leer el destinatario %s", codigo)
            return out
        finally:
            if conn is not None:
                try:
                    conn.close()
                except Exception:
                    pass


def asegurar_clave_unica(db) -> None:
    """Índice único de notificaciones (idempotente); un fallo no rompe el aviso."""
    try:
        fn = getattr(db, "_migrar_notificaciones_clave_unica", None)
        if not fn:
            return
        with db._lock:
            conn = db._connect()
            try:
                fn(conn, conn.cursor())
                conn.commit()
            finally:
                conn.close()
    except Exception:
        logger.exception("[RUANA][AVISO_CONTACTO] No se pudo asegurar clave_unica")


def enviar_correo(email: str, asunto: str, cuerpo: str, contexto: str) -> bool:
    if not email:
        return False
    from core import email_service

    try:
        return bool(email_service.enviar_correo_aliado(email, asunto, cuerpo, contexto=contexto))
    except Exception:
        logger.exception("[RUANA][AVISO_CONTACTO] Fallo enviando correo %s", contexto)
        return False


# --------------------------------------------------------------------------
# Recordatorio 24 h
# --------------------------------------------------------------------------


def _parse_ts(valor: Any) -> Optional[datetime]:
    if valor is None or valor == "":
        return None
    if isinstance(valor, datetime):
        dt = valor
    else:
        txt = str(valor).strip().replace("T", " ")
        if txt.endswith("Z"):
            txt = txt[:-1] + "+00:00"
        dt = None
        for fmt in ("%Y-%m-%d %H:%M:%S.%f%z", "%Y-%m-%d %H:%M:%S%z",
                    "%Y-%m-%d %H:%M:%S.%f", "%Y-%m-%d %H:%M:%S", "%Y-%m-%d"):
            try:
                dt = datetime.strptime(txt, fmt)
                break
            except ValueError:
                continue
        if dt is None:
            try:
                dt = datetime.fromisoformat(txt)
            except ValueError:
                return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt


def _solicitud_cerrada(estado: Any, expira_at: Any, hoy: date) -> bool:
    if str(estado or "").strip().lower() != "activa":
        return True
    exp = str(expira_at or "").strip()[:10]
    if exp:
        try:
            return date.fromisoformat(exp) < hoy
        except ValueError:
            return False
    return False


def _candidatos(db, ahora: datetime, horas: int, dias_max: int) -> List[Dict[str, Any]]:
    """Contactos en 'iniciado', sin mensajes ni pasos de negociación, sin ocultar."""
    conn = None
    with db._lock:
        try:
            conn = db._connect()
            cursor = conn.cursor()
            cursor.execute(
                """
                SELECT c.id, c.solicitante_codigo, c.profesional_codigo,
                       c.servicio, c.creado_en
                FROM contactos_ruana c
                WHERE c.estado = 'iniciado'
                  AND NOT EXISTS (SELECT 1 FROM chat_mensajes m WHERE m.contacto_id = c.id)
                  AND NOT EXISTS (SELECT 1 FROM negociacion_eventos e WHERE e.contacto_id = c.id)
                  AND NOT EXISTS (SELECT 1 FROM contacto_panel_oculto o WHERE o.contacto_id = c.id)
                ORDER BY c.id DESC
                LIMIT 500
                """
            )
            filas = cursor.fetchall() or []
            limite_antiguo = ahora - timedelta(days=dias_max)
            limite_reciente = ahora - timedelta(hours=horas)
            out: List[Dict[str, Any]] = []
            for row in filas:
                creado = _parse_ts(_row_get(row, "creado_en", 4))
                if creado is None or creado > limite_reciente or creado < limite_antiguo:
                    continue
                out.append(
                    {
                        "id": int(_row_get(row, "id", 0)),
                        "solicitante_codigo": str(_row_get(row, "solicitante_codigo", 1) or "").strip(),
                        "profesional_codigo": str(_row_get(row, "profesional_codigo", 2) or "").strip(),
                        "servicio": str(_row_get(row, "servicio", 3) or "").strip(),
                        "creado_en": creado.isoformat(),
                    }
                )
            if not out:
                return out
            # Si el contacto nace de una solicitud semanal, la solicitud debe seguir abierta.
            hoy = ahora.date()
            ids = [c["id"] for c in out]
            placeholders = ",".join("?" for _ in ids)
            try:
                cursor.execute(
                    f"""
                    SELECT r.contacto_id, s.estado, s.expira_at
                    FROM solicitudes_semanales_respuestas r
                    JOIN solicitudes_semanales s ON s.id = r.solicitud_semanal_id
                    WHERE r.contacto_id IN ({placeholders})
                    """,
                    tuple(ids),
                )
                cerrados = {
                    int(_row_get(r, "contacto_id", 0))
                    for r in (cursor.fetchall() or [])
                    if _solicitud_cerrada(_row_get(r, "estado", 1), _row_get(r, "expira_at", 2), hoy)
                }
            except Exception:
                logger.exception("[RUANA][AVISO_CONTACTO] No se pudo cruzar con solicitudes semanales")
                cerrados = set(ids)  # ante la duda, no recordar
            return [c for c in out if c["id"] not in cerrados]
        finally:
            if conn is not None:
                try:
                    conn.close()
                except Exception:
                    pass


def _textos_recordatorio(rol: str, otro_nombre: str, servicio: str, enlace: str, saludo: str) -> Dict[str, str]:
    otro = _nombre_visible(otro_nombre)
    serv = (servicio or "").strip()
    sobre = f" por {serv}" if serv else ""
    if rol == "solicitante":
        titulo = "Tu negociación sigue sin empezar"
        mensaje = (
            f"{otro} se ofreció a ayudarte con tu solicitud{sobre} y todavía no habéis "
            "hablado. Entra y abre la negociación."
        )
    else:
        titulo = "Tu negociación sigue sin empezar"
        mensaje = (
            f"Te ofreciste a ayudar a {otro}{sobre} y todavía no habéis hablado. "
            "Entra y abre la negociación."
        )
    asunto = f"Tu negociación con {otro} sigue sin empezar"
    cuerpo = (
        f"Hola, {_nombre_visible(saludo)}.\n\n"
        f"{mensaje}\n\n"
        f"{enlace}\n\n"
        "Si ya no te interesa, puedes cerrar el chat desde la app.\n\n"
        "Equipo RUANA."
    )
    return {"titulo": titulo, "mensaje": mensaje, "asunto": asunto, "cuerpo": cuerpo}


def _recordar_parte(db, contacto: Dict[str, Any], rol: str, nombres: Dict[str, str]) -> Tuple[str, bool]:
    codigo = contacto["solicitante_codigo"] if rol == "solicitante" else contacto["profesional_codigo"]
    otro = contacto["profesional_codigo"] if rol == "solicitante" else contacto["solicitante_codigo"]
    dest = destinatario_avisos(db, codigo)
    if not dest["app"]:
        return "omitido", False
    enlace = url_contacto(contacto["id"])
    textos = _textos_recordatorio(
        rol, nombres.get(otro, ""), contacto.get("servicio") or "", enlace, dest["nombre"]
    )
    estado = notificacion_service.crear_notificacion_aliado_unica(
        db,
        codigo,
        TIPO_RECORDATORIO,
        textos["titulo"],
        textos["mensaje"],
        metadata={
            "contacto_id": int(contacto["id"]),
            "rol": rol,
            "origen": TIPO_RECORDATORIO,
            "enlace": enlace,
        },
        clave_unica=CLAVE_RECORDATORIO.format(contacto_id=int(contacto["id"]), codigo=codigo),
    )
    if estado != "created":
        return estado, False
    enviado = enviar_correo(dest["email"], textos["asunto"], textos["cuerpo"], TIPO_RECORDATORIO)
    return estado, enviado


def enviar_recordatorios_contactos_parados(
    db,
    ahora: Optional[datetime] = None,
    horas: int = HORAS_RECORDATORIO,
    dias_max: int = DIAS_MAX_RECORDATORIO,
    limite: int = LIMITE_POR_EJECUCION,
    dry_run: bool = False,
) -> Dict[str, Any]:
    """Un recordatorio (app + correo) a cada parte, una sola vez por contacto."""
    ahora = ahora or _ahora_utc()
    if ahora.tzinfo is None:
        ahora = ahora.replace(tzinfo=timezone.utc)
    try:
        candidatos = _candidatos(db, ahora, horas, dias_max)[: max(0, int(limite))]
    except Exception:
        logger.exception("[RUANA][AVISO_CONTACTO] Fallo buscando contactos parados")
        return {"status": "error", "message": "No se pudieron buscar contactos parados"}
    if dry_run:
        return {
            "status": "success",
            "dry_run": True,
            "contactos": [c["id"] for c in candidatos],
            "total": len(candidatos),
        }
    if candidatos:
        asegurar_clave_unica(db)
    nombres: Dict[str, str] = {}
    for c in candidatos:
        for cod in (c["solicitante_codigo"], c["profesional_codigo"]):
            if cod and cod not in nombres:
                nombres[cod] = destinatario_avisos(db, cod)["nombre"]
    avisos = 0
    correos = 0
    detalle = []
    for c in candidatos:
        fila = {"contacto_id": c["id"]}
        for rol in ("solicitante", "profesional"):
            try:
                estado, enviado = _recordar_parte(db, c, rol, nombres)
            except Exception:
                logger.exception("[RUANA][AVISO_CONTACTO] Fallo recordando contacto %s (%s)", c["id"], rol)
                estado, enviado = "error", False
            fila[rol] = estado
            if estado == "created":
                avisos += 1
            if enviado:
                correos += 1
        detalle.append(fila)
    return {
        "status": "success",
        "dry_run": False,
        "total": len(candidatos),
        "avisos_app": avisos,
        "correos": correos,
        "detalle": detalle,
    }
