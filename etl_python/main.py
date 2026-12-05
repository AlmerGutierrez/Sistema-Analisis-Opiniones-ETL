"""Punto de entrada:  api/.venv/bin/python -m etl_python.main

Códigos de salida:  0 = correcto | 1 = error (configuración, base de datos o inesperado)
                    2 = alguna fuente o carga del DW falló | 3 = ya hay otra instancia del ETL ejecutándose
"""
import logging
import sys
import time
import uuid
from pathlib import Path

from .config import ConfiguracionEtl, ErrorConfiguracion
from .pipeline import (ResumenDw, bloqueo_instancia, ejecutar_carga_dw, ejecutar_extraccion, finalizar_staging,
                       preparar_staging)

OK, ERROR, FALLO_PARCIAL, YA_EN_EJECUCION = 0, 1, 2, 3


def _registrar_dw(log: logging.Logger, dw: ResumenDw) -> None:
    log.info("=== RESUMEN DE CARGA DE DIMENSIONES DW (Python) ===")
    for d in dw.dimensiones:
        log.info("%-22s leídas=%5d insertadas=%5d actualizadas=%4d rechazadas=%4d %7.1f ms %s", d.nombre, d.leidas,
                 d.insertadas, d.actualizadas, d.rechazadas, d.ms, "FALLÓ: " + d.error if d.fallo else "OK")
    if dw.fact is not None:
        f = dw.fact
        log.info("=== RESUMEN DE LIMPIEZA Y CARGA DE HECHOS DW (Python) ===")
        log.info("%-22s limpiadas=%5d leídas=%5d insertadas=%5d rechazadas=%4d %7.1f ms %s", f.nombre, f.eliminadas,
                 f.leidas, f.insertadas, f.rechazadas, f.ms, "FALLÓ: " + f.error if f.fallo else "OK")


def main() -> int:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s", datefmt="%H:%M:%S")
    log = logging.getLogger("opiniones_etl")
    raiz = Path(__file__).resolve().parent.parent
    try:
        cfg = ConfiguracionEtl.desde_entorno(raiz)
    except ErrorConfiguracion as e:
        log.error("Configuración inválida: %s", e)
        return ERROR

    id_ejecucion = str(uuid.uuid4())
    t_global = time.perf_counter()
    en_staging = False
    try:
        with bloqueo_instancia(cfg) as obtenido:
            if not obtenido:
                log.warning("Otra instancia del ETL ya está en ejecución; esta ejecución se cancela.")
                return YA_EN_EJECUCION

            log.info("Iniciando ejecución ETL 100%% Python (id_ejecucion=%s)", id_ejecucion)
            preparar_staging(cfg, id_ejecucion)
            en_staging = True

            fuentes = ejecutar_extraccion(cfg, id_ejecucion)
            log.info("=== RESUMEN DE EXTRACCIÓN A STAGING (Python) ===")
            for r in fuentes:
                log.info("%-32s leídas=%5d guardadas=%5d rechazadas=%4d %7.1f ms %s", r.fuente, r.leidas, r.guardadas,
                         r.rechazadas, r.ms, "FALLÓ: " + r.error if r.fallo else "OK")

            hay_fallos = any(r.fallo for r in fuentes)
            if hay_fallos and cfg.omitir_dw_si_hay_errores:
                log.error("La carga del DW se OMITE porque alguna fuente falló (ETL_OMITIR_DW_SI_HAY_ERRORES=true).")
                finalizar_staging(cfg, id_ejecucion, "FALLIDA")
                return FALLO_PARCIAL

            dw = ejecutar_carga_dw(cfg, id_ejecucion)
            _registrar_dw(log, dw)
            fallo = hay_fallos or dw.hay_fallos
            finalizar_staging(cfg, id_ejecucion, "FALLIDA" if fallo else "COMPLETADA")
            log.info("Pipeline ETL %s en %.1f ms", "terminó CON ERRORES" if fallo else "completado exitosamente",
                     (time.perf_counter() - t_global) * 1000)
            return FALLO_PARCIAL if fallo else OK
    except ErrorConfiguracion as e:
        log.error("%s", e)
        return ERROR
    except Exception:  # noqa: BLE001 - cualquier fallo inesperado: se registra y se marca la ejecución como fallida
        log.exception("El ETL terminó con un error no controlado")
        if en_staging:
            try:
                finalizar_staging(cfg, id_ejecucion, "FALLIDA")
            except Exception:  # noqa: BLE001
                log.error("Además, no se pudo marcar la ejecución como FALLIDA en stg_ejecucion")
        return ERROR


if __name__ == "__main__":
    sys.exit(main())
