"""Lector de errores/warnings desde Google Cloud Logging (visor admin).

Consulta el proyecto GCP. Ocultar entradas del visor se registra en
eventos_sistema; no borra logs de Cloud Logging.
"""
from __future__ import annotations

import base64
import json
from datetime import datetime, timedelta, timezone
from itertools import islice
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple
from urllib.parse import unquote

from core.settings import get_settings

_SEVERIDADES = frozenset({"ERROR", "WARNING", "ALL"})
_HORAS_DEFAULT = 24
_HORAS_MAX = 168
_LIMITE_DEFAULT = 50
_LIMITE_MAX = 100
_SERVICE_DEFAULT = "ruana"
_SEVERIDAD_NUM = {
    0: "DEFAULT",
    100: "DEBUG",
    200: "INFO",
    300: "NOTICE",
    400: "WARNING",
    500: "ERROR",
    600: "CRITICAL",
    700: "ALERT",
    800: "EMERGENCY",
}

_PAYLOAD_RESERVADO = frozenset({
    "message",
    "msg",
    "severity",
    "logger",
    "loggerName",
    "python_logger",
    "exc_info",
    "exception",
    "stack_trace",
    "traceback",
    "time",
    "timestamp",
})

_MENSAJE_SIN_VIEWER = (
    "No se pueden leer los logs: falta el permiso logging.viewer "
    "(roles/logging.viewer) en la cuenta de servicio de Cloud Run."
)

TIPO_LOG_ERROR_OCULTO = "admin_log_error_oculto"

ListEntriesFn = Callable[..., Tuple[Sequence[Any], Optional[str]]]


class CloudLoggingPermissionError(Exception):
    """Cloud Logging rechazó la consulta por IAM o credenciales."""


class CloudLoggingQueryError(Exception):
    """La API de Cloud Logging falló por un motivo distinto a permisos."""


def _ahora_utc() -> datetime:
    return datetime.now(timezone.utc)


def _escape_filter_value(value: str) -> str:
    return (value or "").replace("\\", "\\\\").replace('"', '\\"')


def _truthy(raw: Any) -> bool:
    if raw is True:
        return True
    return str(raw or "").strip().lower() in {"1", "true", "yes", "si", "sí"}


def normalizar_params(
    severity: Optional[str] = None,
    horas: Any = None,
    limite: Any = None,
    aliado_codigo: Optional[str] = None,
    contacto_id: Optional[str] = None,
    admin_codigo: Optional[str] = None,
    identificador: Optional[str] = None,
    page_token: Optional[str] = None,
    insert_id: Optional[str] = None,
    incluir_stack: Any = None,
    desde: Optional[str] = None,
    hasta: Optional[str] = None,
) -> Dict[str, Any]:
    sev = (severity or "ERROR").strip().upper()
    if sev not in _SEVERIDADES:
        raise ValueError("severity debe ser ERROR, WARNING o ALL")
    try:
        horas_n = int(horas if horas not in (None, "") else _HORAS_DEFAULT)
    except (TypeError, ValueError) as exc:
        raise ValueError("horas debe ser un entero") from exc
    if horas_n < 1 or horas_n > _HORAS_MAX:
        raise ValueError(f"horas debe estar entre 1 y {_HORAS_MAX}")
    try:
        limite_n = int(limite if limite not in (None, "") else _LIMITE_DEFAULT)
    except (TypeError, ValueError) as exc:
        raise ValueError("limite debe ser un entero") from exc
    if limite_n < 1 or limite_n > _LIMITE_MAX:
        raise ValueError(f"limite debe estar entre 1 y {_LIMITE_MAX}")

    aliado = (aliado_codigo or "").strip()
    contacto = (contacto_id or "").strip()
    admin = (admin_codigo or "").strip()
    ident = (identificador or "").strip()
    if ident and not (aliado or contacto or admin):
        if ident.isdigit():
            contacto = ident
        elif "ADMIN" in ident.upper():
            admin = ident
        else:
            aliado = ident

    # Ventana congelada: el token propio (rw1.) trae desde/hasta de la 1.ª página;
    # si no, se aceptan como parámetros; si no, se calculan ahora (1.ª página).
    token_gcp = (page_token or "").strip() or None
    desde_dt = _parse_ts(desde, "desde")
    hasta_dt = _parse_ts(hasta, "hasta")
    if token_gcp and token_gcp.startswith(_TOKEN_PREFIX):
        ventana = _decodificar_token(token_gcp)
        token_gcp = ventana["t"]
        desde_dt = _parse_ts(ventana["d"], "page_token")
        hasta_dt = _parse_ts(ventana["h"], "page_token")
    if hasta_dt is None:
        hasta_dt = _ahora_utc().replace(microsecond=0)
    if desde_dt is None:
        desde_dt = hasta_dt - timedelta(hours=horas_n)
    if desde_dt > hasta_dt:
        raise ValueError("desde debe ser anterior a hasta")

    return {
        "severity": sev,
        "horas": horas_n,
        "limite": limite_n,
        "aliado_codigo": aliado,
        "contacto_id": contacto,
        "admin_codigo": admin,
        "page_token": token_gcp,
        "insert_id": (insert_id or "").strip() or None,
        "incluir_stack": _truthy(incluir_stack),
        "desde": desde_dt,
        "hasta": hasta_dt,
    }


