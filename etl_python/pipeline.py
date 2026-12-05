"""ETL 100% Python (PyMySQL, DB-API 2.0) — compatible con Python 3.9.

Flujo: [bloqueo de instancia única] -> staging limpio -> extracción concurrente de 5 fuentes (cada una VALIDA sus filas,
registra los rechazos en lote y es atómica: si falla, no deja nada a medias) -> carga del DW: 5 dimensiones en paralelo y,
solo si TODAS terminaron bien, limpieza + carga de fact_opinion en UNA transacción.
"""
import csv
import json
import logging
import time
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Callable, Dict, Iterable, Iterator, List, Optional, Tuple

import pymysql
import pymysql.cursors

from .config import ConfiguracionEtl, conectar
from .validacion import (ErrorFuente, validar_cliente, validar_comentario_social, validar_encuesta, validar_producto,
                         validar_resena, verificar_columnas)

logger = logging.getLogger("opiniones_etl")

NOMBRE_BLOQUEO = "opiniones_etl_ejecucion"
RECHAZOS_DETALLADOS_EN_LOG = 20     # a partir de aquí el detalle por fila baja a DEBUG (todo queda en stg_rechazo)
MAX_PAGINAS_API = 1000              # corte de seguridad contra paginación infinita


# --------------------------------------------------------------------------- resúmenes
@dataclass
class ResumenFuente:
    fuente: str
    leidas: int = 0
    guardadas: int = 0
    rechazadas: int = 0
    ms: float = 0.0
    error: Optional[str] = None

    @property
    def fallo(self) -> bool:
        return self.error is not None


@dataclass
class ResumenCarga:
    nombre: str
    leidas: int = 0
    insertadas: int = 0
    actualizadas: int = 0
    rechazadas: int = 0
    ms: float = 0.0
    eliminadas: int = 0          # solo fact_opinion: filas borradas por la limpieza previa
    error: Optional[str] = None

    @property
    def fallo(self) -> bool:
        return self.error is not None


@dataclass
class ResumenDw:
    dimensiones: List[ResumenCarga] = field(default_factory=list)
    fact: Optional[ResumenCarga] = None
    omitida_por: Optional[str] = None     # motivo si no se cargaron los hechos

    @property
    def hay_fallos(self) -> bool:
        return any(d.fallo for d in self.dimensiones) or (self.fact is not None and self.fact.fallo) \
            or self.omitida_por is not None


def _ahora_utc() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")


# --------------------------------------------------------------------------- bloqueo de instancia única
@contextmanager
def bloqueo_instancia(cfg: ConfiguracionEtl) -> Iterator[bool]:
    """GET_LOCK de MySQL durante toda la ejecución. Rinde True si se obtuvo y False si otra instancia ya está corriendo.
    El bloqueo es de sesión: si el proceso muere, MySQL lo libera al cerrarse la conexión (no queda uno huérfano)."""
    conn = conectar(cfg, cfg.db_staging)
    obtenido = False
    try:
        with conn.cursor() as cur:
            cur.execute("SELECT GET_LOCK(%s, 0)", (NOMBRE_BLOQUEO,))
            fila = cur.fetchone()
            obtenido = bool(fila and fila[0] == 1)
        yield obtenido
    finally:
        try:
            if obtenido:
                with conn.cursor() as cur:
                    cur.execute("SELECT RELEASE_LOCK(%s)", (NOMBRE_BLOQUEO,))
        except pymysql.MySQLError:
            pass          # al cerrar la conexión MySQL libera el bloqueo igualmente
        conn.close()


# --------------------------------------------------------------------------- control de la ejecución en staging
_TABLAS_STAGING = ("stg_cliente", "stg_producto", "stg_encuesta", "stg_resena", "stg_comentario_social")


def preparar_staging(cfg: ConfiguracionEtl, id_ejecucion: str) -> None:
    conn = conectar(cfg, cfg.db_staging)
    try:
        with conn.cursor() as cur:
            for tabla in _TABLAS_STAGING:       # lista fija: los nombres nunca vienen de fuera
                cur.execute("TRUNCATE TABLE " + tabla)
            cur.execute("INSERT INTO stg_ejecucion (id_ejecucion, inicio, estado) VALUES (%s, %s, 'EN_PROCESO')",
                        (id_ejecucion, _ahora_utc()))
        conn.commit()
    finally:
        conn.close()


