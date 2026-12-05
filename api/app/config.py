"""Configuración centralizada. Los secretos se leen de variables de entorno o del archivo .env (fuera de Git)."""
import os
from pathlib import Path

RAIZ_API = Path(__file__).resolve().parent.parent


def _es_valor_de_ejemplo(valor):
    v = valor.strip().lower()
    return v == "" or v.startswith("tu_") or v.startswith("cambia") or "<" in v


def _cargar_env():
    ruta = RAIZ_API / ".env"
    if not ruta.exists():
        return
    for linea in ruta.read_text(encoding="utf-8").splitlines():
        linea = linea.strip()
        if not linea or linea.startswith("#") or "=" not in linea:
            continue
        clave, valor = linea.split("=", 1)
        valor = valor.strip().strip('"').strip("'")
        if _es_valor_de_ejemplo(valor):
            continue        # un valor de ejemplo (p. ej. «tu_contraseña_de_mysql») no es una configuración real
        os.environ.setdefault(clave.strip(), valor)


_cargar_env()


class Config:
    API_KEY = os.getenv("API_KEY", "")
    DB_HOST = os.getenv("DB_HOST", "127.0.0.1")
    DB_PORT = int(os.getenv("DB_PORT", "3306"))
    DB_USER = os.getenv("DB_USER", "root")
    DB_PASSWORD = os.getenv("DB_PASSWORD", "")
    DB_DW = os.getenv("DB_DW_NAME", "opiniones_dw")
    DB_STAGING = os.getenv("DB_STAGING_NAME", "opiniones_staging")
    RUTA_CSV_SOCIAL = Path(os.getenv("RUTA_CSV_SOCIAL", str(RAIZ_API.parent / "data" / "social_comments.csv")))


config = Config()
