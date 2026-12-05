"""Pipeline con 'fakes': no necesita MySQL ni red."""
import contextlib
import io
import json
import urllib.error
from pathlib import Path

import pytest

from etl_python import main as main_mod
from etl_python import pipeline
from etl_python.config import ConfiguracionEtl, ErrorConfiguracion
from etl_python.pipeline import ResumenCarga, ResumenDw, ResumenFuente
from etl_python.validacion import ErrorFuente


def cfg_prueba(**cambios):
    datos = dict(db_host="h", db_port=3306, db_user="u", db_password="p", db_staging="s", db_oltp="o", db_dw="d",
                 api_base_url="http://api", api_key="k", ruta_clientes=Path("c"), ruta_productos=Path("p"),
                 ruta_encuestas=Path("e"), tamano_lote=2, api_reintentos=2, api_espera_seg=0.0)
    datos.update(cambios)
    return ConfiguracionEtl(**datos)


class CursorFalso:
    def __init__(self, conn):
        self.conn = conn

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def executemany(self, sql, filas):
        filas = list(filas)
        if self.conn.falla_insertando and "stg_rechazo" not in sql:
            raise RuntimeError("disco lleno")
        self.conn.lotes.append(("rechazo" if "stg_rechazo" in sql else "datos", len(filas)))


class ConexionFalsa:
    def __init__(self, falla_insertando=False):
        self.lotes, self.commits, self.rollbacks, self.cerrada = [], 0, 0, False
        self.falla_insertando = falla_insertando

    def cursor(self, *a):
        return CursorFalso(self)

    def commit(self):
        self.commits += 1

    def rollback(self):
        self.rollbacks += 1

    def close(self):
        self.cerrada = True


def validar_demo(fila):
    return (None, "negativo") if fila["x"] < 0 else ((fila["x"],), None)


def filas_demo(valores):
    return lambda: iter([(i + 1, {"x": v}) for i, v in enumerate(valores)])


def procesar(monkeypatch, conn, valores):
    monkeypatch.setattr(pipeline, "conectar", lambda cfg, base: conn)
    return pipeline._procesar_fuente(cfg_prueba(), "demo", filas_demo(valores), validar_demo,
                                     "INSERT INTO stg_demo VALUES (%s)", "id", "2025-01-01 00:00:00")


def test_inserta_por_lotes_y_cuenta_validas_y_rechazadas(monkeypatch):
    conn = ConexionFalsa()
    r = procesar(monkeypatch, conn, [1, 2, -1, 3, 4])
    assert (r.leidas, r.guardadas, r.rechazadas, r.fallo) == (5, 4, 1, False)
    assert [n for tipo, n in conn.lotes if tipo == "datos"] == [2, 2]
    assert [n for tipo, n in conn.lotes if tipo == "rechazo"] == [1]
    assert conn.commits == 1 and conn.rollbacks == 0 and conn.cerrada


def test_los_rechazos_se_escriben_por_lote_no_por_fila(monkeypatch):
    conn = ConexionFalsa()
    procesar(monkeypatch, conn, [-1, -1, -1, -1, -1])
    assert [n for tipo, n in conn.lotes if tipo == "rechazo"] == [2, 2, 1]


def test_fallo_de_una_fuente_hace_rollback_y_se_reporta_sin_lanzar(monkeypatch):
    conn = ConexionFalsa(falla_insertando=True)
    r = procesar(monkeypatch, conn, [1, 2, 3])
    assert r.fallo and "disco lleno" in r.error
    assert r.guardadas == 0                        # nada parcial
    assert conn.rollbacks == 1 and conn.commits == 0 and conn.cerrada


def test_error_al_leer_la_fuente_tambien_se_aisla(monkeypatch):
    conn = ConexionFalsa()
    monkeypatch.setattr(pipeline, "conectar", lambda cfg, base: conn)

    def rota():
        raise ErrorFuente("faltan columnas")
        yield   # pragma: no cover
    r = pipeline._procesar_fuente(cfg_prueba(), "csv", rota, validar_demo, "INSERT", "id", "t")
    assert r.fallo and "faltan columnas" in r.error and conn.rollbacks == 1


# ----------------------------------------------------------------------------- carga del DW por fases
def test_si_falla_una_dimension_los_hechos_no_se_cargan(monkeypatch):
    def dim(cfg, nombre, sp, args):
        return ResumenCarga(nombre, error="boom" if nombre == "dim_fuente" else None)
    llamado = []
    monkeypatch.setattr(pipeline, "_cargar_dimension", dim)
    monkeypatch.setattr(pipeline, "_cargar_hechos", lambda cfg, i: llamado.append(1) or ResumenCarga("fact_opinion"))
    r = pipeline.ejecutar_carga_dw(cfg_prueba(), "id")
    assert llamado == [] and r.fact is None and "dim_fuente" in r.omitida_por and r.hay_fallos


def test_si_todas_las_dimensiones_cargan_se_cargan_los_hechos(monkeypatch):
    monkeypatch.setattr(pipeline, "_cargar_dimension", lambda cfg, n, sp, a: ResumenCarga(n))
    monkeypatch.setattr(pipeline, "_cargar_hechos", lambda cfg, i: ResumenCarga("fact_opinion", insertadas=7))
    r = pipeline.ejecutar_carga_dw(cfg_prueba(), "id")
    assert len(r.dimensiones) == 5 and r.fact.insertadas == 7 and not r.hay_fallos


# ----------------------------------------------------------------------------- API: paginación y reintentos
def test_pagina_vacia_corta_aunque_la_api_diga_hay_mas(monkeypatch):
    paginas = [{"datos": [{"a": 1}, {"a": 2}], "hay_mas": True}, {"datos": [], "hay_mas": True}]
    monkeypatch.setattr(pipeline, "_leer_pagina_api", lambda cfg, p: paginas[p - 1])
    assert [n for n, _ in pipeline._filas_api(cfg_prueba())()] == [1, 2]


