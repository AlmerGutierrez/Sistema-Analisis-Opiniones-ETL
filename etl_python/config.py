"""Configuración y conexión a MySQL del ETL en Python (compatible con Python 3.9).

De dónde sale cada valor sensible (DB_HOST, DB_PORT, DB_USER, DB_PASSWORD, API_KEY), en este orden; gana el primero
que tenga un valor REAL (los valores de ejemplo como «tu_contraseña_de_mysql» se descartan):
  1. Variables de entorno
  2. api/.env
  3. user-secrets de .NET del proyecto  ~/.microsoft/usersecrets/opiniones-etl-worker/secrets.json
     (solo ese proyecto; antes se leía el secrets.json de CUALQUIER proyecto .NET y le ganaba al .env)
  4. Valores por defecto (127.0.0.1:3306, usuario root). La contraseña y la API_KEY no tienen valor por defecto.

Nombres de base: DB_STAGING_NAME, DB_FUENTE_WEB_NAME y DB_DW_NAME. DB_OLTP_NAME NO se usa aquí porque la API lo emplea
para otra base (opiniones_clientes) y compartir el nombre hacía que el ETL leyera las reseñas de la base equivocada.
"""
import json
import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, Optional, Tuple

import pymysql

ID_USER_SECRETS = "opiniones-etl-worker"
CLAVES_CONEXION = ("Staging", "FuenteWeb", "DataWarehouse")


class ErrorConfiguracion(RuntimeError):
    """Falta o es inválido algún dato de configuración. El mensaje nunca incluye secretos."""


def _es_valor_de_ejemplo(valor: Optional[str]) -> bool:
    v = (valor or "").strip().lower()
    return v == "" or v.startswith("tu_") or v.startswith("cambia") or "<" in v or v in ("password", "changeme")


def _leer_env(ruta: Path) -> Dict[str, str]:
    datos = {}  # type: Dict[str, str]
    if not ruta.is_file():
        return datos
    for linea in ruta.read_text(encoding="utf-8").splitlines():
        linea = linea.strip()
        if not linea or linea.startswith("#") or "=" not in linea:
            continue
        clave, valor = linea.split("=", 1)
        valor = valor.strip()
        if len(valor) >= 2 and valor[0] == valor[-1] and valor[0] in "\"'":
            valor = valor[1:-1]
        datos[clave.strip()] = valor
    return datos


def ruta_user_secrets() -> Path:
    appdata = os.environ.get("APPDATA")  # Windows
    base = Path(appdata) / "Microsoft" / "UserSecrets" if appdata else Path.home() / ".microsoft" / "usersecrets"
    return base / ID_USER_SECRETS / "secrets.json"


def _leer_user_secrets() -> Dict[str, str]:
    """host/port/user/password de las cadenas 'Server=..;Port=..;User Id=..;Password=..' y la ApiKey de los secretos."""
    ruta = ruta_user_secrets()
    if not ruta.is_file():
        return {}
    try:
        crudo = json.loads(ruta.read_text(encoding="utf-8"))
    except ValueError:
        return {}
    equivalencias = {"server": "host", "host": "host", "data source": "host", "port": "port",
                     "user id": "user", "uid": "user", "user": "user", "password": "password", "pwd": "password"}
    resultado = {}  # type: Dict[str, str]
    for clave in CLAVES_CONEXION:
        cadena = crudo.get("ConnectionStrings:" + clave) or (crudo.get("ConnectionStrings") or {}).get(clave)
        if not isinstance(cadena, str):
            continue
        for trozo in cadena.split(";"):
            if "=" not in trozo:
                continue
            k, v = trozo.split("=", 1)
            destino = equivalencias.get(k.strip().lower())
            if destino and v.strip() and destino not in resultado:
                resultado[destino] = v.strip()
    api_key = crudo.get("Fuentes:ApiComentarios:ApiKey")
    if isinstance(api_key, str) and api_key.strip():
        resultado["api_key"] = api_key.strip()
    return resultado


def _primero(*candidatos: Tuple[str, Optional[str]]) -> Tuple[Optional[str], Optional[str]]:
    for origen, valor in candidatos:
        if not _es_valor_de_ejemplo(valor):
            return valor, origen
    return None, None


