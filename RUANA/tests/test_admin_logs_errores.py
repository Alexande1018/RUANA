from datetime import datetime, timezone
from types import SimpleNamespace

from web.blueprints.admin_bp import cloud_logging_service as cls


def _entrada_score():
    return SimpleNamespace(
        timestamp=datetime(2026, 9, 11, 12, 0, tzinfo=timezone.utc),
        severity="ERROR",
        payload={
            "message": "Fallo al aplicar cambio de score",
            "extra": {
                "aliado_codigo": "A1001",
                "contacto_id": 44,
                "admin_codigo": "ADMIN001",
                "error": "boom",
            },
            "logger": "core.services.score_service",
            "exc_info": "Traceback (most recent call last):\n  File x\nValueError: boom",
        },
        logger="core.services.score_service",
        insert_id="insert-abc",
    )


def test_parsear_entrada_extra_sin_stack_por_defecto():
    item = cls.parsear_entrada(_entrada_score(), incluir_stack=False)
    assert item["mensaje"] == "Fallo al aplicar cambio de score"
    assert item["severity"] == "ERROR"
    assert item["logger"] == "core.services.score_service"
    assert item["extra"]["aliado_codigo"] == "A1001"
    assert item["extra"]["contacto_id"] == 44
    assert item["insert_id"] == "insert-abc"
    assert "stack" not in item


def test_parsear_entrada_incluye_stack_si_se_pide():
    item = cls.parsear_entrada(_entrada_score(), incluir_stack=True)
    assert "Traceback" in (item.get("stack") or "")


def test_construir_filtro_busca_extra_y_severity():
    filtro = cls.construir_filtro(
        severity="ERROR",
        horas=24,
        aliado_codigo="A1001",
        ahora=datetime(2026, 9, 11, 12, 0, tzinfo=timezone.utc),
    )
    assert 'resource.type="cloud_run_revision"' in filtro
    assert 'resource.labels.service_name="ruana"' in filtro
    assert "severity>=ERROR" in filtro
    assert 'jsonPayload.extra.aliado_codigo="A1001"' in filtro


def test_logs_errores_requiere_admin(client):
    resp = client.get("/api/admin/logs/errores")
    assert resp.status_code == 401
    assert resp.get_json()["status"] == "error"


def test_logs_errores_parsea_extra_desde_cloud_logging(client, session_headers, monkeypatch):
    def fake_listar(*, project_id, filtro, page_size, page_token):
        assert project_id == "ruana-4293f"
        assert 'service_name="ruana"' in filtro
        return [_entrada_score()], "next-token"

    monkeypatch.setattr(cls, "listar_entradas", fake_listar)

    headers = session_headers("admin", "ADMIN001", permisos=["leer"])
    resp = client.get("/api/admin/logs/errores?severity=ERROR&horas=24", headers=headers)
    assert resp.status_code == 200
    data = resp.get_json()
    assert data["status"] == "success"
    # Token propio: envuelve el de Cloud Logging + la ventana fija (paginación estable).
    assert data["next_page_token"].startswith("rw1.")
    assert cls._decodificar_token(data["next_page_token"])["t"] == "next-token"
    item = data["entradas"][0]
    assert item["extra"]["aliado_codigo"] == "A1001"
    assert item["extra"]["contacto_id"] == 44
    assert item["extra"]["admin_codigo"] == "ADMIN001"
    assert "stack" not in item


def test_pagina_desde_iterador_acepta_generador_sin_pages():
    """google-cloud-logging 3.x devuelve un generator, no un pager con .pages."""
    def gen():
        yield _entrada_score()
        yield _entrada_score()

    entradas, token = cls.pagina_desde_iterador(gen(), page_size=1)
    assert len(entradas) == 1
    assert token is None


def test_pagina_desde_iterador_usa_pages_si_existen():
    class Pager:
        next_page_token = "tok-2"

        @property
        def pages(self):
            yield [_entrada_score(), _entrada_score()]

    entradas, token = cls.pagina_desde_iterador(Pager(), page_size=50)
    assert len(entradas) == 2
    assert token == "tok-2"


def test_pagina_desde_iterador_acepta_list_log_entries_response():
    """El pager GAPIC entrega ListLogEntriesResponse, no un iterable de entradas."""
    class Response:
        entries = [_entrada_score(), _entrada_score()]
        next_page_token = "tok-3"

    class Pager:
        next_page_token = "tok-3"

        @property
        def pages(self):
            yield Response()

    entradas, token = cls.pagina_desde_iterador(Pager(), page_size=50)
    assert len(entradas) == 2
    assert token == "tok-3"


