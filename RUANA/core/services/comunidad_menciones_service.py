"""Entre aliados: menciones @ y bienvenida automática al alta.

* Menciones: ``@Nombre``, ``@NombreApellido`` o ``@12345`` (código). Se resuelven
  contra aliados activos; si el nombre de pila lo comparten varios, esa mención
  no avisa a nadie (hay que usar apellido o código). Se guardan en
  ``ruana_community_mentions``.
* Aviso al mencionado: notificación en Inicio (``comunidad_mencion``, una por
  mensaje y aliado) y un correo como mucho cada 24 h por aliado. Se respeta
  ``notification_mode`` (``off`` y ``official`` no avisan) y las mismas reglas
  de destinatario que el resto de avisos (sin cuentas sistema/baja/suspendidas,
  sin correo con baja pendiente).
* Bienvenida: al quedar activo un aliado, la cuenta configurada (por defecto
  81366) publica en la sala general un saludo que le menciona. Una sola vez
  por aliado; sin backfill (solo se llama desde las altas/activaciones).

No toca Score, comisiones, pagos ni RLS.
"""
from __future__ import annotations

import logging
import random
import re
import sqlite3
import unicodedata
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional

logger = logging.getLogger("ruana.comunidad")

ESTADOS_ACTIVOS = ("activo", "estable", "destacado", "elite", "élite")
TIPO_MENCION = "comunidad_mencion"
CLAVE_MENCION = "comunidad_mencion:{message_id}:{codigo}"
# Una persona no puede disparar avisos a media comunidad con un mensaje.
MAX_AVISOS_POR_MENSAJE = 5
HORAS_TOPE_CORREO = 24
# Cuentas de prueba: no reciben bienvenida automática.
SIN_BIENVENIDA = frozenset({"18001", "58848"})
AUTOR_BIENVENIDA_POR_DEFECTO = "81366"

_TOKEN_RE = re.compile(r"(?<![\w@])@([^\W_]{2,40})", re.UNICODE)

# --------------------------------------------------------------------------
# Utilidades
# --------------------------------------------------------------------------


def _run(db, fn):
    with db._lock:
        conn = db._connect()
        try:
            if getattr(db, "backend", "sqlite") == "sqlite":
                conn.row_factory = sqlite3.Row
            return fn(conn, conn.cursor())
        finally:
            conn.close()


def _get(row: Any, key: str, idx: int) -> Any:
    if row is None:
        return None
    if isinstance(row, dict):
        return row.get(key)
    try:
        return row[key]
    except Exception:
        return row[idx]


def normalizar(texto: Any) -> str:
    """Minúsculas, sin tildes y sin nada que no sea letra o número."""
    t = unicodedata.normalize("NFKD", str(texto or ""))
    t = "".join(c for c in t if not unicodedata.combining(c))
    return re.sub(r"[^0-9a-z]", "", t.lower())


def _capitalizar(palabra: str) -> str:
    p = (palabra or "").strip()
    return p[:1].upper() + p[1:].lower() if p else ""


def nombre_de_pila(nombre: Any) -> str:
    partes = str(nombre or "").split()
    return _capitalizar(partes[0]) if partes else ""


def _palabras(nombre: Any) -> List[str]:
    return [p for p in re.split(r"\s+", str(nombre or "").strip()) if p]


def extraer_tokens(texto: str) -> List[str]:
    vistos, out = set(), []
    for m in _TOKEN_RE.finditer(texto or ""):
        tok = m.group(1)
        clave = normalizar(tok)
        if clave and clave not in vistos:
            vistos.add(clave)
            out.append(tok)
    return out


# --------------------------------------------------------------------------
# Resolución de menciones
# --------------------------------------------------------------------------