_TOKEN_PREFIX = "rw1."


def _rfc3339(dt_value: datetime) -> str:
    return dt_value.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _parse_ts(raw: Any, nombre: str) -> Optional[datetime]:
    txt = str(raw or "").strip()
    if not txt:
        return None
    try:
        parsed = datetime.fromisoformat(txt.replace("Z", "+00:00"))
    except ValueError as exc:
        raise ValueError(f"{nombre} debe ser una fecha ISO 8601 (p. ej. 2026-11-30T08:00:00Z)") from exc
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def codificar_token(token_gcp: Optional[str], desde: datetime, hasta: datetime) -> Optional[str]:
    """Token de página propio: token de Cloud Logging + ventana fija de la 1.ª página."""
    if not token_gcp:
        return None
    raw = json.dumps({"t": token_gcp, "d": _rfc3339(desde), "h": _rfc3339(hasta)}, separators=(",", ":"))
    return _TOKEN_PREFIX + base64.urlsafe_b64encode(raw.encode()).decode().rstrip("=")


def _decodificar_token(token: str) -> Dict[str, str]:
    body = token[len(_TOKEN_PREFIX):]
    try:
        data = json.loads(base64.urlsafe_b64decode(body + "=" * (-len(body) % 4)).decode())
        if not all(isinstance(data.get(k), str) and data.get(k) for k in ("t", "d", "h")):
            raise ValueError("incompleto")
        return data
    except Exception as exc:
        raise ValueError("page_token no válido") from exc


def construir_filtro(
    *,
    severity: str,
    horas: int,
    service_name: str = _SERVICE_DEFAULT,
    aliado_codigo: str = "",
    contacto_id: str = "",
    admin_codigo: str = "",
    insert_id: Optional[str] = None,
    ahora: Optional[datetime] = None,
    desde: Optional[datetime] = None,
    hasta: Optional[datetime] = None,
) -> str:
    since = desde or ((ahora or _ahora_utc()) - timedelta(hours=horas))
    since_rfc = _rfc3339(since)
    if severity == "ERROR":
        sev_clause = "severity>=ERROR"
    elif severity == "WARNING":
        sev_clause = "severity=WARNING"
    else:
        sev_clause = "severity>=WARNING"
    parts = [
        'resource.type="cloud_run_revision"',
        f'resource.labels.service_name="{_escape_filter_value(service_name)}"',
        sev_clause,
        f'timestamp>="{since_rfc}"',
    ]
    if hasta is not None:
        # Ventana cerrada: el filtro es idéntico en todas las páginas y el
        # page_token de Cloud Logging sigue siendo válido.
        parts.append(f'timestamp<="{_rfc3339(hasta)}"')
    if insert_id:
        parts.append(f'insertId="{_escape_filter_value(insert_id)}"')
    for field, value in (
        ("aliado_codigo", aliado_codigo),
        ("contacto_id", contacto_id),
        ("admin_codigo", admin_codigo),
    ):
        if not value:
            continue
        safe = _escape_filter_value(str(value))
        parts.append(
            f'(jsonPayload.{field}="{safe}" OR jsonPayload.extra.{field}="{safe}" '
            f'OR labels.{field}="{safe}")'
        )
    return " AND ".join(parts)


