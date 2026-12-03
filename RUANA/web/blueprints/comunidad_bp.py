"""API aislada de la comunidad Entre aliados."""
from __future__ import annotations

import json
import sqlite3

from flask import Blueprint, jsonify, request

from core import db_manager as db_manager_mod
from core.services import aliado_service, comunidad_menciones_service as menciones, uso_aliados_service
from core.services.comunidad_clasificador import clasificar
from core.services.comunidad_schema import asegurar_esquema_comunidad
from web.auth_decorators import _admin_codigo, _aliado_codigo, require_admin, require_admin_escritura, require_aliado
from web.limiter import limiter

comunidad_bp = Blueprint("comunidad", __name__)
_ACTIVOS = {"activo", "estable", "destacado", "elite", "élite"}
_REACTIONS = {"👍", "❤️", "👏", "💡"}


def get_db():
    import sys
    for key in ("RUANA.web.app", "web.app"):
        mod = sys.modules.get(key)
        if mod is not None and callable(getattr(mod, "get_db", None)):
            db = mod.get_db()
            break
    else:
        db = db_manager_mod.get_db()
    asegurar_esquema_comunidad(db)
    return db


def _member(db, codigo):
    aliado = aliado_service.obtener_aliado_por_codigo(db, codigo)
    if not aliado or str(aliado.get("estado") or "").strip().lower() not in _ACTIVOS:
        return None
    return aliado


def _run(db, fn):
    with db._lock:
        conn = db._connect()
        try:
            if getattr(db, "backend", "sqlite") == "sqlite":
                conn.row_factory = sqlite3.Row
            cur = conn.cursor()
            return fn(conn, cur)
        finally:
            conn.close()


def _config(db):
    def query(conn, cur):
        try:
            cur.execute("SELECT enabled, local_rooms_enabled, filter_mode, welcome_enabled, welcome_author_codigo FROM ruana_community_config WHERE id = 1")
        except Exception:  # columnas de bienvenida aún no creadas: el chat sigue funcionando
            cur.execute("SELECT enabled, local_rooms_enabled, filter_mode FROM ruana_community_config WHERE id = 1")
        row = cur.fetchone()
        return dict(row) if row else {"enabled": 0, "local_rooms_enabled": 0, "filter_mode": "active", "welcome_enabled": 1, "welcome_author_codigo": menciones.AUTOR_BIENVENIDA_POR_DEFECTO}
    return _run(db, query)


def _room(db, member, room_key):
    cfg = _config(db)
    if not cfg.get("enabled"):
        return None, (jsonify({"status": "error", "message": "Entre aliados todavía no está habilitada."}), 404)
    room_key = (room_key or "general").strip()
    if room_key == "general":
        return {"room_key": "general", "group_id": None}, None
    if not cfg.get("local_rooms_enabled") or not room_key.startswith("grupo:"):
        return None, (jsonify({"status": "error", "message": "Este espacio no está disponible."}), 404)
    try:
        group_id = int(room_key.split(":", 1)[1])
    except (ValueError, IndexError):
        return None, (jsonify({"status": "error", "message": "Espacio no válido."}), 400)
    if not member.get("grupo_id") or int(member["grupo_id"]) != group_id:
        return None, (jsonify({"status": "error", "message": "No perteneces a este grupo."}), 403)
    return {"room_key": room_key, "group_id": group_id}, None