@dataclass(frozen=True)
class ConfiguracionEtl:
    db_host: str
    db_port: int
    db_user: str
    db_password: str
    db_staging: str
    db_oltp: str          # base OLTP de las reseñas web (opiniones_fuente_web)
    db_dw: str
    api_base_url: str
    api_key: str
    ruta_clientes: Path
    ruta_productos: Path
    ruta_encuestas: Path
    origen_password: str = "desconocido"
    origen_api_key: str = "desconocido"
    max_paralelismo: int = 3
    tamano_lote: int = 500
    omitir_dw_si_hay_errores: bool = True   # si una fuente falla en la extracción, no se carga el DW
    api_reintentos: int = 3                 # reintentos ante errores transitorios de la API (5xx, 429, red)
    api_espera_seg: float = 1.0             # espera base; crece x2 en cada reintento
    api_timeout_seg: int = 30
    bases: Dict[str, str] = field(default_factory=dict)

    def __repr__(self) -> str:  # nunca imprime secretos
        return ("ConfiguracionEtl(host=%r, port=%r, user=%r, password=<oculta>, origen_password=%r, api_key=<oculta>)"
                % (self.db_host, self.db_port, self.db_user, self.origen_password))

    @classmethod
    def desde_entorno(cls, raiz: Path) -> "ConfiguracionEtl":
        env = _leer_env(raiz / "api" / ".env")
        secretos = _leer_user_secrets()

        def dato(nombre: str, clave_secreto: Optional[str], defecto: Optional[str]) -> Tuple[Optional[str], str]:
            valor, origen = _primero(("variable de entorno " + nombre, os.environ.get(nombre)),
                                     ("api/.env", env.get(nombre)),
                                     ("user-secrets", secretos.get(clave_secreto) if clave_secreto else None))
            return (valor, origen) if valor is not None else (defecto, "valor por defecto")

        def base(nombre: str, defecto: str) -> str:
            return os.environ.get(nombre) or env.get(nombre) or defecto

        host, _ = dato("DB_HOST", "host", "127.0.0.1")
        puerto, _ = dato("DB_PORT", "port", "3306")
        usuario, _ = dato("DB_USER", "user", "root")
        password, origen_pwd = dato("DB_PASSWORD", "password", None)
        api_key, origen_key = dato("API_KEY", "api_key", None)

        if password is None:
            raise ErrorConfiguracion(
                "No hay una contraseña de MySQL utilizable. Define DB_PASSWORD como variable de entorno, o ponla en "
                "api/.env sustituyendo el valor de ejemplo, o en los user-secrets (%s). Se buscó en ese orden."
                % ruta_user_secrets())

        staging = base("DB_STAGING_NAME", "opiniones_staging")
        web = base("DB_FUENTE_WEB_NAME", "opiniones_fuente_web")
        dw = base("DB_DW_NAME", "opiniones_dw")
        def entero(nombre: str, defecto: int) -> int:
            try:
                return int(os.environ.get(nombre) or env.get(nombre) or defecto)
            except ValueError:
                raise ErrorConfiguracion("%s debe ser un número entero" % nombre)

        def booleano(nombre: str, defecto: bool) -> bool:
            valor = (os.environ.get(nombre) or env.get(nombre) or "").strip().lower()
            return defecto if valor == "" else valor in ("1", "true", "si", "sí", "yes")

        return cls(
            db_host=host, db_port=int(puerto), db_user=usuario, db_password=password,
            db_staging=staging, db_oltp=web, db_dw=dw,
            api_base_url=(os.environ.get("API_BASE_URL") or env.get("API_BASE_URL") or "http://localhost:8000").rstrip("/"),
            api_key=api_key or "",
            ruta_clientes=raiz / "data" / "clients.csv",
            ruta_productos=raiz / "data" / "products.csv",
            ruta_encuestas=raiz / "data" / "surveys_part1.csv",
            origen_password=origen_pwd or "desconocido", origen_api_key=origen_key or "desconocido",
            max_paralelismo=max(1, entero("ETL_MAX_PARALELISMO", 3)),
            tamano_lote=max(1, entero("ETL_TAMANO_LOTE", 500)),
            omitir_dw_si_hay_errores=booleano("ETL_OMITIR_DW_SI_HAY_ERRORES", True),
            api_reintentos=max(0, entero("ETL_API_REINTENTOS", 3)),
            bases={"staging": staging, "fuente_web": web, "dw": dw},
        )


def conectar(cfg: ConfiguracionEtl, base_datos: str):
    """Conexión PyMySQL (utf8mb4, sin autocommit: el ETL controla el commit).
    `base_datos` puede ser el alias 'staging' | 'fuente_web' | 'dw' o el nombre real de la base."""
    nombre = cfg.bases.get(base_datos, base_datos)
    try:
        return pymysql.connect(host=cfg.db_host, port=cfg.db_port, user=cfg.db_user, password=cfg.db_password,
                               database=nombre, charset="utf8mb4", autocommit=False, connect_timeout=10)
    except pymysql.err.OperationalError as e:
        if e.args and e.args[0] == 1045:
            raise ErrorConfiguracion(
                "MySQL rechazó las credenciales de '%s'@'%s' (la contraseña se tomó de: %s). Comprueba que es la real, "
                "p. ej. con:  mysql -u %s -p" % (cfg.db_user, cfg.db_host, cfg.origen_password, cfg.db_user)) from e
        raise
