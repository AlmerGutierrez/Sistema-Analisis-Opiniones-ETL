"""Validación y normalización de filas ANTES de entrar a staging (Python 3.9, sin acceso a base de datos).

Cada validar_* recibe una fila (dict) y devuelve (valores, motivo): si la fila es válida, `valores` es la tupla lista para
insertar (sin id_ejecucion ni fecha_extraccion) y `motivo` es None; si no, `valores` es None y `motivo` lista TODOS los
problemas encontrados. Los límites de longitud son los de las columnas de opiniones_staging (sql/03_staging.sql): un valor
demasiado largo es un rechazo de FILA, no un error del lote completo.
"""
import re
from datetime import datetime
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

Resultado = Tuple[Optional[tuple], Optional[str]]

CLASIFICACIONES = ("Positiva", "Neutra", "Negativa")
CANALES_SOCIALES = ("Facebook", "Instagram", "Twitter")
_EMAIL = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


class ErrorFuente(RuntimeError):
    """La fuente completa es inutilizable (columnas faltantes, API caída, credenciales inválidas...)."""


def verificar_columnas(encontradas: Optional[Iterable[str]], requeridas: Sequence[str], fuente: str) -> None:
    presentes = set(encontradas or [])
    faltan = [c for c in requeridas if c not in presentes]
    if faltan:
        raise ErrorFuente("%s: faltan columnas requeridas: %s" % (fuente, ", ".join(faltan)))


def normalizar_id(valor: Optional[str], prefijo: str) -> Optional[int]:
    """Espejo en Python de fn_normalizar_id (SQL): 'C007' -> 7 con prefijo 'C'; '7' y '007' -> 7; otro caso -> None."""
    texto = (valor or "").strip()
    m = re.match(r"^(?:%s)?([0-9]{1,9})$" % re.escape(prefijo), texto, re.IGNORECASE)
    if not m:
        return None
    numero = int(m.group(1))
    return numero if numero > 0 else None


class Validador:
    def __init__(self) -> None:
        self._errores = []  # type: List[str]

    @property
    def es_valida(self) -> bool:
        return not self._errores

    @property
    def motivo(self) -> str:
        return "; ".join(self._errores)

    def requerido(self, valor: Any, columna: str, maximo: Optional[int] = None) -> str:
        limpio = ("" if valor is None else str(valor)).strip()
        if not limpio:
            self._errores.append("%s vacío" % columna)
        elif maximo is not None and len(limpio) > maximo:
            self._errores.append("%s excede %d caracteres (%d)" % (columna, maximo, len(limpio)))
        return limpio

    def opcional(self, valor: Any, columna: str, maximo: int) -> Optional[str]:
        limpio = ("" if valor is None else str(valor)).strip()
        if not limpio:
            return None
        if len(limpio) > maximo:
            self._errores.append("%s excede %d caracteres (%d)" % (columna, maximo, len(limpio)))
        return limpio

    def email(self, valor: Any, columna: str, maximo: int) -> str:
        limpio = self.requerido(valor, columna, maximo)
        if limpio and not _EMAIL.match(limpio):
            self._errores.append("%s con formato inválido ('%s')" % (columna, limpio))
        return limpio

    def fecha(self, valor: Any, columna: str) -> str:
        texto = valor.isoformat() if hasattr(valor, "isoformat") else ("" if valor is None else str(valor)).strip()
        try:
            return datetime.strptime(texto[:10] if len(texto) > 10 else texto, "%Y-%m-%d").strftime("%Y-%m-%d")
        except ValueError:
            self._errores.append("%s no tiene el formato AAAA-MM-DD ('%s')" % (columna, texto))
            return ""

    def entero(self, valor: Any, columna: str, minimo: int, maximo: int) -> int:
        try:
            numero = int(str(valor).strip())
        except (TypeError, ValueError):
            self._errores.append("%s no es un entero ('%s')" % (columna, valor))
            return 0
        if numero < minimo or numero > maximo:
            self._errores.append("%s fuera de rango (%d; permitido %d a %d)" % (columna, numero, minimo, maximo))
        return numero

    def catalogo(self, valor: Any, columna: str, permitidos: Sequence[str]) -> str:
        limpio = ("" if valor is None else str(valor)).strip()
        if limpio not in permitidos:
            self._errores.append("%s no permitido ('%s'; valores: %s)" % (columna, limpio, ", ".join(permitidos)))
        return limpio


def _resultado(v: Validador, valores: tuple) -> Resultado:
    return (valores, None) if v.es_valida else (None, v.motivo)


def validar_cliente(fila: Dict[str, Any]) -> Resultado:
    v = Validador()
    return _resultado(v, (v.requerido(fila.get("IdCliente"), "IdCliente", 20),
                          v.requerido(fila.get("Nombre"), "Nombre", 100),
                          v.email(fila.get("Email"), "Email", 150)))


def validar_producto(fila: Dict[str, Any]) -> Resultado:
    v = Validador()
    return _resultado(v, (v.requerido(fila.get("IdProducto"), "IdProducto", 20),
                          v.requerido(fila.get("Nombre"), "Nombre", 100),
                          v.requerido(fila.get("Categoría"), "Categoría", 50)))


def validar_encuesta(fila: Dict[str, Any]) -> Resultado:
    v = Validador()
    return _resultado(v, (v.requerido(fila.get("IdOpinion"), "IdOpinion", 20),
                          v.requerido(fila.get("IdCliente"), "IdCliente", 20),
                          v.requerido(fila.get("IdProducto"), "IdProducto", 20),
                          v.fecha(fila.get("Fecha"), "Fecha"),
                          v.requerido(fila.get("Comentario"), "Comentario"),
                          v.catalogo(fila.get("Clasificación"), "Clasificación", CLASIFICACIONES),
                          v.entero(fila.get("PuntajeSatisfacción"), "PuntajeSatisfacción", 1, 5),
                          v.requerido(fila.get("Fuente"), "Fuente", 30)))


def validar_resena(fila: Dict[str, Any]) -> Resultado:
    v = Validador()
    return _resultado(v, (v.requerido(fila.get("IdReview"), "IdReview", 20),
                          v.requerido(fila.get("IdCliente"), "IdCliente", 20),
                          v.requerido(fila.get("IdProducto"), "IdProducto", 20),
                          v.fecha(fila.get("Fecha"), "Fecha"),
                          v.requerido(fila.get("Comentario"), "Comentario"),
                          v.entero(fila.get("Rating"), "Rating", 1, 5)))


def validar_comentario_social(fila: Dict[str, Any]) -> Resultado:
    """id_cliente es OPCIONAL (comentario anónimo); si viene, no puede exceder 20 caracteres."""
    v = Validador()
    return _resultado(v, (v.requerido(fila.get("id_comentario"), "id_comentario", 20),
                          v.opcional(fila.get("id_cliente"), "id_cliente", 20),
                          v.requerido(fila.get("id_producto"), "id_producto", 20),
                          v.catalogo(fila.get("canal"), "canal", CANALES_SOCIALES),
                          v.fecha(fila.get("fecha"), "fecha"),
                          v.requerido(fila.get("comentario"), "comentario")))