@comunidad_bp.get("/api/comunidad/estado")
@require_aliado
def estado():
    db = get_db()
    member = _member(db, _aliado_codigo())
    if not member:
        return jsonify({"status": "error", "message": "Tu cuenta no tiene acceso a Entre aliados."}), 403
    cfg = _config(db)
    if not cfg.get("enabled"):
        return jsonify({"status": "error", "enabled": False}), 404
    def query(conn, cur):
        cur.execute("SELECT notification_mode, last_read_general FROM ruana_community_member_settings WHERE aliado_codigo = ?", (_aliado_codigo(),))
        row = cur.fetchone()
        settings = dict(row) if row else {"notification_mode": "mentions", "last_read_general": 0}
        cur.execute("SELECT COUNT(*) FROM ruana_community_messages WHERE room_key='general' AND deleted_at IS NULL AND id > ? AND (author_codigo IS NULL OR author_codigo <> ?)", (settings["last_read_general"], _aliado_codigo()))
        settings["unread"] = cur.fetchone()[0]
        return settings
    settings = _run(db, query)
    uso_aliados_service.registrar(db, _aliado_codigo(), "comunidad")
    return jsonify({"status": "success", "enabled": True, "local_rooms_enabled": bool(cfg.get("local_rooms_enabled")), "room_key": "general", "member": {"codigo": _aliado_codigo(), "nombre": member.get("nombre"), "oficio": member.get("oficio"), "codigo_postal": member.get("codigo_postal")}, "settings": settings})


