"""Estado del ETL en Python: conteos de staging y del DW, y registros rechazados (bitácora stg_rechazo)."""
from typing import List, Optional

from fastapi import APIRouter, Depends, Query

from ..config import config
from ..db import consultar, numero
from ..esquemas import ConteoTabla, FilaRechazo
from ..seguridad import exigir_api_key

router = APIRouter(prefix="/api/v1/etl", tags=["Estado del ETL"], dependencies=[Depends(exigir_api_key)])

# Lista fija de tablas: los nombres nunca vienen del usuario.
_TABLAS = [
    (config.DB_STAGING, ["stg_ejecucion", "stg_rechazo", "stg_cliente", "stg_producto", "stg_encuesta", "stg_resena",
                         "stg_comentario_social"]),
    (config.DB_DW, ["dim_tiempo", "dim_producto", "dim_cliente", "dim_fuente", "dim_sentimiento", "fact_opinion"]),
]

# Motivos de rechazo de la carga de hechos (sql/05_procedimientos_hechos.sql). Una fila puede tener varios.
_MOTIVOS_DW = ["PRODUCTO_INEXISTENTE", "CLIENTE_INEXISTENTE", "FECHA_FUERA_DE_DIM_TIEMPO", "CANAL_INEXISTENTE",
               "SENTIMIENTO_INEXISTENTE", "ID_DUPLICADO"]


@router.get("/resumen", response_model=List[ConteoTabla], summary="Registros por tabla (staging y analítica)")
def resumen():
    salida = []
    for base, tablas in _TABLAS:
        for tabla in tablas:
            n = numero(consultar(base, f"SELECT COUNT(*) AS n FROM {tabla}")[0]["n"]) or 0
            salida.append(ConteoTabla(base=base, tabla=tabla, registros=n))
    return salida


@router.get("/rechazos", response_model=List[FilaRechazo],
            summary="Registros rechazados por el ETL, por fuente y motivo (auditoría de stg_rechazo)")
def rechazos(ejecucion: Optional[str] = Query(
        None, pattern=r"^([0-9a-fA-F]{8}-([0-9a-fA-F]{4}-){3}[0-9a-fA-F]{12}|todas)$",
        description="GUID de la ejecución, 'todas', o vacío para la última")):
    if ejecucion == "todas":
        donde, params = "", []
    elif ejecucion:
        donde, params = "WHERE id_ejecucion = %s", [ejecucion]
    else:
        donde, params = "WHERE id_ejecucion = (SELECT id_ejecucion FROM stg_ejecucion ORDER BY inicio DESC LIMIT 1)", []
    # %% porque pymysql aplica formato con los parámetros: un % literal debe escribirse duplicado
    sumas = ", ".join(f"SUM(motivo LIKE '%%{m}%%') AS `{m}`" for m in _MOTIVOS_DW)
    filas = consultar(config.DB_STAGING, f"""
        SELECT fuente, COUNT(*) AS total, {sumas}
        FROM stg_rechazo {donde} GROUP BY fuente ORDER BY fuente""", params)
    salida = []
    for f in filas:
        if str(f["fuente"]).startswith("DW:"):
            # una opinión rechazada puede incumplir varias reglas: se informa cada regla con su conteo
            for m in _MOTIVOS_DW:
                n = numero(f[m]) or 0
                if n:
                    salida.append(FilaRechazo(archivo=f["fuente"], tipo_error=m, campo="-", registros=n))
        else:
            salida.append(FilaRechazo(archivo=f["fuente"], tipo_error="VALIDACION_FUENTE", campo="-",
                                      registros=numero(f["total"]) or 0))
    return salida
