import pytest
from core.services import grupo_service
from RUANA.tests.test_directorio_cp_filter import sqlite_db, _crear_activo

@pytest.fixture(autouse=True)
def modo_provincial(monkeypatch):
    monkeypatch.setenv('RUANA_MODO_PROVINCIAL', '1')

def test_provincia_unica_y_oficios_repetidos(sqlite_db):
    g1 = sqlite_db.crear_grupo_en_cp("28001")
    g2 = sqlite_db.crear_grupo_en_cp("28901")
    g3 = sqlite_db.crear_grupo_en_cp("45001")
    assert g1["id"] == g2["id"]
    assert g1["id"] != g3["id"]
    _crear_activo(sqlite_db, "93001", "Madrid", "28001", None)
    _crear_activo(sqlite_db, "93002", "Getafe", "28901", None)
    _crear_activo(sqlite_db, "93003", "Toledo", "45001", None)
    a = sqlite_db.obtener_aliado_por_codigo("93001")
    b = sqlite_db.obtener_aliado_por_codigo("93002")
    assert a["grupo_id"] == b["grupo_id"] == g1["id"]
    assert b["estado"] == "activo"
    assert {x["codigo"] for x in sqlite_db.listar_aliados_directorio_grupo("93001")} == {"93002"}

def test_grupo_provincial_no_se_disuelve(sqlite_db):
    g = sqlite_db.crear_grupo_en_cp("45001")
    sqlite_db.procesar_viabilidad_grupo(g["id"])
    assert sqlite_db.obtener_grupo_por_id(g["id"])["estado"] == "activo"
