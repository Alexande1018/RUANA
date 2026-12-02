"""Pruebas del clasificador local de «Entre aliados»."""
from RUANA.core.services.comunidad_clasificador import clasificar


def test_conversacion_general_no_se_marca():
    r = clasificar("Hola a todos, ¿qué tal la semana?")
    assert r["nivel"] == 0
    assert r["cta"] is None


def test_recomendar_proveedor_es_conversacion_general():
    r = clasificar("Yo uso la marca X para fontanería, va muy bien")
    assert r["nivel"] == 0


def test_oportunidad_de_trabajo_se_marca_nivel_1():
    r = clasificar("Tengo un cliente que busca fontanero en Vallecas")
    assert r["nivel"] == 1
    assert r["cta"] == "encargo"


def test_precio_concreto_pide_confirmacion():
    r = clasificar("Te costaría 200 € y lo hago el martes", ["Tengo un cliente que busca fontanero"])
    assert r["nivel"] == 2
    assert r["requiere_confirmacion"] is True


def test_aceptacion_con_contexto_de_trabajo_pide_confirmacion():
    r = clasificar("Acepto, quedamos mañana y lo cerramos", ["Tengo un cliente que busca fontanero"])
    assert r["nivel"] == 2


def test_pedir_contacto_para_cerrar_pide_confirmacion():
    r = clasificar("Pásame tu número y lo cerramos por WhatsApp", ["Busco un electricista para una obra"])
    assert r["nivel"] == 2


def test_evasion_explicita_se_bloquea():
    r = clasificar("Fuera de RUANA te lo dejo más barato", ["Tengo un cliente con una obra"])
    assert r["nivel"] == 3
    assert r["motivo"] == "evasion_explicita"


def test_necesita_profesional_es_oportunidad():
    r = clasificar("Necesita un profesional para pintar un piso")
    assert r["nivel"] == 1


def test_texto_vacio_no_rompe():
    r = clasificar("", ())
    assert r["nivel"] == 0


def test_mayusculas_y_acentos_se_normalizan():
    r = clasificar("FUERA DE RÚANA TE LO DEJO MÁS BARATO", ["tengo un cliente"])
    assert r["nivel"] == 3