def test_parsear_entrada_severity_numerica_y_http_request():
    entry = SimpleNamespace(
        timestamp=datetime(2026, 9, 11, 21, 0, tzinfo=timezone.utc),
        severity=400,
        json_payload=None,
        text_payload="",
        insert_id="req-1",
        log_name="projects/ruana-4293f/logs/run.googleapis.com%2Frequests",
        payload=None,
        logger=None,
        http_request=SimpleNamespace(
            request_method="GET",
            status=400,
            request_url="https://ruana-4293f.web.app/api/admin/logs/errores",
        ),
    )
    item = cls.parsear_entrada(entry, incluir_stack=False)
    assert item["severity"] == "WARNING"
    assert item["logger"] == "run.googleapis.com/requests"
    assert "GET" in item["mensaje"]
    assert "400" in item["mensaje"]


def test_parsear_entrada_json_payload_estilo_gapic():
    entry = SimpleNamespace(
        timestamp=datetime(2026, 9, 11, 12, 0, tzinfo=timezone.utc),
        severity=SimpleNamespace(name="ERROR"),
        json_payload={
            "message": "Fallo al aplicar cambio de score",
            "extra": {"aliado_codigo": "A1001", "contacto_id": 44},
            "logger": "core.services.score_service",
        },
        text_payload="",
        insert_id="gapic-1",
        log_name="projects/ruana-4293f/logs/python",
        payload=None,
        logger=None,
    )
    item = cls.parsear_entrada(entry, incluir_stack=False)
    assert item["mensaje"] == "Fallo al aplicar cambio de score"
    assert item["severity"] == "ERROR"
    assert item["extra"]["aliado_codigo"] == "A1001"
    assert item["insert_id"] == "gapic-1"
    assert item["logger"] == "core.services.score_service"


def test_filtrar_entradas_ocultas_por_insert_id():
    visibles = cls.filtrar_entradas_ocultas(
        [
            {"insert_id": "keep-1", "mensaje": "ok"},
            {"insert_id": "hide-me", "mensaje": "fuera"},
            {"insert_id": "", "timestamp": "t", "severity": "ERROR", "mensaje": "sin-id"},
        ],
        ["hide-me"],
    )
    assert [item["insert_id"] for item in visibles] == ["keep-1", ""]


def test_ocultar_entradas_errores_registra_evento(monkeypatch):
    llamadas = []

    def fake_registrar(db, tipo, descripcion, actor_tipo=None, actor_codigo=None, metadata=None):
        llamadas.append((tipo, descripcion, actor_codigo, metadata))

    monkeypatch.setattr(
        "core.services.admin_service.registrar_evento_sistema",
        fake_registrar,
    )
    ocultos = cls.ocultar_entradas_errores(object(), [" a ", "a", "", "b"], "ADMIN001")
    assert ocultos == ["a", "b"]
    assert [c[1] for c in llamadas] == ["a", "b"]
    assert llamadas[0][0] == cls.TIPO_LOG_ERROR_OCULTO


def test_logs_errores_oculta_entradas_ya_marcadas(client, session_headers, monkeypatch):
    def fake_listar(*, project_id, filtro, page_size, page_token):
        return [_entrada_score()], None

    monkeypatch.setattr(cls, "listar_entradas", fake_listar)
    monkeypatch.setattr(cls, "listar_insert_ids_ocultos", lambda _db: {"insert-abc"})

    headers = session_headers("admin", "ADMIN001", permisos=["leer"])
    resp = client.get("/api/admin/logs/errores?severity=ERROR&horas=24", headers=headers)
    assert resp.status_code == 200
    assert resp.get_json()["entradas"] == []


def test_ocultar_logs_errores_requiere_escritura(client, session_headers):
    headers = session_headers("admin", "ADMIN001", permisos=["leer"])
    resp = client.post(
        "/api/admin/logs/errores/ocultar",
        json={"insert_ids": ["insert-abc"]},
        headers=headers,
    )
    assert resp.status_code == 403


