"""Clasificador local y conservador para Entre aliados.

No usa modelos externos: solo considera el texto enviado y una ventana corta de
mensajes de la propia sala. No aplica sanciones ni modifica el score.
"""
from __future__ import annotations

import re
import unicodedata
from typing import Iterable


def _normalizar(texto: str) -> str:
    texto = unicodedata.normalize("NFKD", str(texto or "").lower())
    return "".join(c for c in texto if not unicodedata.combining(c))


_OPORTUNIDAD = re.compile(
    r"\b(tengo un cliente|me ha salido un trabajo|busco un (?:fontanero|electricista|\w+)|"
    r"alg[uú]n (?:fontanero|electricista|profesional|compa[nñ]ero)|no puedo atender|"
    r"necesita un (?:fontanero|electricista|profesional)|para colaborar)\b"
)
_REFERENCIA_CONCRETA = re.compile(
    r"\b(ese trabajo|este trabajo|el trabajo|la obra|ese cliente|para este encargo|"
    r"te lo hago|te lo puedo hacer|te cobrar[ií]a|te costar[ií]a|por \d+|\d+\s*(?:€|euros?))\b"
)
_NEGOCIACION = re.compile(
    r"\b(acepto|te acepto|cerramos|llegamos a un acuerdo|si te parece|si quieres,? (?:te lo hago|lo hago)|"
    r"si llegamos a un acuerdo|podr[ií]a empezar|puedo empezar|empiezo|empezar[ií]a|por (?:solo )?\d+|"
    r"te lo dejo en|mi precio para (?:ese|este) trabajo|te lo podr[ií]a hacer)\b"
)
_Evasion = re.compile(
    r"\b(fuera de ruana|sin pasar por ruana|sin registrarlo|evitar (?:la )?comisi[oó]n|"
    r"evitar el 5|no pagar (?:el )?5|p[aá]game directamente|p[aá]game por fuera|"
    r"te pago directamente|cerramos por fuera|por whatsapp y no lo metemos|sin usar ruana)\b"
)
_EVASION_EXPLICITA = re.compile(r"\b(evitar (?:la )?comision|evitar el 5|no pagar (?:el )?5|te pago directamente|p[aá]game directamente|p[aá]game por fuera|fuera de ruana)\b")
_CONTACTO = re.compile(r"\b(p[aá]same|dame|te paso|mi n[uú]mero|mi whatsapp|escr[ií]beme al)\b")
_ACEPTACION = re.compile(r"\b(acepto|trato hecho|de acuerdo|confirmado|lo cerramos|queda cerrado|adelante)\b")
_PRECIO_TRABAJO = re.compile(r"\b(te costar[ií]a|cu[aá]nto te cobrar[ií]a|presupuesto para (?:ese|este) trabajo|por ese trabajo|para esa obra)\b")
_CIERRE_CONDICIONES = re.compile(r"\b(empezamos manana|empiezo manana|quedamos manana|te lo hago|lo hacemos manana)\b")


def clasificar(texto: str, contexto: Iterable[str] = ()) -> dict:
    """Devuelve nivel 0..3, motivo interno y CTA sugerida.

    Lo comercial general (precios del sector, proveedores, herramientas) queda en
    nivel 0. Nivel 3 exige una señal explícita de cierre/evasión ligada a trabajo.
    """
    msg = _normalizar(texto)
    historial = " ".join(_normalizar(x) for x in list(contexto)[-6:])
    combinado = f"{historial} {msg}".strip()
    oportunidad = bool(_OPORTUNIDAD.search(msg))
    oportunidad_contexto = bool(_OPORTUNIDAD.search(historial))
    concreta = bool(_REFERENCIA_CONCRETA.search(combinado))
    negociacion = bool(_NEGOCIACION.search(msg) or (_NEGOCIACION.search(combinado) and concreta))
    evasion = bool(_Evasion.search(msg) and (oportunidad or concreta or negociacion or _EVASION_EXPLICITA.search(msg)))
    cierre = bool(_ACEPTACION.search(msg) and (concreta or oportunidad or _NEGOCIACION.search(historial) or (_CIERRE_CONDICIONES.search(msg) and re.search(r"\b\d{2,5}\b", msg))))
    contacto_cierre = bool(_CONTACTO.search(msg) and (concreta or oportunidad) and negociacion)

    if evasion or cierre or contacto_cierre:
        motivo = "evasion_explicita" if evasion else "cierre_comercial"
        return {"nivel": 3, "motivo": motivo, "cta": "encargo", "requiere_confirmacion": False}
    if oportunidad:
        return {"nivel": 1, "motivo": "posible_oportunidad", "cta": "encargo", "requiere_confirmacion": False}
    if negociacion or (concreta and _REFERENCIA_CONCRETA.search(msg)) or (_PRECIO_TRABAJO.search(msg) and (concreta or oportunidad_contexto)):
        return {"nivel": 2, "motivo": "posible_negociacion", "cta": "encargo", "requiere_confirmacion": True}
    return {"nivel": 0, "motivo": "conversacion_general", "cta": None, "requiere_confirmacion": False}