def test_respuesta_sin_campo_datos_es_error_de_fuente(monkeypatch):
    monkeypatch.setattr(pipeline, "_leer_pagina_api", lambda cfg, p: {"items": []})
    with pytest.raises(ErrorFuente):
        list(pipeline._filas_api(cfg_prueba())())


def test_tope_de_paginas_contra_paginacion_infinita(monkeypatch):
    monkeypatch.setattr(pipeline, "MAX_PAGINAS_API", 3)
    monkeypatch.setattr(pipeline, "_leer_pagina_api", lambda cfg, p: {"datos": [{"a": 1}], "hay_mas": True})
    with pytest.raises(ErrorFuente) as e:
        list(pipeline._filas_api(cfg_prueba())())
    assert "máximo" in str(e.value)


class RespuestaFalsa:
    def __init__(self, cuerpo):
        self._c = json.dumps(cuerpo).encode("utf-8")

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def read(self):
        return self._c


def http_error(codigo):
    return urllib.error.HTTPError("http://api", codigo, "x", None, io.BytesIO(b""))


def test_reintenta_errores_transitorios_y_termina_bien(monkeypatch):
    respuestas = [http_error(503), http_error(429), RespuestaFalsa({"datos": [], "hay_mas": False})]
    llamadas = []

    def abrir(req, timeout=0):
        llamadas.append(1)
        r = respuestas[len(llamadas) - 1]
        if isinstance(r, Exception):
            raise r
        return r
    monkeypatch.setattr(pipeline.urllib.request, "urlopen", abrir)
    monkeypatch.setattr(pipeline.time, "sleep", lambda s: None)
    assert pipeline._leer_pagina_api(cfg_prueba(), 1) == {"datos": [], "hay_mas": False}
    assert len(llamadas) == 3


def test_401_no_se_reintenta(monkeypatch):
    llamadas = []

    def abrir(req, timeout=0):
        llamadas.append(1)
        raise http_error(401)
    monkeypatch.setattr(pipeline.urllib.request, "urlopen", abrir)
    monkeypatch.setattr(pipeline.time, "sleep", lambda s: None)
    with pytest.raises(ErrorFuente) as e:
        pipeline._leer_pagina_api(cfg_prueba(), 1)
    assert "API_KEY" in str(e.value) and len(llamadas) == 1


def test_agota_reintentos_y_falla(monkeypatch):
    llamadas = []

    def abrir(req, timeout=0):
        llamadas.append(1)
        raise urllib.error.URLError("sin red")
    monkeypatch.setattr(pipeline.urllib.request, "urlopen", abrir)
    monkeypatch.setattr(pipeline.time, "sleep", lambda s: None)
    with pytest.raises(ErrorFuente):
        pipeline._leer_pagina_api(cfg_prueba(), 1)
    assert len(llamadas) == 3          # 1 intento + 2 reintentos


# ----------------------------------------------------------------------------- main: códigos de salida
@pytest.fixture
def escenario(monkeypatch):
    estado = {"obtenido": True, "fuentes": [ResumenFuente("f")], "dw": ResumenDw(fact=ResumenCarga("fact_opinion")),
              "cargas": 0, "finales": []}

    @contextlib.contextmanager
    def bloqueo(cfg):
        yield estado["obtenido"]

    def carga(cfg, idej):
        estado["cargas"] += 1
        return estado["dw"]
    monkeypatch.setattr(main_mod.ConfiguracionEtl, "desde_entorno", classmethod(lambda cls, raiz: cfg_prueba()))
    monkeypatch.setattr(main_mod, "bloqueo_instancia", bloqueo)
    monkeypatch.setattr(main_mod, "preparar_staging", lambda cfg, i: None)
    monkeypatch.setattr(main_mod, "ejecutar_extraccion", lambda cfg, i: estado["fuentes"])
    monkeypatch.setattr(main_mod, "ejecutar_carga_dw", carga)
    monkeypatch.setattr(main_mod, "finalizar_staging", lambda cfg, i, e: estado["finales"].append(e))
    return estado


def test_exito_devuelve_0(escenario):
    assert main_mod.main() == 0 and escenario["finales"] == ["COMPLETADA"]


def test_configuracion_invalida_devuelve_1(monkeypatch):
    def mal(cls, raiz):
        raise ErrorConfiguracion("sin contraseña")
    monkeypatch.setattr(main_mod.ConfiguracionEtl, "desde_entorno", classmethod(mal))
    assert main_mod.main() == 1


def test_otra_instancia_devuelve_3_y_no_hace_nada(escenario):
    escenario["obtenido"] = False
    assert main_mod.main() == 3 and escenario["cargas"] == 0 and escenario["finales"] == []


def test_fuente_fallida_omite_el_dw_y_devuelve_2(escenario):
    escenario["fuentes"] = [ResumenFuente("ok"), ResumenFuente("api", error="caída")]
    assert main_mod.main() == 2 and escenario["cargas"] == 0 and escenario["finales"] == ["FALLIDA"]


def test_fallo_del_dw_devuelve_2(escenario):
    escenario["dw"] = ResumenDw(fact=ResumenCarga("fact_opinion", error="x"))
    assert main_mod.main() == 2 and escenario["finales"] == ["FALLIDA"]


def test_error_inesperado_devuelve_1_y_marca_fallida(escenario, monkeypatch):
    def revienta(cfg, i):
        raise RuntimeError("inesperado")
    monkeypatch.setattr(main_mod, "ejecutar_extraccion", revienta)
    assert main_mod.main() == 1 and escenario["finales"] == ["FALLIDA"]