def finalizar_staging(cfg: ConfiguracionEtl, id_ejecucion: str, estado: str) -> None:
    conn = conectar(cfg, cfg.db_staging)
    try:
        with conn.cursor() as cur:
            cur.execute("UPDATE stg_ejecucion SET fin = %s, estado = %s WHERE id_ejecucion = %s",
                        (_ahora_utc(), estado, id_ejecucion))
        conn.commit()
    finally:
        conn.close()


# --------------------------------------------------------------------------- extracción
Filas = Iterable[Tuple[int, Dict[str, Any]]]


def _procesar_fuente(cfg: ConfiguracionEtl, nombre: str, filas: Callable[[], Filas],
                     validar: Callable[[Dict[str, Any]], Tuple[Optional[tuple], Optional[str]]],
                     sql_insert: str, id_ejecucion: str, ahora: str) -> ResumenFuente:
    """Valida, inserta por lotes y registra rechazos por lote, TODO en una transacción: si la fuente falla a mitad,
    se hace rollback y no queda nada parcial. Un fallo se devuelve en el resumen (no se propaga), así una fuente caída
    no detiene a las demás."""
    t0 = time.perf_counter()
    resumen = ResumenFuente(nombre)
    conn = None
    try:
        conn = conectar(cfg, cfg.db_staging)
        lote = []        # type: List[tuple]
        rechazos = []    # type: List[tuple]
        with conn.cursor() as cur:
            for numero, fila in filas():
                resumen.leidas += 1
                valores, motivo = validar(fila)
                if motivo is not None:
                    resumen.rechazadas += 1
                    nivel = logging.WARNING if resumen.rechazadas <= RECHAZOS_DETALLADOS_EN_LOG else logging.DEBUG
                    logger.log(nivel, "[%s] fila %d rechazada: %s", nombre, numero, motivo)
                    rechazos.append((id_ejecucion, nombre, numero, motivo[:255], ahora))
                    if len(rechazos) >= cfg.tamano_lote:
                        _volcar_rechazos(cur, rechazos)
                    continue
                lote.append(valores + (id_ejecucion, ahora))
                if len(lote) >= cfg.tamano_lote:
                    cur.executemany(sql_insert, lote)
                    resumen.guardadas += len(lote)
                    lote.clear()
            if lote:
                cur.executemany(sql_insert, lote)
                resumen.guardadas += len(lote)
            _volcar_rechazos(cur, rechazos)
        conn.commit()
        if resumen.rechazadas > RECHAZOS_DETALLADOS_EN_LOG:
            logger.warning("[%s] %d filas rechazadas en total (solo se detallaron las primeras %d; el resto está en stg_rechazo)",
                           nombre, resumen.rechazadas, RECHAZOS_DETALLADOS_EN_LOG)
    except Exception as e:  # noqa: BLE001 - se informa en el resumen y se sigue con las otras fuentes
        if conn is not None:
            try:
                conn.rollback()
            except pymysql.MySQLError:
                pass
        resumen.guardadas = 0
        resumen.error = "%s: %s" % (type(e).__name__, e)
        logger.error("[%s] la extracción falló: %s", nombre, resumen.error)
    finally:
        if conn is not None:
            conn.close()
        resumen.ms = (time.perf_counter() - t0) * 1000
    return resumen


def _volcar_rechazos(cur, rechazos: List[tuple]) -> None:
    if rechazos:
        cur.executemany("INSERT INTO stg_rechazo (id_ejecucion, fuente, fila, motivo, fecha_registro) "
                        "VALUES (%s, %s, %s, %s, %s)", rechazos)
        rechazos.clear()


def _filas_csv(ruta, columnas: Tuple[str, ...], fuente: str) -> Callable[[], Filas]:
    def generar() -> Filas:
        with ruta.open("r", encoding="utf-8-sig", newline="") as f:
            lector = csv.DictReader(f)
            verificar_columnas(lector.fieldnames, columnas, fuente)
            for fila in lector:
                yield lector.line_num, fila
    return generar


def _filas_bd_resenas(cfg: ConfiguracionEtl) -> Callable[[], Filas]:
    def generar() -> Filas:
        conn = conectar(cfg, cfg.db_oltp)
        try:
            with conn.cursor(pymysql.cursors.DictCursor) as cur:
                cur.execute("SELECT IdReview, IdCliente, IdProducto, Fecha, Comentario, Rating "
                            "FROM web_reviews ORDER BY IdReview")
                for numero, fila in enumerate(cur.fetchall(), start=1):
                    yield numero, fila
        finally:
            conn.close()
    return generar