@comunidad_bp.get("/api/comunidad/mensajes")
@require_aliado
def listar_mensajes():
    db, codigo = get_db(), _aliado_codigo()
    member = _member(db, codigo)
    if not member:
        return jsonify({"status": "error", "message": "Sin acceso."}), 403
    room, error = _room(db, member, request.args.get("room", "general"))
    if error:
        return error
    try:
        before = int(request.args.get("before", 0) or 0)
        around = int(request.args.get("around", 0) or 0)
        limit = min(60, max(1, int(request.args.get("limit", 40))))
    except ValueError:
        return jsonify({"status": "error", "message": "Paginación no válida."}), 400
    select = """SELECT m.id, m.room_key, m.author_codigo, m.author_type, m.body, m.reply_to,
          m.classification, m.edited_at, m.pinned, m.created_at,
          COALESCE(a.nombre, 'Equipo RUANA') AS author_name, a.oficio, a.codigo_postal, a.foto_perfil_url,
          (SELECT COUNT(*) FROM ruana_community_reactions r WHERE r.message_id=m.id AND r.reaction='👍') AS likes
          FROM ruana_community_messages m LEFT JOIN aliados a ON a.codigo=m.author_codigo
          WHERE m.room_key=? AND m.deleted_at IS NULL"""
    def query(conn, cur):
        if around > 0:
            # Enlace a un mensaje concreto: unos cuantos anteriores y los siguientes.
            previos = max(1, min(15, limit // 3))
            cur.execute(select + " AND m.id <= ? ORDER BY m.id DESC LIMIT ?", (room["room_key"], around, previos))
            rows = [dict(r) for r in cur.fetchall()]
            rows.reverse()
            cur.execute(select + " AND m.id > ? ORDER BY m.id ASC LIMIT ?", (room["room_key"], around, max(1, limit - len(rows))))
            rows += [dict(r) for r in cur.fetchall()]
        else:
            cur.execute(select + " AND (?=0 OR m.id < ?) ORDER BY m.id DESC LIMIT ?", (room["room_key"], before, before, limit))
            rows = [dict(r) for r in cur.fetchall()]
            rows.reverse()
        max_id = max([int(r["id"]) for r in rows], default=0)
        if room["room_key"] == "general":
            max_fn = "GREATEST" if getattr(db, "backend", "sqlite") == "postgres" else "MAX"
            cur.execute(f"INSERT INTO ruana_community_member_settings (aliado_codigo, last_read_general) VALUES (?, ?) ON CONFLICT(aliado_codigo) DO UPDATE SET last_read_general={max_fn}(ruana_community_member_settings.last_read_general, excluded.last_read_general), updated_at=CURRENT_TIMESTAMP", (codigo, max_id))
            conn.commit()
        return rows
    rows = _run(db, query)
    try:
        por_mensaje = menciones.menciones_de_mensajes(db, [r["id"] for r in rows])
    except Exception:
        por_mensaje = {}
    for r in rows:
        r["mentions"] = por_mensaje.get(int(r["id"]), [])
    if around > 0:
        menciones.marcar_mencion_vista(db, codigo, around)
    return jsonify({"status": "success", "room": room, "mensajes": rows, "has_more": len(rows) == limit, "around": around or None})


@comunidad_bp.post("/api/comunidad/mensajes")
@require_aliado
@limiter.limit("12 per minute")
def publicar_mensaje():
    db, codigo = get_db(), _aliado_codigo()
    member = _member(db, codigo)
    if not member:
        return jsonify({"status": "error", "message": "Sin acceso."}), 403
    data = request.get_json(silent=True) or {}
    texto = str(data.get("body") or "").strip()
    if not texto or len(texto) > 2000:
        return jsonify({"status": "error", "message": "Escribe un mensaje de hasta 2.000 caracteres."}), 400
    if data.get("attachments"):
        return jsonify({"status": "error", "message": "El envío de imágenes se habilitará al conectar el almacenamiento comunitario seguro."}), 422
    room, error = _room(db, member, data.get("room", "general"))
    if error:
        return error
    cfg = _config(db)
    def query(conn, cur):
        cur.execute("SELECT body FROM ruana_community_messages WHERE room_key=? AND deleted_at IS NULL ORDER BY id DESC LIMIT 6", (room["room_key"],))
        context = [r[0] for r in cur.fetchall()]
        verdict = clasificar(texto, context)
        confirmed = bool(data.get("confirmar_no_negociacion"))
        mode = cfg.get("filter_mode") or "active"
        if mode != "observe" and verdict["nivel"] == 3:
            return {"blocked": True, "verdict": verdict}
        if mode != "observe" and verdict["nivel"] == 2 and not confirmed:
            return {"intervention": True, "verdict": verdict}
        if confirmed and verdict["nivel"] == 2:
            verdict["motivo"] = "confirmado_como_conversacion"
            verdict["nivel"] = 0
        reply_to = data.get("reply_to")
        if reply_to:
            cur.execute("SELECT id FROM ruana_community_messages WHERE id=? AND room_key=? AND deleted_at IS NULL", (reply_to, room["room_key"]))
            if not cur.fetchone():
                return {"error": "La respuesta original ya no está disponible."}
        cur.execute("INSERT INTO ruana_community_messages (room_key, group_id, author_codigo, body, reply_to, classification, classifier_reason) VALUES (?, ?, ?, ?, ?, ?, ?)", (room["room_key"], room["group_id"], codigo, texto, reply_to, verdict["nivel"], verdict["motivo"]))
        conn.commit()
        return {"id": cur.lastrowid, "verdict": verdict}
    result = _run(db, query)
    if result.get("blocked"):
        return jsonify({"status": "blocked", "clasificacion": 3, "mensaje": "¡De aquí puede salir un buen trabajo! Continuad mediante el sistema de encargos de RUANA para protegeros ambos y dejar constancia de lo acordado.", "acciones": ["continuar_como_encargo", "editar_mensaje", "solicitar_revision"]}), 409
    if result.get("intervention"):
        return jsonify({"status": "confirmacion_requerida", "clasificacion": 2, "mensaje": "Parece que habláis de un trabajo concreto. Si solo compartes una experiencia, puedes confirmarlo; si vais a acordarlo, continuad mediante Encargos RUANA.", "acciones": ["continuar_como_encargo", "editar_mensaje", "no_estoy_negociando"]}), 409
    if result.get("error"):
        return jsonify({"status": "error", "message": result["error"]}), 400
    menciones.procesar_menciones(db, result["id"], codigo, texto)
    return jsonify({"status": "success", "id": result["id"], "clasificacion": result["verdict"]["nivel"], "cta_encargo": result["verdict"]["cta"]}), 201


@comunidad_bp.patch("/api/comunidad/mensajes/<int:message_id>")
@require_aliado
@limiter.limit("12 per minute")
def editar_mensaje(message_id):
    db, codigo = get_db(), _aliado_codigo()
    member = _member(db, codigo)
    if not member:
        return jsonify({"status": "error"}), 403
    texto = str((request.get_json(silent=True) or {}).get("body") or "").strip()
    if not texto or len(texto) > 2000:
        return jsonify({"status": "error", "message": "Mensaje no válido."}), 400
    def query(conn, cur):
        cur.execute("SELECT room_key FROM ruana_community_messages WHERE id=? AND author_codigo=? AND deleted_at IS NULL", (message_id, codigo))
        row = cur.fetchone()
        if not row:
            return {"status": "not_found"}
        cur.execute("SELECT body FROM ruana_community_messages WHERE room_key=? AND id<>? ORDER BY id DESC LIMIT 6", (row[0], message_id))
        verdict = clasificar(texto, [x[0] for x in cur.fetchall()])
        if verdict["nivel"] >= 2:
            return {"status": "blocked", "verdict": verdict}
        cur.execute("UPDATE ruana_community_messages SET body=?, classification=?, classifier_reason=?, edited_at=CURRENT_TIMESTAMP WHERE id=? AND author_codigo=?", (texto, verdict["nivel"], verdict["motivo"], message_id, codigo))
        conn.commit()
        return {"status": "success"}
    result = _run(db, query)
    if result.get("status") == "success":
        menciones.procesar_menciones(db, message_id, codigo, texto)
    status = 200 if result.get("status") == "success" else 409 if result.get("status") == "blocked" else 404
    return jsonify(result), status


@comunidad_bp.delete("/api/comunidad/mensajes/<int:message_id>")
@require_aliado
def eliminar_mensaje(message_id):
    codigo, db = _aliado_codigo(), get_db()
    member = _member(db, codigo)
    if not member:
        return jsonify({"status": "error"}), 403
    def query(conn, cur):
        cur.execute("UPDATE ruana_community_messages SET deleted_at=CURRENT_TIMESTAMP, body='Mensaje eliminado' WHERE id=? AND author_codigo=? AND deleted_at IS NULL", (message_id, codigo))
        conn.commit()
        return cur.rowcount
    return (jsonify({"status": "success"}), 200) if _run(db, query) else (jsonify({"status": "error", "message": "Mensaje no encontrado."}), 404)


@comunidad_bp.get("/api/comunidad/miembros")
@require_aliado
@limiter.limit("120 per minute")
def buscar_miembros():
    """Autocompletado de @menciones: aliados activos por nombre (o código)."""
    codigo, db = _aliado_codigo(), get_db()
    if not _member(db, codigo):
        return jsonify({"status": "error"}), 403
    if not _config(db).get("enabled"):
        return jsonify({"status": "error", "enabled": False}), 404
    q = str(request.args.get("q") or "")[:40]
    return jsonify({"status": "success", "miembros": menciones.buscar_miembros(db, q, excluir=codigo)})


@comunidad_bp.post("/api/comunidad/mensajes/<int:message_id>/reacciones")
@require_aliado
@limiter.limit("60 per minute")
def reaccionar(message_id):
    codigo, db = _aliado_codigo(), get_db()
    if not _member(db, codigo):
        return jsonify({"status": "error"}), 403
    reaction = str((request.get_json(silent=True) or {}).get("reaction") or "")
    if reaction not in _REACTIONS:
        return jsonify({"status": "error", "message": "Reacción no permitida."}), 400
    def query(conn, cur):
        cur.execute("SELECT id FROM ruana_community_messages WHERE id=? AND deleted_at IS NULL", (message_id,))
        if not cur.fetchone():
            return False
        cur.execute("DELETE FROM ruana_community_reactions WHERE message_id=? AND aliado_codigo=? AND reaction=?", (message_id, codigo, reaction))
        if cur.rowcount == 0:
            cur.execute("INSERT INTO ruana_community_reactions (message_id, aliado_codigo, reaction) VALUES (?, ?, ?)", (message_id, codigo, reaction))
        conn.commit()
        return True
    return (jsonify({"status": "success"}), 200) if _run(db, query) else (jsonify({"status": "error"}), 404)


@comunidad_bp.post("/api/comunidad/mensajes/<int:message_id>/denunciar")
@require_aliado
@limiter.limit("10 per day")
def denunciar(message_id):
    codigo, db = _aliado_codigo(), get_db()
    if not _member(db, codigo):
        return jsonify({"status": "error"}), 403
    data = request.get_json(silent=True) or {}
    reason = str(data.get("reason") or "")
    if reason not in {"spam", "acoso", "datos_personales", "contenido_inapropiado", "otro"}:
        return jsonify({"status": "error", "message": "Motivo no válido."}), 400
    def query(conn, cur):
        cur.execute("INSERT INTO ruana_community_reports (message_id, reporter_codigo, reason, details) VALUES (?, ?, ?, ?) ON CONFLICT(message_id, reporter_codigo) DO NOTHING", (message_id, codigo, reason, str(data.get("details") or "")[:500]))
        conn.commit()
        return cur.rowcount
    return jsonify({"status": "success"}), 201 if _run(db, query) else 200


@comunidad_bp.put("/api/comunidad/preferencias")
@require_aliado
@limiter.limit("20 per hour")
def preferencias():
    codigo, db = _aliado_codigo(), get_db()
    if not _member(db, codigo):
        return jsonify({"status": "error"}), 403
    mode = str((request.get_json(silent=True) or {}).get("notification_mode") or "")
    if mode not in {"all", "mentions", "official", "off"}:
        return jsonify({"status": "error", "message": "Preferencia no válida."}), 400
    _run(db, lambda conn, cur: (cur.execute("INSERT INTO ruana_community_member_settings (aliado_codigo, notification_mode) VALUES (?, ?) ON CONFLICT(aliado_codigo) DO UPDATE SET notification_mode=excluded.notification_mode, updated_at=CURRENT_TIMESTAMP", (codigo, mode)), conn.commit()))
    return jsonify({"status": "success", "notification_mode": mode})


@comunidad_bp.post("/api/comunidad/mensajes/<int:message_id>/solicitar-revision")
@require_aliado
def solicitar_revision(message_id):
    codigo, db = _aliado_codigo(), get_db()
    if not _member(db, codigo):
        return jsonify({"status": "error"}), 403
    reason = str((request.get_json(silent=True) or {}).get("reason") or "")[:500]
    def query(conn, cur):
        cur.execute("INSERT INTO ruana_community_filter_reviews (message_id, aliado_codigo, review_type, reason) VALUES (?, ?, 'false_positive', ?)", (message_id, codigo, reason))
        conn.commit()
    _run(db, query)
    return jsonify({"status": "success", "message": "Solicitud enviada para revisión."}), 201


@comunidad_bp.post("/api/comunidad/filtro/solicitar-revision")
@require_aliado
@limiter.limit("3 per hour")
def revision_sin_publicar():
    codigo, db = _aliado_codigo(), get_db()
    if not _member(db, codigo):
        return jsonify({"status": "error"}), 403
    data = request.get_json(silent=True) or {}
    texto = str(data.get("body") or "").strip()
    if not texto or len(texto) > 2000:
        return jsonify({"status": "error", "message": "No se pudo enviar la solicitud."}), 400
    _run(db, lambda conn, cur: (cur.execute("INSERT INTO ruana_community_filter_reviews (message_id, aliado_codigo, review_type, message_text, reason) VALUES (NULL, ?, 'appeal', ?, ?)", (codigo, texto, str(data.get("reason") or "Mensaje retenido por revisión preventiva")[:500])), conn.commit()))
    return jsonify({"status": "success", "message": "Solicitud enviada para revisión."}), 201


@comunidad_bp.put("/api/admin/comunidad/config")
@require_admin_escritura
def actualizar_config():
    data = request.get_json(silent=True) or {}
    enabled = bool(data.get("enabled"))
    local = bool(data.get("local_rooms_enabled"))
    mode = str(data.get("filter_mode") or "active")
    if mode not in {"active", "observe"}:
        return jsonify({"status": "error", "message": "filter_mode debe ser active u observe."}), 400
    autor = str(data.get("welcome_author_codigo") or "").strip()
    if "welcome_author_codigo" in data and (not autor.isdigit() or len(autor) > 10):
        return jsonify({"status": "error", "message": "welcome_author_codigo debe ser un código de aliado."}), 400
    db = get_db()
    solo_bienvenida = bool(data) and set(data) <= {"welcome_enabled", "welcome_author_codigo"}
    if not solo_bienvenida:
        _run(db, lambda conn, cur: (cur.execute("UPDATE ruana_community_config SET enabled=?, local_rooms_enabled=?, filter_mode=?, updated_at=CURRENT_TIMESTAMP WHERE id=1", (int(enabled), int(local), mode)), conn.commit()))
    # Bienvenida automática: solo se cambia si viene en la petición.
    if "welcome_enabled" in data:
        _run(db, lambda conn, cur: (cur.execute("UPDATE ruana_community_config SET welcome_enabled=? WHERE id=1", (int(bool(data.get("welcome_enabled"))),)), conn.commit()))
    if "welcome_author_codigo" in data:
        _run(db, lambda conn, cur: (cur.execute("UPDATE ruana_community_config SET welcome_author_codigo=? WHERE id=1", (autor,)), conn.commit()))
    cfg = _config(db)
    return jsonify({"status": "success", "enabled": bool(cfg.get("enabled")), "local_rooms_enabled": bool(cfg.get("local_rooms_enabled")), "filter_mode": cfg.get("filter_mode"), "welcome_enabled": bool(cfg.get("welcome_enabled")), "welcome_author_codigo": cfg.get("welcome_author_codigo")})


@comunidad_bp.get("/api/admin/comunidad/resumen")
@require_admin
def admin_resumen():
    db = get_db()
    def query(conn, cur):
        cur.execute("SELECT COUNT(*) FROM ruana_community_messages WHERE deleted_at IS NULL")
        messages = cur.fetchone()[0]
        since = "CURRENT_TIMESTAMP - INTERVAL '7 days'" if getattr(db, "backend", "sqlite") == "postgres" else "datetime('now', '-7 days')"
        cur.execute(f"SELECT COUNT(DISTINCT author_codigo) FROM ruana_community_messages WHERE author_codigo IS NOT NULL AND created_at >= {since}")
        weekly = cur.fetchone()[0]
        cur.execute("SELECT COUNT(*) FROM ruana_community_reports WHERE status='pendiente'")
        reports = cur.fetchone()[0]
        cur.execute("SELECT COUNT(*) FROM ruana_community_filter_reviews WHERE status='pendiente'")
        reviews = cur.fetchone()[0]
        return {"messages": messages, "weekly_authors": weekly, "pending_reports": reports, "pending_filter_reviews": reviews}
    try:
        return jsonify({"status": "success", "config": _config(db), "metrics": _run(db, query)})
    except Exception:
        return jsonify({"status": "error", "message": "No se pudo consultar la comunidad."}), 500


@comunidad_bp.post("/api/admin/comunidad/mensajes-oficiales")
@require_admin_escritura
def publicar_oficial():
    data = request.get_json(silent=True) or {}
    texto = str(data.get("body") or "").strip()
    if not texto or len(texto) > 2000:
        return jsonify({"status": "error", "message": "El mensaje debe tener entre 1 y 2.000 caracteres."}), 400
    db = get_db()
    if not _config(db).get("enabled"):
        return jsonify({"status": "error", "message": "Activa primero Entre aliados."}), 409
    def query(conn, cur):
        cur.execute("INSERT INTO ruana_community_messages (room_key, author_type, body, pinned, classification, classifier_reason) VALUES ('general', 'ruana', ?, ?, 0, 'comunicacion_oficial') RETURNING id", (texto, bool(data.get("pinned", True))))
        row = cur.fetchone()
        message_id = row[0]
        try:
            cur.execute("INSERT INTO audit_log (entidad, entidad_id, accion, actor_tipo, actor_codigo, detalles) VALUES ('comunidad_mensaje', ?, 'publicar_oficial', 'admin', ?, ?)", (message_id, _admin_codigo(), json.dumps({"pinned": bool(data.get("pinned", True))}, ensure_ascii=False)))
        except Exception:
            pass
        conn.commit()
        return message_id
    import json
    return jsonify({"status": "success", "id": _run(db, query)}), 201


@comunidad_bp.get("/api/admin/comunidad/moderacion")
@require_admin
def cola_moderacion():
    db = get_db()
    def query(conn, cur):
        cur.execute("""SELECT r.id, r.message_id, r.reporter_codigo, r.reason, r.details, r.status, r.created_at,
          m.body AS message_body, m.author_codigo, a.nombre AS author_name
          FROM ruana_community_reports r LEFT JOIN ruana_community_messages m ON m.id=r.message_id
          LEFT JOIN aliados a ON a.codigo=m.author_codigo WHERE r.status='pendiente' ORDER BY r.created_at ASC LIMIT 100""")
        reports = [dict(r) for r in cur.fetchall()]
        cur.execute("""SELECT f.id, f.message_id, f.aliado_codigo, f.review_type, f.reason, f.status, f.created_at,
          COALESCE(f.message_text, m.body) AS message_body FROM ruana_community_filter_reviews f LEFT JOIN ruana_community_messages m ON m.id=f.message_id
          WHERE f.status='pendiente' ORDER BY f.created_at ASC LIMIT 100""")
        reviews = [dict(r) for r in cur.fetchall()]
        return {"reports": reports, "reviews": reviews}
    return jsonify({"status": "success", **_run(db, query)})


@comunidad_bp.patch("/api/admin/comunidad/denuncias/<int:report_id>")
@require_admin_escritura
def resolver_denuncia(report_id):
    data = request.get_json(silent=True) or {}
    status = str(data.get("status") or "")
    if status not in {"revisado", "descartado", "resuelto"}:
        return jsonify({"status": "error", "message": "Estado de revisión no válido."}), 400
    db = get_db()
    def query(conn, cur):
        cur.execute("UPDATE ruana_community_reports SET status=?, reviewed_by=?, reviewed_at=CURRENT_TIMESTAMP WHERE id=? AND status='pendiente'", (status, _admin_codigo(), report_id))
        changed = cur.rowcount
        if changed and status == "resuelto":
            cur.execute("SELECT message_id FROM ruana_community_reports WHERE id=?", (report_id,))
            row = cur.fetchone()
            if row:
                cur.execute("UPDATE ruana_community_messages SET deleted_at=CURRENT_TIMESTAMP, body='Mensaje retirado por moderación' WHERE id=? AND deleted_at IS NULL", (row[0],))
        if changed:
            try: cur.execute("INSERT INTO audit_log (entidad, entidad_id, accion, actor_tipo, actor_codigo, detalles) VALUES ('comunidad_denuncia', ?, 'revision', 'admin', ?, ?)", (report_id, _admin_codigo(), status))
            except Exception: pass
        conn.commit()
        return changed
    return (jsonify({"status": "success"}), 200) if _run(db, query) else (jsonify({"status": "error", "message": "Denuncia no encontrada o ya revisada."}), 404)


@comunidad_bp.patch("/api/admin/comunidad/revisiones-filtro/<int:review_id>")
@require_admin_escritura
def resolver_revision_filtro(review_id):
    data = request.get_json(silent=True) or {}
    status = str(data.get("status") or "")
    if status not in {"aceptado", "rechazado", "revisado"}:
        return jsonify({"status": "error", "message": "Estado de revisión no válido."}), 400
    db = get_db()
    changed = _run(db, lambda conn, cur: (cur.execute("UPDATE ruana_community_filter_reviews SET status=?, reviewed_by=?, reviewed_at=CURRENT_TIMESTAMP, message_text=NULL WHERE id=? AND status='pendiente'", (status, _admin_codigo(), review_id)), conn.commit(), cur.rowcount)[2])
    return (jsonify({"status": "success"}), 200) if changed else (jsonify({"status": "error"}), 404)


@comunidad_bp.patch("/api/admin/comunidad/mensajes/<int:message_id>/fijar")
@require_admin_escritura
def fijar_mensaje(message_id):
    pinned = bool((request.get_json(silent=True) or {}).get("pinned"))
    db = get_db()
    changed = _run(db, lambda conn, cur: (cur.execute("UPDATE ruana_community_messages SET pinned=? WHERE id=? AND deleted_at IS NULL", (int(pinned), message_id)), conn.commit(), cur.rowcount)[2])
    return (jsonify({"status": "success", "pinned": pinned}), 200) if changed else (jsonify({"status": "error"}), 404)