def test_ocultar_logs_errores_persiste_ids(client, session_headers, monkeypatch):
    seen = {}

    def fake_ocultar(_db, insert_ids, admin_codigo):
        seen["ids"] = list(insert_ids)
        seen["admin"] = admin_codigo
        return ["insert-abc", "insert-def"]

    monkeypatch.setattr(cls, "ocultar_entradas_errores", fake_ocultar)
    headers = session_headers("admin", "ADMIN001", permisos=["leer", "escribir"])
    resp = client.post(
        "/api/admin/logs/errores/ocultar",
        json={"insert_ids": ["insert-abc", "insert-def"]},
        headers=headers,
    )
    assert resp.status_code == 200
    data = resp.get_json()
    assert data["status"] == "success"
    assert data["ocultos"] == ["insert-abc", "insert-def"]
    assert seen["ids"] == ["insert-abc", "insert-def"]
    assert seen["admin"] == "ADMIN001"


def test_logs_errores_permiso_logging_viewer(client, session_headers, monkeypatch):
    class PermissionDenied(Exception):
        pass

    def boom(**_kwargs):
        raise PermissionDenied("403 PERMISSION_DENIED")

    monkeypatch.setattr(cls, "listar_entradas", boom)

    headers = session_headers("admin", "ADMIN001", permisos=["leer"])
    resp = client.get("/api/admin/logs/errores", headers=headers)
    assert resp.status_code == 503
    data = resp.get_json()
    assert data["code"] == "logging_viewer_missing"
    assert "logging.viewer" in data["message"]


def test_paginacion_reutiliza_el_mismo_filtro_entre_paginas(monkeypatch):
    """El page_token de Cloud Logging exige el mismo filtro: la ventana se congela."""
    from datetime import timedelta

    vistos = []

    def fake_listar(*, project_id, filtro, page_size, page_token):
        vistos.append((filtro, page_token))
        return [_entrada_score()], ("gcp-2" if page_token is None else None)

    ahora = [datetime(2026, 11, 30, 8, 0, 0, tzinfo=timezone.utc)]
    monkeypatch.setattr(cls, "_ahora_utc", lambda: ahora[0])

    p1 = cls.consultar_logs_errores(severity="WARNING", horas=2, list_entries_fn=fake_listar)
    assert p1["filtro"]["desde"] == "2026-11-30T06:00:00Z"
    assert p1["filtro"]["hasta"] == "2026-11-30T08:00:00Z"
    token = p1["next_page_token"]
    assert token and token.startswith("rw1.")

    ahora[0] = ahora[0] + timedelta(minutes=3)  # la 2.ª página llega más tarde
    p2 = cls.consultar_logs_errores(severity="WARNING", horas=2, page_token=token, list_entries_fn=fake_listar)

    assert vistos[0][0] == vistos[1][0]  # filtro idéntico
    assert 'timestamp>="2026-11-30T06:00:00Z"' in vistos[0][0]
    assert 'timestamp<="2026-11-30T08:00:00Z"' in vistos[0][0]
    assert vistos[1][1] == "gcp-2"  # al API va el token original de Cloud Logging
    assert p2["next_page_token"] is None
    assert p2["filtro"]["desde"] == p1["filtro"]["desde"]


def test_paginacion_acepta_desde_hasta_explicitos(monkeypatch):
    vistos = []

    def fake_listar(*, project_id, filtro, page_size, page_token):
        vistos.append(filtro)
        return [], None

    cls.consultar_logs_errores(
        desde="2026-11-30T07:00:00Z", hasta="2026-11-30T08:30:00+00:00", list_entries_fn=fake_listar
    )
    assert 'timestamp>="2026-11-30T07:00:00Z"' in vistos[0]
    assert 'timestamp<="2026-11-30T08:30:00Z"' in vistos[0]


def test_paginacion_token_invalido_es_400(client, session_headers):
    headers = session_headers("admin", "ADMIN001", permisos=["leer"])
    resp = client.get("/api/admin/logs/errores?page_token=rw1.basura", headers=headers)
    assert resp.status_code == 400


def test_paginacion_http_dos_paginas_mismo_filtro(client, session_headers, monkeypatch):
    vistos = []

    def fake_listar(*, project_id, filtro, page_size, page_token):
        vistos.append((filtro, page_token))
        return [_entrada_score()], ("gcp-2" if page_token is None else None)

    monkeypatch.setattr(cls, "listar_entradas", fake_listar)
    headers = session_headers("admin", "ADMIN001", permisos=["leer"])
    d1 = client.get("/api/admin/logs/errores?severity=WARNING&horas=24", headers=headers).get_json()
    d2 = client.get(
        "/api/admin/logs/errores?severity=WARNING&horas=24&page_token=" + d1["next_page_token"],
        headers=headers,
    ).get_json()
    assert d2["status"] == "success"
    assert vistos[0][0] == vistos[1][0]
    assert vistos[1][1] == "gcp-2"
