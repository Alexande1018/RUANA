"""Validación de códigos postales españoles reales."""
from __future__ import annotations

from functools import lru_cache
from typing import FrozenSet, Optional, Tuple

from core.db_constants import RUANA_ROOT

MENSAJE_CP_INEXISTENTE = "Ese código postal no existe"
_LISTA_PATH = RUANA_ROOT / "config" / "codigos_postales_es.txt"
_PREF_MIN = 1
_PREF_MAX = 52


def normalizar_codigo_postal(valor) -> str:
    """Quita todos los espacios (y demás blancos) del valor."""
    return "".join(ch for ch in str(valor or "") if not ch.isspace())


def _formato_provincia_ok(cp: str) -> bool:
    if len(cp) != 5 or not cp.isdigit():
        return False
    pref = int(cp[:2])
    return _PREF_MIN <= pref <= _PREF_MAX


@lru_cache(maxsize=1)
def _cargar_lista() -> FrozenSet[str]:
    cps = set()
    try:
        with open(_LISTA_PATH, encoding="utf-8") as fh:
            for line in fh:
                line = line.strip()
                if not line or line.startswith("#"):
                    continue
                cps.add(line)
    except OSError:
        return frozenset()
    return frozenset(cps)


def validar_codigo_postal_es(
    valor, *, obligatorio: bool = False
) -> Tuple[Optional[str], Optional[str]]:
    """Valida un CP español real.

    Devuelve ``(cp_normalizado, None)`` si es válido.
    Si está vacío y ``obligatorio`` es falso, ``("", None)``.
    En cualquier otro caso, ``(None, "Ese código postal no existe")``.

    Si no se puede cargar la lista, se aplica solo la regla de formato
    (5 dígitos, prefijo 01-52) para no bloquear altas.
    """
    cp = normalizar_codigo_postal(valor)
    if not cp:
        if obligatorio:
            return None, MENSAJE_CP_INEXISTENTE
        return "", None
    if not _formato_provincia_ok(cp):
        return None, MENSAJE_CP_INEXISTENTE
    lista = _cargar_lista()
    if lista and cp not in lista:
        return None, MENSAJE_CP_INEXISTENTE
    return cp, None


def es_codigo_postal_espanol(valor) -> bool:
    cp, err = validar_codigo_postal_es(valor, obligatorio=True)
    return err is None and bool(cp)