def _como_dict(value: Any) -> Any:
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    if isinstance(value, dict):
        return {str(k): _como_dict(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_como_dict(v) for v in value]
    items = getattr(value, "items", None)
    if callable(items):
        try:
            return {str(k): _como_dict(v) for k, v in items()}
        except Exception:
            pass
    return value


def _payload_de(entry: Any) -> Any:
    if isinstance(entry, dict):
        if "payload" in entry:
            return entry.get("payload")
        if "jsonPayload" in entry:
            return _como_dict(entry.get("jsonPayload"))
        return entry
    payload = getattr(entry, "payload", None)
    if payload is not None:
        return _como_dict(payload) if not isinstance(payload, str) else payload
    json_payload = getattr(entry, "json_payload", None)
    if json_payload:
        return _como_dict(json_payload)
    text = getattr(entry, "text_payload", None)
    if text:
        return text
    return None


def extra_desde_payload(payload: Any) -> Dict[str, Any]:
    if not isinstance(payload, dict):
        if isinstance(payload, str):
            text = payload.strip()
            if text.startswith("{") and text.endswith("}"):
                try:
                    import json
                    parsed = json.loads(text)
                except Exception:
                    return {}
                if isinstance(parsed, dict):
                    return extra_desde_payload(parsed)
        return {}
    nested = payload.get("extra")
    if isinstance(nested, dict):
        return dict(nested)
    extra: Dict[str, Any] = {}
    for key, value in payload.items():
        if key in _PAYLOAD_RESERVADO or str(key).startswith("logging.googleapis.com"):
            continue
        extra[key] = value
    return extra


def _stack_desde_payload(payload: Any, text_payload: str = "") -> Optional[str]:
    if isinstance(payload, dict):
        for key in ("stack_trace", "exc_info", "exception", "traceback"):
            val = payload.get(key)
            if val:
                return str(val)
    text = text_payload or (payload if isinstance(payload, str) else "")
    if "Traceback (most recent call last)" in str(text):
        return str(text)
    return None


def _nombre_log(raw: Any) -> str:
    name = str(getattr(raw, "name", raw) or "")
    if "/logs/" in name:
        name = name.rsplit("/logs/", 1)[-1]
    return unquote(name)


def _logger_desde_entry(entry: Any, payload: Any) -> str:
    if isinstance(payload, dict):
        for key in ("logger", "loggerName", "python_logger", "name"):
            val = payload.get(key)
            if val:
                return str(val)
    if isinstance(entry, dict):
        raw = entry.get("logger") or entry.get("logName") or entry.get("log_name") or ""
        return _nombre_log(raw)
    logger_obj = getattr(entry, "logger", None)
    if logger_obj:
        return _nombre_log(logger_obj)
    log_name = getattr(entry, "log_name", None) or getattr(entry, "logName", None)
    if log_name:
        return _nombre_log(log_name)
    return ""


def _timestamp_iso(entry: Any) -> str:
    raw = entry.get("timestamp") if isinstance(entry, dict) else getattr(entry, "timestamp", None)
    if raw is None:
        return ""
    to_dt = getattr(raw, "ToDatetime", None) or getattr(raw, "to_datetime", None)
    if callable(to_dt):
        raw = to_dt()
    if isinstance(raw, datetime):
        if raw.tzinfo is None:
            raw = raw.replace(tzinfo=timezone.utc)
        return raw.astimezone(timezone.utc).isoformat()
    return str(raw)


def _severity_de(entry: Any, payload: Any) -> str:
    raw = None
    if isinstance(entry, dict):
        raw = entry.get("severity")
    else:
        raw = getattr(entry, "severity", None)
    if raw is not None and raw != "":
        name = getattr(raw, "name", None)
        if isinstance(raw, int) or (isinstance(raw, str) and str(raw).isdigit()):
            mapped = _SEVERIDAD_NUM.get(int(raw))
            if mapped:
                return mapped
        text = str(name or raw)
        if "." in text:
            text = text.rsplit(".", 1)[-1]
        text = text.upper()
        if text.isdigit():
            mapped = _SEVERIDAD_NUM.get(int(text))
            if mapped:
                return mapped
        if text and text != "SEVERITY_UNSPECIFIED":
            return text
    if isinstance(payload, dict) and payload.get("severity"):
        return str(payload.get("severity")).upper()
    return ""


def _http_request_de(entry: Any) -> Any:
    if isinstance(entry, dict):
        return entry.get("httpRequest") or entry.get("http_request")
    return getattr(entry, "http_request", None)


def _mensaje_http(http: Any) -> str:
    if not http:
        return ""
    if isinstance(http, dict):
        method = http.get("requestMethod") or http.get("request_method") or ""
        status = http.get("status")
        url = http.get("requestUrl") or http.get("request_url") or ""
    else:
        method = getattr(http, "request_method", "") or ""
        status = getattr(http, "status", None)
        url = getattr(http, "request_url", "") or ""
    parts = [str(part) for part in (method, status, url) if part not in (None, "")]
    return " ".join(parts)


def _mensaje_de(payload: Any) -> str:
    if isinstance(payload, dict):
        for key in ("message", "msg"):
            if payload.get(key):
                return str(payload.get(key))
        return ""
    if payload is None:
        return ""
    return str(payload)


def parsear_entrada(entry: Any, incluir_stack: bool = False) -> Dict[str, Any]:
    payload = _payload_de(entry)
    extra = extra_desde_payload(payload)
    text_payload = ""
    if isinstance(entry, dict):
        text_payload = str(entry.get("textPayload") or entry.get("text_payload") or "")
    else:
        text_payload = str(getattr(entry, "text_payload", "") or "")
        if not text_payload and isinstance(payload, str):
            text_payload = payload
    mensaje = (
        _mensaje_de(payload)
        or (text_payload.split("\n", 1)[0] if text_payload else "")
        or _mensaje_http(_http_request_de(entry))
    )
    item = {
        "timestamp": _timestamp_iso(entry),
        "severity": _severity_de(entry, payload),
        "mensaje": mensaje,
        "extra": extra,
        "logger": _logger_desde_entry(entry, payload),
        "insert_id": (
            (entry.get("insert_id") or entry.get("insertId") or "")
            if isinstance(entry, dict)
            else str(getattr(entry, "insert_id", "") or "")
        ),
    }
    if incluir_stack:
        item["stack"] = _stack_desde_payload(payload, text_payload)
    return item


def _es_error_permiso(exc: BaseException) -> bool:
    name = type(exc).__name__
    if name in {
        "PermissionDenied",
        "Forbidden",
        "Unauthenticated",
        "DefaultCredentialsError",
        "RefreshError",
    }:
        return True
    text = str(exc).lower()
    return any(
        token in text
        for token in (
            "permission denied",
            "permission_denied",
            "403",
            "logging.viewer",
            "default credentials",
            "could not automatically determine credentials",
            "reauthentication is needed",
        )
    )


def _entradas_de_pagina(page: Any) -> List[Any]:
    if page is None:
        return []
    entries = getattr(page, "entries", None)
    if entries is not None and not isinstance(page, (list, tuple)):
        return list(entries)
    try:
        return list(page)
    except TypeError:
        return [page]


def pagina_desde_iterador(iterator: Any, page_size: int) -> Tuple[List[Any], Optional[str]]:
    """Lee una página de pagers GAPIC, ListLogEntriesResponse o generadores planos."""
    pages = getattr(iterator, "pages", None)
    if pages is not None:
        try:
            page = next(pages, None)
        except TypeError:
            page = None
        else:
            if page is not None:
                token = (
                    getattr(iterator, "next_page_token", None)
                    or getattr(page, "next_page_token", None)
                    or None
                )
                return _entradas_de_pagina(page), token or None
    entries = list(islice(iterator, page_size))
    token = getattr(iterator, "next_page_token", None) or None
    return entries, token or None


def listar_entradas(
    *,
    project_id: str,
    filtro: str,
    page_size: int,
    page_token: Optional[str] = None,
) -> Tuple[List[Any], Optional[str]]:
    from google.cloud.logging_v2.services.logging_service_v2 import LoggingServiceV2Client
    from google.cloud.logging_v2.types.logging import ListLogEntriesRequest

    client = LoggingServiceV2Client()
    request = ListLogEntriesRequest(
        resource_names=[f"projects/{project_id}"],
        filter=filtro,
        order_by="timestamp desc",
        page_size=page_size,
        page_token=page_token or "",
    )
    iterator = client.list_log_entries(request=request)
    return pagina_desde_iterador(iterator, page_size)


def consultar_logs_errores(
    *,
    severity: Optional[str] = None,
    horas: Any = None,
    limite: Any = None,
    aliado_codigo: Optional[str] = None,
    contacto_id: Optional[str] = None,
    admin_codigo: Optional[str] = None,
    identificador: Optional[str] = None,
    page_token: Optional[str] = None,
    insert_id: Optional[str] = None,
    incluir_stack: Any = None,
    desde: Optional[str] = None,
    hasta: Optional[str] = None,
    list_entries_fn: Optional[ListEntriesFn] = None,
    project_id: Optional[str] = None,
    service_name: Optional[str] = None,
) -> Dict[str, Any]:
    params = normalizar_params(
        severity=severity,
        horas=horas,
        limite=limite,
        aliado_codigo=aliado_codigo,
        contacto_id=contacto_id,
        admin_codigo=admin_codigo,
        identificador=identificador,
        page_token=page_token,
        insert_id=insert_id,
        incluir_stack=incluir_stack,
        desde=desde,
        hasta=hasta,
    )
    settings = get_settings()
    project = (project_id or "").strip() or getattr(settings, "firebase_project_id", None) or "ruana-4293f"
    service = (service_name or "").strip() or _SERVICE_DEFAULT
    filtro = construir_filtro(
        severity=params["severity"],
        horas=params["horas"],
        service_name=service,
        aliado_codigo=params["aliado_codigo"],
        contacto_id=params["contacto_id"],
        admin_codigo=params["admin_codigo"],
        insert_id=params["insert_id"],
        desde=params["desde"],
        hasta=params["hasta"],
    )
    fn = list_entries_fn or listar_entradas
    try:
        entries, next_token = fn(
            project_id=project,
            filtro=filtro,
            page_size=params["limite"],
            page_token=params["page_token"],
        )
    except CloudLoggingPermissionError:
        raise
    except CloudLoggingQueryError:
        raise
    except Exception as exc:
        if _es_error_permiso(exc):
            raise CloudLoggingPermissionError(_MENSAJE_SIN_VIEWER) from exc
        raise CloudLoggingQueryError(str(exc) or "Error al consultar Cloud Logging") from exc

    return {
        "status": "success",
        "entradas": [parsear_entrada(entry, incluir_stack=params["incluir_stack"]) for entry in entries],
        "next_page_token": codificar_token(next_token, params["desde"], params["hasta"]),
        "filtro": {
            "severity": params["severity"],
            "horas": params["horas"],
            "desde": _rfc3339(params["desde"]),
            "hasta": _rfc3339(params["hasta"]),
            "limite": params["limite"],
            "aliado_codigo": params["aliado_codigo"] or None,
            "contacto_id": params["contacto_id"] or None,
            "admin_codigo": params["admin_codigo"] or None,
        },
    }


def clave_entrada(item: Dict[str, Any]) -> str:
    insert_id = str((item or {}).get("insert_id") or "").strip()
    if insert_id:
        return insert_id
    return "|".join((
        str((item or {}).get("timestamp") or ""),
        str((item or {}).get("severity") or ""),
        str((item or {}).get("mensaje") or "")[:160],
    ))


def filtrar_entradas_ocultas(
    entradas: Sequence[Dict[str, Any]],
    ocultos: Sequence[str] | None,
) -> List[Dict[str, Any]]:
    hidden = {str(x).strip() for x in (ocultos or []) if str(x).strip()}
    if not hidden:
        return list(entradas or [])
    return [item for item in (entradas or []) if clave_entrada(item) not in hidden]


def listar_insert_ids_ocultos(db) -> set:
    from core.repositories.admin_repo import AdminRepo

    repo = AdminRepo()
    lock = getattr(db, "_lock", None)
    conn = None
    try:
        if lock is not None:
            lock.acquire()
        conn = db._connect()
        cursor = conn.cursor()
        return set(repo.listar_descripciones_evento(cursor, TIPO_LOG_ERROR_OCULTO))
    finally:
        if conn is not None:
            try:
                conn.close()
            except Exception:
                pass
        if lock is not None:
            try:
                lock.release()
            except Exception:
                pass


def ocultar_entradas_errores(db, insert_ids: Sequence[Any], admin_codigo: str) -> List[str]:
    from core.services import admin_service

    cleaned: List[str] = []
    seen = set()
    for raw in insert_ids or []:
        insert_id = str(raw or "").strip()
        if not insert_id or insert_id in seen:
            continue
        seen.add(insert_id)
        admin_service.registrar_evento_sistema(
            db,
            TIPO_LOG_ERROR_OCULTO,
            insert_id,
            actor_tipo="admin",
            actor_codigo=admin_codigo or None,
            metadata={"insert_id": insert_id},
        )
        cleaned.append(insert_id)
    return cleaned
