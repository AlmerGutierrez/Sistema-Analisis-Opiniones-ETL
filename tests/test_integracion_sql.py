"""Prueba de integración contra MySQL REAL de los procedimientos de hechos (reglas de huérfanos, idempotencia).

⚠ DESTRUCTIVA: vacía las tablas de staging y fact_opinion de las bases configuradas. Solo corre si se pide explícitamente:
    ETL_TEST_INTEGRACION=1 api/.venv/bin/python -m pytest tests/test_integracion_sql.py
Úsala con bases de DESARROLLO, nunca con datos que quieras conservar.
"""
import os
import uuid
from pathlib import Path

import pytest

from etl_python.config import ConfiguracionEtl, conectar
from etl_python.pipeline import ejecutar_carga_dw

pytestmark = [pytest.mark.integracion,
              pytest.mark.skipif(os.environ.get("ETL_TEST_INTEGRACION") != "1",
                                 reason="prueba destructiva: activar con ETL_TEST_INTEGRACION=1")]

RAIZ = Path(__file__).resolve().parent.parent
AHORA = "2025-02-01 00:00:00"


@pytest.fixture(scope="module")
def cfg():
    return ConfiguracionEtl.desde_entorno(RAIZ)


@pytest.fixture
def staging(cfg):
    """Deja en staging un conjunto pequeño y conocido con todos los casos de huérfanos y duplicados."""
    eid = str(uuid.uuid4())
    conn = conectar(cfg, cfg.db_staging)
    with conn.cursor() as cur:
        for t in ("stg_cliente", "stg_producto", "stg_encuesta", "stg_resena", "stg_comentario_social"):
            cur.execute("TRUNCATE TABLE " + t)
        cur.executemany("INSERT INTO stg_cliente (id_cliente, nombre, email, id_ejecucion, fecha_extraccion) "
                        "VALUES (%s,%s,%s,%s,%s)", [("1", "Ana", "a@x.co", eid, AHORA), ("2", "Luis", "l@x.co", eid, AHORA)])
        cur.executemany("INSERT INTO stg_producto (id_producto, nombre, categoria, id_ejecucion, fecha_extraccion) "
                        "VALUES (%s,%s,%s,%s,%s)", [("1", "P1", "Cat", eid, AHORA), ("2", "P2", "Cat", eid, AHORA)])
        sql_e = ("INSERT INTO stg_encuesta (id_opinion, id_cliente, id_producto, fecha, comentario, clasificacion, puntaje, "
                 "fuente, id_ejecucion, fecha_extraccion) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)")
        cur.executemany(sql_e, [
            ("E1", "1", "1", "2025-01-10", "ok", "Positiva", 5, "EncuestaInterna", eid, AHORA),       # válida
            ("E2", "C002", "P002", "2025-01-11", "ok", "Negativa", 1, "EncuestaInterna", eid, AHORA),  # válida (ids con prefijo)
            ("E3", "999", "1", "2025-01-12", "x", "Neutra", 3, "EncuestaInterna", eid, AHORA),         # CLIENTE_INEXISTENTE
            ("E4", "1", "888", "2025-01-13", "x", "Neutra", 3, "EncuestaInterna", eid, AHORA),         # PRODUCTO_INEXISTENTE
            ("E5", "777", "666", "2025-01-14", "x", "Neutra", 3, "EncuestaInterna", eid, AHORA),       # ambos
            ("E1", "2", "2", "2025-01-15", "dup", "Neutra", 3, "EncuestaInterna", eid, AHORA),         # ID_DUPLICADO
        ])
        cur.executemany("INSERT INTO stg_resena (id_resena, id_cliente, id_producto, fecha, comentario, rating, id_ejecucion, "
                        "fecha_extraccion) VALUES (%s,%s,%s,%s,%s,%s,%s,%s)",
                        [("W1", "C001", "P001", "2025-01-20", "bien", 4, eid, AHORA),
                         ("W2", "C002", "P002", "2025-01-21", "mal", 2, eid, AHORA)])
        cur.executemany("INSERT INTO stg_comentario_social (id_comentario, id_cliente, id_producto, canal, fecha, comentario, "
                        "id_ejecucion, fecha_extraccion) VALUES (%s,%s,%s,%s,%s,%s,%s,%s)",
                        [("S1", None, "P001", "Twitter", "2025-01-25", "hola", eid, AHORA),       # anónimo legítimo -> sk 0
                         ("S2", "C999", "P001", "Twitter", "2025-01-26", "hola", eid, AHORA)])    # cliente roto -> rechazo
        cur.execute("DELETE FROM stg_rechazo WHERE id_ejecucion = %s", (eid,))
    conn.commit()
    conn.close()
    return eid


def hechos(cfg):
    conn = conectar(cfg, cfg.db_dw)
    with conn.cursor() as cur:
        cur.execute("SELECT id_origen, sk_cliente, sk_producto, sk_sentimiento, puntaje FROM fact_opinion ORDER BY id_opinion")
        filas = cur.fetchall()
    conn.close()
    return filas


def motivos(cfg, eid):
    conn = conectar(cfg, cfg.db_staging)
    with conn.cursor() as cur:
        cur.execute("SELECT motivo FROM stg_rechazo WHERE id_ejecucion = %s AND fuente LIKE 'DW: fact_opinion%%'", (eid,))
        filas = [r[0] for r in cur.fetchall()]
    conn.close()
    return filas


def test_solo_entra_lo_valido_y_los_huerfanos_se_auditan(cfg, staging):
    r = ejecutar_carga_dw(cfg, staging)
    assert not r.hay_fallos
    assert (r.fact.leidas, r.fact.insertadas, r.fact.rechazadas) == (10, 5, 5)

    por_id = {f[0]: f for f in hechos(cfg)}
    assert set(por_id) == {"E1", "E2", "W1", "W2", "S1"}
    assert por_id["E2"][1:3] == (2, 2)                       # C002/P002 -> 2/2 (normalización)
    assert por_id["S1"][1] == 0                              # id_cliente NULL -> «Anónimo» legítimo
    assert por_id["E1"][4] == 5 and por_id["W2"][4] == 2     # puntajes

    texto = " || ".join(motivos(cfg, staging))
    assert texto.count("CLIENTE_INEXISTENTE") == 3           # E3, E5 y S2
    assert texto.count("PRODUCTO_INEXISTENTE") == 2          # E4 y E5
    assert texto.count("ID_DUPLICADO") == 1
    assert len(motivos(cfg, staging)) == 5                   # una fila de auditoría por opinión rechazada


def test_es_idempotente_y_limpia_antes_de_cargar(cfg, staging):
    ejecutar_carga_dw(cfg, staging)
    primera = hechos(cfg)
    r2 = ejecutar_carga_dw(cfg, staging)
    assert r2.fact.eliminadas == 5                           # sp_limpiar_facts borró lo de la corrida anterior
    assert (r2.fact.insertadas, r2.fact.rechazadas) == (5, 5)
    assert hechos(cfg) == primera                            # mismos datos y mismos id_opinion
