"""Resolución de credenciales: variable de entorno > api/.env > user-secrets del proyecto > por defecto."""
import json
from pathlib import Path

import pytest

from etl_python.config import ConfiguracionEtl, ErrorConfiguracion

SECRETS = "ConnectionStrings:DataWarehouse"


@pytest.fixture
def entorno(tmp_path, monkeypatch):
    """Raíz de proyecto y HOME aislados; sin variables DB_* heredadas."""
    raiz = tmp_path / "proyecto"
    (raiz / "api").mkdir(parents=True)
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.delenv("APPDATA", raising=False)
    for nombre in ("DB_HOST", "DB_PORT", "DB_USER", "DB_PASSWORD", "API_KEY", "DB_STAGING_NAME", "DB_FUENTE_WEB_NAME",
                   "DB_DW_NAME", "DB_OLTP_NAME", "ETL_TAMANO_LOTE", "ETL_MAX_PARALELISMO", "ETL_OMITIR_DW_SI_HAY_ERRORES"):
        monkeypatch.delenv(nombre, raising=False)

    class E:
        pass
    e = E()
    e.raiz, e.home = raiz, home
    e.env = lambda texto: (raiz / "api" / ".env").write_text(texto, encoding="utf-8")

    def secretos(proyecto, contenido):
        carpeta = home / ".microsoft" / "usersecrets" / proyecto
        carpeta.mkdir(parents=True, exist_ok=True)
        (carpeta / "secrets.json").write_text(json.dumps(contenido), encoding="utf-8")
    e.secretos = secretos
    return e


def cargar(e):
    return ConfiguracionEtl.desde_entorno(e.raiz)


def test_valor_de_ejemplo_en_env_se_descarta_y_se_usa_user_secrets(entorno):
    entorno.env("DB_USER=etl\nDB_PASSWORD=tu_contraseña_de_mysql\n")
    entorno.secretos("opiniones-etl-worker", {SECRETS: "Server=h;Port=3307;User Id=u;Password=real-secreta"})
    cfg = cargar(entorno)
    assert cfg.db_password == "real-secreta"
    assert cfg.origen_password == "user-secrets"
    assert cfg.db_user == "etl"                # el usuario sí viene del .env
    assert cfg.db_host == "h" and cfg.db_port == 3307


def test_variable_de_entorno_gana_a_todo(entorno, monkeypatch):
    entorno.env("DB_PASSWORD=del-env\n")
    entorno.secretos("opiniones-etl-worker", {SECRETS: "Server=h;Password=de-secretos"})
    monkeypatch.setenv("DB_PASSWORD", "de-variable")
    cfg = cargar(entorno)
    assert cfg.db_password == "de-variable"
    assert "variable de entorno" in cfg.origen_password


def test_env_real_gana_a_user_secrets(entorno):
    entorno.env("DB_PASSWORD=del-env\n")
    entorno.secretos("opiniones-etl-worker", {SECRETS: "Server=h;Password=de-secretos"})
    assert cargar(entorno).db_password == "del-env"


def test_ignora_los_secretos_de_otros_proyectos_net(entorno):
    entorno.env("DB_PASSWORD=tu_contraseña_de_mysql\n")
    entorno.secretos("otro-proyecto-ajeno", {SECRETS: "Server=x;User Id=root;Password=de-otro-proyecto"})
    with pytest.raises(ErrorConfiguracion):
        cargar(entorno)


def test_sin_contraseña_en_ninguna_fuente_da_error_claro(entorno):
    with pytest.raises(ErrorConfiguracion) as e:
        cargar(entorno)
    assert "contraseña" in str(e.value)


def test_api_key_tambien_se_toma_de_user_secrets(entorno):
    entorno.env("DB_PASSWORD=x1\nAPI_KEY=cambia-esta-clave\n")
    entorno.secretos("opiniones-etl-worker", {"Fuentes:ApiComentarios:ApiKey": "clave-real"})
    assert cargar(entorno).api_key == "clave-real"


def test_db_oltp_name_de_la_api_no_afecta_a_la_base_de_resenas(entorno):
    entorno.env("DB_PASSWORD=x1\nDB_OLTP_NAME=opiniones_clientes\n")
    assert cargar(entorno).db_oltp == "opiniones_fuente_web"


def test_repr_no_muestra_secretos(entorno):
    entorno.env("DB_PASSWORD=super-secreta\nAPI_KEY=clave-muy-secreta\n")
    texto = repr(cargar(entorno))
    assert "super-secreta" not in texto and "clave-muy-secreta" not in texto


def test_opciones_numericas_y_booleanas_desde_entorno(entorno, monkeypatch):
    entorno.env("DB_PASSWORD=x1\n")
    monkeypatch.setenv("ETL_TAMANO_LOTE", "50")
    monkeypatch.setenv("ETL_OMITIR_DW_SI_HAY_ERRORES", "false")
    cfg = cargar(entorno)
    assert cfg.tamano_lote == 50 and cfg.omitir_dw_si_hay_errores is False