def _leer_pagina_api(cfg: ConfiguracionEtl, pagina: int) -> Dict[str, Any]:
    """Una página de la API con reintentos (espera exponencial) SOLO ante errores transitorios (5xx, 429, red, timeout).
    401/403 y demás errores 4xx no se reintentan: reintentar no los arregla."""
    params = urllib.parse.urlencode({"pagina": pagina, "tamano": 200})
    url = "%s/api/v1/comentarios-sociales?%s" % (cfg.api_base_url, params)
    for intento in range(cfg.api_reintentos + 1):
        req = urllib.request.Request(url)
        if cfg.api_key:
            req.add_header("X-API-Key", cfg.api_key)
        try:
            with urllib.request.urlopen(req, timeout=cfg.api_timeout_seg) as resp:
                return json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as e:
            if e.code in (401, 403):
                raise ErrorFuente("La API rechazó la API_KEY (HTTP %d). Revisa API_KEY en api/.env." % e.code)
            transitorio = e.code == 429 or e.code >= 500
            if not transitorio or intento >= cfg.api_reintentos:
                raise ErrorFuente("La API respondió HTTP %d en %s" % (e.code, url))
        except (urllib.error.URLError, TimeoutError, ConnectionError) as e:
            if intento >= cfg.api_reintentos:
                raise ErrorFuente("No se pudo conectar con la API (%s): %s" % (cfg.api_base_url, e))
        espera = cfg.api_espera_seg * (2 ** intento)
        logger.warning("[API] error transitorio; reintento %d/%d en %.1f s", intento + 1, cfg.api_reintentos, espera)
        time.sleep(espera)
    raise ErrorFuente("API sin respuesta")      # inalcanzable; satisface al analizador


def _filas_api(cfg: ConfiguracionEtl) -> Callable[[], Filas]:
    def generar() -> Filas:
        numero = 0
        for pagina in range(1, MAX_PAGINAS_API + 1):
            carga = _leer_pagina_api(cfg, pagina)
            if "datos" not in carga:
                raise ErrorFuente("Respuesta inesperada de la API: falta el campo 'datos'")
            datos = carga["datos"]
            for fila in datos:
                numero += 1
                yield numero, fila
            if not datos or not carga.get("hay_mas", False):     # página vacía = corte aunque diga hay_mas
                return
        raise ErrorFuente("La API superó el máximo de %d páginas (posible paginación infinita)" % MAX_PAGINAS_API)
    return generar


def ejecutar_extraccion(cfg: ConfiguracionEtl, id_ejecucion: str) -> List[ResumenFuente]:
    ahora = _ahora_utc()
    tareas = [
        ("CSV: clientes", _filas_csv(cfg.ruta_clientes, ("IdCliente", "Nombre", "Email"), "CSV: clientes"), validar_cliente,
         "INSERT INTO stg_cliente (id_cliente, nombre, email, id_ejecucion, fecha_extraccion) VALUES (%s, %s, %s, %s, %s)"),
        ("CSV: productos", _filas_csv(cfg.ruta_productos, ("IdProducto", "Nombre", "Categoría"), "CSV: productos"),
         validar_producto,
         "INSERT INTO stg_producto (id_producto, nombre, categoria, id_ejecucion, fecha_extraccion) VALUES (%s, %s, %s, %s, %s)"),
        ("CSV: encuestas internas",
         _filas_csv(cfg.ruta_encuestas, ("IdOpinion", "IdCliente", "IdProducto", "Fecha", "Comentario", "Clasificación",
                                         "PuntajeSatisfacción", "Fuente"), "CSV: encuestas internas"),
         validar_encuesta,
         "INSERT INTO stg_encuesta (id_opinion, id_cliente, id_producto, fecha, comentario, clasificacion, puntaje, fuente, "
         "id_ejecucion, fecha_extraccion) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)"),
        ("BD relacional: reseñas web", _filas_bd_resenas(cfg), validar_resena,
         "INSERT INTO stg_resena (id_resena, id_cliente, id_producto, fecha, comentario, rating, id_ejecucion, "
         "fecha_extraccion) VALUES (%s, %s, %s, %s, %s, %s, %s, %s)"),
        ("API REST: comentarios sociales", _filas_api(cfg), validar_comentario_social,
         "INSERT INTO stg_comentario_social (id_comentario, id_cliente, id_producto, canal, fecha, comentario, id_ejecucion, "
         "fecha_extraccion) VALUES (%s, %s, %s, %s, %s, %s, %s, %s)"),
    ]
    with ThreadPoolExecutor(max_workers=cfg.max_paralelismo) as pool:
        futuros = [pool.submit(_procesar_fuente, cfg, n, f, v, sql, id_ejecucion, ahora) for n, f, v, sql in tareas]
        return [fut.result() for fut in futuros]      # _procesar_fuente nunca lanza: devuelve el error en el resumen