def listar_activos(db) -> List[Dict[str, Any]]:
    marcadores = ",".join("?" for _ in ESTADOS_ACTIVOS)

    def q(conn, cur):
        cur.execute(
            "SELECT codigo, nombre, oficio, codigo_postal FROM aliados "
            f"WHERE LOWER(TRIM(COALESCE(estado, ''))) IN ({marcadores})",
            ESTADOS_ACTIVOS,
        )
        out = []
        for r in cur.fetchall() or []:
            codigo = str(_get(r, "codigo", 0) or "").strip()
            if codigo:
                out.append({
                    "codigo": codigo,
                    "nombre": str(_get(r, "nombre", 1) or "").strip(),
                    "oficio": str(_get(r, "oficio", 2) or "").strip(),
                    "codigo_postal": str(_get(r, "codigo_postal", 3) or "").strip(),
                })
        return out

    return _run(db, q)


def _claves(aliado: Dict[str, Any]) -> Dict[str, str]:
    pal = _palabras(aliado.get("nombre"))
    return {
        "pila": normalizar(pal[0]) if pal else "",
        "pila_apellido": normalizar("".join(pal[:2])) if len(pal) >= 2 else "",
        "completo": normalizar("".join(pal)) if pal else "",
    }


def resolver_token(token: str, activos: List[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    """Devuelve el aliado al que apunta ``token`` o None (desconocido o ambiguo)."""
    t = normalizar(token)
    if not t:
        return None
    if t.isdigit():
        hits = [a for a in activos if a["codigo"] == t]
        return hits[0] if len(hits) == 1 else None
    largos = [a for a in activos if t in {_claves(a)["pila_apellido"], _claves(a)["completo"]} - {""}]
    if len(largos) == 1:
        return largos[0]
    if len(largos) > 1:
        return None
    pila = [a for a in activos if _claves(a)["pila"] == t]
    return pila[0] if len(pila) == 1 else None


def token_para(aliado: Dict[str, Any], activos: List[Dict[str, Any]]) -> str:
    """Token más corto que resuelve sin ambigüedad a ``aliado`` (sin la @)."""
    pal = _palabras(aliado.get("nombre"))
    candidatos = []
    if pal:
        candidatos.append(_capitalizar(pal[0]))
    if len(pal) >= 2:
        candidatos.append(_capitalizar(pal[0]) + _capitalizar(pal[1]))
    for c in candidatos:
        hit = resolver_token(c, activos)
        if hit and hit["codigo"] == aliado["codigo"] and _TOKEN_RE.fullmatch("@" + c):
            return c
    return aliado["codigo"]


def resolver_menciones(texto: str, activos: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    out, vistos = [], set()
    for tok in extraer_tokens(texto):
        a = resolver_token(tok, activos)
        if a and a["codigo"] not in vistos:
            vistos.add(a["codigo"])
            out.append({"token": tok, "codigo": a["codigo"], "nombre": a["nombre"]})
    return out


def menciones_de_mensajes(db, message_ids: Iterable[int]) -> Dict[int, List[Dict[str, str]]]:
    ids = [int(i) for i in message_ids if i]
    if not ids:
        return {}
    marcadores = ",".join("?" for _ in ids)

    def q(conn, cur):
        cur.execute(
            f"SELECT message_id, aliado_codigo, token FROM ruana_community_mentions "
            f"WHERE message_id IN ({marcadores}) ORDER BY id",
            tuple(ids),
        )
        out: Dict[int, List[Dict[str, str]]] = {}
        for r in cur.fetchall() or []:
            out.setdefault(int(_get(r, "message_id", 0)), []).append(
                {"codigo": str(_get(r, "aliado_codigo", 1)), "token": str(_get(r, "token", 2) or "")}
            )
        return out

    return _run(db, q)


def buscar_miembros(db, q: str, excluir: str = "", limite: int = 8) -> List[Dict[str, str]]:
    """Autocompletado: aliados activos cuyo nombre empieza por ``q``."""
    t = normalizar(q)
    activos = listar_activos(db)
    out = []
    for a in activos:
        if a["codigo"] == excluir:
            continue
        pal = [normalizar(p) for p in _palabras(a["nombre"])]
        if t and not (any(p.startswith(t) for p in pal) or a["codigo"].startswith(t)):
            continue
        out.append(a)
    out.sort(key=lambda a: normalizar(a["nombre"]))
    return [
        {
            "token": token_para(a, activos),
            "nombre": " ".join(_capitalizar(p) for p in _palabras(a["nombre"])),
            "oficio": a["oficio"],
            "zona": zona_de_cp(a["codigo_postal"]),
        }
        for a in out[: max(1, min(limite, 10))]
    ]


# --------------------------------------------------------------------------
# Avisos
# --------------------------------------------------------------------------


def _modo_avisos(cur, codigo: str) -> str:
    cur.execute(
        "SELECT notification_mode FROM ruana_community_member_settings WHERE aliado_codigo = ?",
        (codigo,),
    )
    row = cur.fetchone()
    return str(_get(row, "notification_mode", 0) or "mentions") if row else "mentions"


def _reservar_correo(db, codigo: str) -> bool:
    """Toma el hueco de correo de 24 h del aliado. True si se puede enviar."""
    pg = getattr(db, "backend", "sqlite") == "postgres"
    hace = (
        f"CURRENT_TIMESTAMP - INTERVAL '{HORAS_TOPE_CORREO} hours'"
        if pg
        else f"datetime('now', '-{HORAS_TOPE_CORREO} hours')"
    )

    def q(conn, cur):
        cur.execute(
            "INSERT INTO ruana_community_member_settings (aliado_codigo) VALUES (?) "
            "ON CONFLICT(aliado_codigo) DO NOTHING",
            (codigo,),
        )
        cur.execute(
            "UPDATE ruana_community_member_settings SET last_mention_email_at = CURRENT_TIMESTAMP "
            f"WHERE aliado_codigo = ? AND (last_mention_email_at IS NULL OR last_mention_email_at < {hace})",
            (codigo,),
        )
        ok = cur.rowcount == 1
        conn.commit()
        return ok

    return bool(_run(db, q))


def _liberar_correo(db, codigo: str) -> None:
    _run(db, lambda conn, cur: (cur.execute(
        "UPDATE ruana_community_member_settings SET last_mention_email_at = NULL WHERE aliado_codigo = ?",
        (codigo,),
    ), conn.commit()))


def url_mensaje(message_id: int) -> str:
    from core.settings import get_settings

    base = (get_settings().public_app_url or "https://ruana-4293f.web.app").rstrip("/")
    return f"{base}/aliado.html#comunidad?m={int(message_id)}"


def _extracto(texto: str, n: int = 160) -> str:
    t = re.sub(r"\s+", " ", texto or "").strip()
    return t if len(t) <= n else t[: n - 1].rstrip() + "…"


def avisar_mencion(db, message_id: int, codigo: str, autor_nombre: str, texto: str) -> Dict[str, Any]:
    """Aviso en Inicio (siempre que proceda) + correo con tope de 24 h."""
    from core.services import aviso_contacto_service, notificacion_service

    res = {"codigo": codigo, "aviso": "omitido", "correo": False}
    modo = _run(db, lambda conn, cur: _modo_avisos(cur, codigo))
    if modo in ("off", "official"):
        res["aviso"] = "preferencia"
        return res
    dest = aviso_contacto_service.destinatario_avisos(db, codigo)
    if not dest.get("app"):
        res["aviso"] = "sin_avisos"
        return res
    autor = nombre_de_pila(autor_nombre) or "Un aliado"
    aviso_contacto_service.asegurar_clave_unica(db)
    estado = notificacion_service.crear_notificacion_aliado_unica(
        db,
        codigo,
        TIPO_MENCION,
        f"{autor} te ha nombrado en Entre aliados",
        _extracto(texto),
        metadata={"message_id": int(message_id), "autor": autor, "enlace": f"#comunidad?m={int(message_id)}"},
        clave_unica=CLAVE_MENCION.format(message_id=int(message_id), codigo=codigo),
    )
    res["aviso"] = estado
    if estado != "created":
        return res
    _run(db, lambda conn, cur: (cur.execute(
        "UPDATE ruana_community_mentions SET notified_at = CURRENT_TIMESTAMP WHERE message_id = ? AND aliado_codigo = ?",
        (int(message_id), codigo),
    ), conn.commit()))
    email = dest.get("email") or ""
    if not email:
        return res
    if not _reservar_correo(db, codigo):
        res["correo"] = "tope_24h"
        return res
    nombre = nombre_de_pila(dest.get("nombre")) or "Hola"
    asunto = f"{autor} te ha nombrado en el chat de RUANA"
    cuerpo = (
        f"Hola, {nombre}:\n\n"
        f"{autor} te ha nombrado en Entre aliados, el chat de RUANA:\n\n"
        f"«{_extracto(texto, 280)}»\n\n"
        f"Puedes verlo y contestar aquí:\n{url_mensaje(message_id)}\n\n"
        "Un saludo,\nRUANA"
    )
    enviado = aviso_contacto_service.enviar_correo(email, asunto, cuerpo, "comunidad_mencion")
    if enviado:
        _run(db, lambda conn, cur: (cur.execute(
            "UPDATE ruana_community_mentions SET email_sent_at = CURRENT_TIMESTAMP WHERE message_id = ? AND aliado_codigo = ?",
            (int(message_id), codigo),
        ), conn.commit()))
    else:
        _liberar_correo(db, codigo)
    res["correo"] = bool(enviado)
    return res


def procesar_menciones(db, message_id: int, autor_codigo: str, texto: str,
                       activos: Optional[List[Dict[str, Any]]] = None) -> List[Dict[str, Any]]:
    """Guarda las menciones nuevas de un mensaje y avisa a los mencionados.

    Nunca lanza: un fallo aquí no puede romper la publicación del mensaje.
    """
    try:
        activos = activos if activos is not None else listar_activos(db)
        menciones = resolver_menciones(texto, activos)
        if not menciones:
            return []
        nuevas: List[Dict[str, Any]] = []

        def guardar(conn, cur):
            for m in menciones:
                cur.execute(
                    "INSERT INTO ruana_community_mentions (message_id, aliado_codigo, token) VALUES (?, ?, ?) "
                    "ON CONFLICT(message_id, aliado_codigo) DO NOTHING",
                    (int(message_id), m["codigo"], m["token"]),
                )
                if cur.rowcount == 1:
                    nuevas.append(m)
            conn.commit()

        _run(db, guardar)
        autor = next((a for a in activos if a["codigo"] == autor_codigo), None)
        autor_nombre = (autor or {}).get("nombre") or ""
        resultados = []
        for m in [m for m in nuevas if m["codigo"] != autor_codigo][:MAX_AVISOS_POR_MENSAJE]:
            try:
                resultados.append(avisar_mencion(db, message_id, m["codigo"], autor_nombre, texto))
            except Exception:
                logger.exception("[RUANA][COMUNIDAD] Fallo avisando mención %s → %s", message_id, m["codigo"])
        return resultados
    except Exception:
        logger.exception("[RUANA][COMUNIDAD] Fallo procesando menciones del mensaje %s", message_id)
        return []


def marcar_mencion_vista(db, codigo: str, message_id: int) -> int:
    """Marca leída la notificación de mención de ese mensaje (si existe)."""
    def q(conn, cur):
        cur.execute(
            "UPDATE notificaciones_aliado SET leida = 1 WHERE TRIM(CAST(aliado_codigo AS TEXT)) = ? "
            "AND clave_unica = ? AND leida = 0",
            (codigo, CLAVE_MENCION.format(message_id=int(message_id), codigo=codigo)),
        )
        n = cur.rowcount
        conn.commit()
        return n

    try:
        return int(_run(db, q) or 0)
    except Exception:
        logger.warning("[RUANA][COMUNIDAD] No se pudo marcar la mención %s como vista", message_id, exc_info=True)
        return 0


# --------------------------------------------------------------------------
# Bienvenida automática
# --------------------------------------------------------------------------

_MUNICIPIOS: Optional[Dict[str, str]] = None
_MUNICIPIOS_PATH = Path(__file__).resolve().parents[2] / "config" / "cp_municipio_es.tsv"


def zona_de_cp(cp: Any) -> str:
    global _MUNICIPIOS
    if _MUNICIPIOS is None:
        datos: Dict[str, str] = {}
        try:
            for linea in _MUNICIPIOS_PATH.read_text(encoding="utf-8").splitlines():
                if linea and not linea.startswith("#") and "\t" in linea:
                    k, v = linea.split("\t", 1)
                    datos[k.strip()] = v.strip()
        except Exception:
            logger.warning("[RUANA][COMUNIDAD] No se pudo leer %s", _MUNICIPIOS_PATH, exc_info=True)
        _MUNICIPIOS = datos
    return _MUNICIPIOS.get(str(cp or "").strip(), "")


def _oficio_natural(oficio: Any) -> str:
    t = re.sub(r"\s+", " ", str(oficio or "")).strip()
    return t.lower()


# {m}: mención (@Nombre); {autor}: nombre de pila de quien firma;
# {oficio}: oficio en minúsculas; {Oficio}: igual con mayúscula inicial;
# {en_zona}: « en Móstoles» o vacío si no se conoce la población.
PLANTILLAS_BIENVENIDA = {
    "apuntado": "Buenas, {m}. Soy {autor}. He visto que te has apuntado: {oficio}{en_zona}. ¿Qué tipo de encargos sueles hacer?",
    "especialidad": "Hola, {m}. Soy {autor}. {Oficio}{en_zona}, ¿verdad? ¿En qué te sueles especializar?",
    "estos_dias": "{m}, qué bien verte por aquí. Soy {autor}. ¿Qué encargos te llegan más estos días?",
    "coger_pasar": "Hola, {m} 👋 Soy {autor}. Cuéntanos un poco: ¿qué encargos te gusta coger y cuáles prefieres pasar a otro?",
    "tiempo": "Buenas, {m}. Aquí {autor}. ¿Cuánto tiempo llevas en el oficio? Si te apetece, cuéntanos qué tipo de encargos haces{en_zona_por}.",
}


def componer_bienvenida(clave: str, mencion: str, autor: str, oficio: str, zona: str) -> str:
    plantilla = PLANTILLAS_BIENVENIDA[clave]
    oficio_txt = _oficio_natural(oficio) or "tu oficio"
    if not oficio:
        plantilla = plantilla.replace("{oficio}{en_zona}", "{zona_sola}").replace("{Oficio}{en_zona}, ¿verdad?", "¿Qué tal?")
    texto = plantilla.format(
        m="@" + mencion,
        autor=autor,
        oficio=oficio_txt,
        Oficio=oficio_txt[:1].upper() + oficio_txt[1:],
        en_zona=f" en {zona}" if zona else "",
        en_zona_por=f" por {zona}" if zona else "",
        zona_sola=f"de {zona}" if zona else "nuevo por aquí",
    )
    return re.sub(r"\s+", " ", texto).strip()


def _elegir_plantilla(cur) -> str:
    cur.execute("SELECT template FROM ruana_community_welcomes ORDER BY created_at DESC, aliado_codigo DESC LIMIT 1")
    row = cur.fetchone()
    ultima = str(_get(row, "template", 0) or "") if row else ""
    opciones = [k for k in PLANTILLAS_BIENVENIDA if k != ultima] or list(PLANTILLAS_BIENVENIDA)
    return random.choice(opciones)


def _config_bienvenida(cur) -> Dict[str, Any]:
    cur.execute(
        "SELECT enabled, welcome_enabled, welcome_author_codigo FROM ruana_community_config WHERE id = 1"
    )
    row = cur.fetchone()
    if not row:
        return {"enabled": 0, "welcome_enabled": 0, "welcome_author_codigo": AUTOR_BIENVENIDA_POR_DEFECTO}
    return {
        "enabled": int(_get(row, "enabled", 0) or 0),
        "welcome_enabled": int(_get(row, "welcome_enabled", 1) if _get(row, "welcome_enabled", 1) is not None else 1),
        "welcome_author_codigo": str(_get(row, "welcome_author_codigo", 2) or AUTOR_BIENVENIDA_POR_DEFECTO).strip(),
    }


def dar_bienvenida(db, codigo: str) -> Dict[str, Any]:
    """Publica la bienvenida del aliado ``codigo`` si procede. Nunca lanza."""
    codigo = str(codigo or "").strip()
    try:
        from core.services.comunidad_schema import asegurar_esquema_comunidad

        asegurar_esquema_comunidad(db)
        if not codigo:
            return {"status": "omitida", "motivo": "sin_codigo"}
        cfg = _run(db, lambda conn, cur: _config_bienvenida(cur))
        autor_codigo = cfg["welcome_author_codigo"]
        if codigo in SIN_BIENVENIDA or codigo == autor_codigo:
            return {"status": "omitida", "motivo": "cuenta_excluida"}
        if not cfg["enabled"] or not cfg["welcome_enabled"]:
            logger.info("[RUANA][COMUNIDAD] Bienvenida de %s no publicada: comunidad o bienvenida apagadas", codigo)
            return {"status": "omitida", "motivo": "apagada"}
        activos = listar_activos(db)
        nuevo = next((a for a in activos if a["codigo"] == codigo), None)
        if not nuevo:
            return {"status": "omitida", "motivo": "no_activo"}
        autor = next((a for a in activos if a["codigo"] == autor_codigo), None)
        if not autor:
            logger.warning(
                "[RUANA][COMUNIDAD] Bienvenida de %s pendiente: la cuenta autora %s no existe o no está activa",
                codigo, autor_codigo,
            )
            return {"status": "omitida", "motivo": "autora_no_disponible"}
        mencion = token_para(nuevo, activos)
        zona = zona_de_cp(nuevo["codigo_postal"])

        def publicar(conn, cur):
            plantilla = _elegir_plantilla(cur)
            cur.execute(
                "INSERT INTO ruana_community_welcomes (aliado_codigo, author_codigo, template) VALUES (?, ?, ?) "
                "ON CONFLICT(aliado_codigo) DO NOTHING",
                (codigo, autor_codigo, plantilla),
            )
            if cur.rowcount != 1:
                conn.rollback()
                return None
            texto = componer_bienvenida(plantilla, mencion, nombre_de_pila(autor["nombre"]), nuevo["oficio"], zona)
            cur.execute(
                "INSERT INTO ruana_community_messages (room_key, author_codigo, author_type, body, classification, classifier_reason, pinned) "
                "VALUES ('general', ?, 'aliado', ?, 0, 'bienvenida_alta', 0) RETURNING id",
                (autor_codigo, texto),
            )
            message_id = int(_get(cur.fetchone(), "id", 0))
            cur.execute(
                "UPDATE ruana_community_welcomes SET message_id = ? WHERE aliado_codigo = ?",
                (message_id, codigo),
            )
            conn.commit()
            return {"message_id": message_id, "texto": texto, "plantilla": plantilla}

        hecho = _run(db, publicar)
        if not hecho:
            return {"status": "omitida", "motivo": "ya_dada"}
        avisos = procesar_menciones(db, hecho["message_id"], autor_codigo, hecho["texto"], activos)
        logger.info("[RUANA][COMUNIDAD] Bienvenida publicada para %s (mensaje %s)", codigo, hecho["message_id"])
        return {"status": "publicada", **hecho, "avisos": avisos}
    except Exception:
        logger.exception("[RUANA][COMUNIDAD] Fallo publicando la bienvenida de %s", codigo)
        return {"status": "error"}