# --------------------------------------------------------------------------- carga del DW
def _llamar_sp(conn, nombre: str, args: list, n_out: int) -> Tuple[int, ...]:
    """callproc + lectura de los últimos n_out parámetros OUT (PyMySQL los deja en @_<sp>_<posición>)."""
    with conn.cursor() as cur:
        cur.callproc(nombre, args)
        primero = len(args) - n_out
        cols = ", ".join("@_%s_%d" % (nombre, i) for i in range(primero, len(args)))
        cur.execute("SELECT " + cols)
        return tuple(int(x or 0) for x in cur.fetchone())


def _cargar_dimension(cfg: ConfiguracionEtl, nombre: str, sp: str, args: list) -> ResumenCarga:
    t0 = time.perf_counter()
    resumen = ResumenCarga(nombre)
    conn = None
    try:
        conn = conectar(cfg, cfg.db_dw)
        resumen.leidas, resumen.insertadas, resumen.actualizadas, resumen.rechazadas = _llamar_sp(conn, sp, args, 4)
        conn.commit()
    except Exception as e:  # noqa: BLE001
        if conn is not None:
            try:
                conn.rollback()
            except pymysql.MySQLError:
                pass
        resumen.error = "%s: %s" % (type(e).__name__, e)
        logger.error("[DW: %s] la carga falló: %s", nombre, resumen.error)
    finally:
        if conn is not None:
            conn.close()
        resumen.ms = (time.perf_counter() - t0) * 1000
    return resumen


def _cargar_hechos(cfg: ConfiguracionEtl, id_ejecucion: str) -> ResumenCarga:
    """Limpieza previa (sp_limpiar_facts) + carga (sp_cargar_fact_opinion) en UNA transacción: si la carga falla, el
    rollback restaura lo que había en fact_opinion (la limpieza usa DELETE, que es transaccional, no TRUNCATE)."""
    t0 = time.perf_counter()
    resumen = ResumenCarga("fact_opinion")
    conn = None
    try:
        conn = conectar(cfg, cfg.db_dw)
        (resumen.eliminadas,) = _llamar_sp(conn, "sp_limpiar_facts", [id_ejecucion, 0], 1)
        resumen.leidas, resumen.insertadas, resumen.actualizadas, resumen.rechazadas = _llamar_sp(
            conn, "sp_cargar_fact_opinion", [id_ejecucion, 0, 0, 0, 0], 4)
        conn.commit()
    except Exception as e:  # noqa: BLE001
        if conn is not None:
            try:
                conn.rollback()
            except pymysql.MySQLError:
                pass
        resumen.error = "%s: %s" % (type(e).__name__, e)
        logger.error("[DW: fact_opinion] la carga falló; se restauró el estado anterior (rollback): %s", resumen.error)
    finally:
        if conn is not None:
            conn.close()
        resumen.ms = (time.perf_counter() - t0) * 1000
    return resumen


def ejecutar_carga_dw(cfg: ConfiguracionEtl, id_ejecucion: str) -> ResumenDw:
    dimensiones = [
        ("dim_sentimiento", "sp_cargar_dim_sentimiento", [id_ejecucion, 0, 0, 0, 0]),
        ("dim_fuente", "sp_cargar_dim_fuente", [id_ejecucion, 0, 0, 0, 0]),
        ("dim_tiempo", "sp_cargar_dim_tiempo", [id_ejecucion, None, None, 0, 0, 0, 0]),
        ("dim_producto", "sp_cargar_dim_producto", [id_ejecucion, 0, 0, 0, 0]),
        ("dim_cliente", "sp_cargar_dim_cliente", [id_ejecucion, 0, 0, 0, 0]),
    ]
    resumen = ResumenDw()
    with ThreadPoolExecutor(max_workers=cfg.max_paralelismo) as pool:
        futuros = [pool.submit(_cargar_dimension, cfg, n, sp, a) for n, sp, a in dimensiones]
        resumen.dimensiones = [f.result() for f in futuros]

    fallidas = [d.nombre for d in resumen.dimensiones if d.fallo]
    if fallidas:
        resumen.omitida_por = "fact_opinion NO se cargó porque fallaron dimensiones: %s" % ", ".join(fallidas)
        logger.error(resumen.omitida_por)
        return resumen
    resumen.fact = _cargar_hechos(cfg, id_ejecucion)
    return resumen
