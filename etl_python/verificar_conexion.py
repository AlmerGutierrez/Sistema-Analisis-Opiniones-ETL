"""Comprueba credenciales y las tres bases:  api/.venv/bin/python -m etl_python.verificar_conexion"""
import sys
from pathlib import Path

from .config import ConfiguracionEtl, ErrorConfiguracion, conectar


def main() -> int:
    raiz = Path(__file__).resolve().parent.parent
    try:
        cfg = ConfiguracionEtl.desde_entorno(raiz)
    except ErrorConfiguracion as e:
        print("CONFIGURACIÓN: " + str(e))
        return 2
    print("Usando %s" % cfg)
    print("  API_KEY tomada de: %s" % cfg.origen_api_key)
    fallos = 0
    for alias, nombre in cfg.bases.items():
        try:
            con = conectar(cfg, alias)
            with con.cursor() as cur:
                cur.execute("SELECT COUNT(*) FROM information_schema.tables WHERE table_schema = %s", (nombre,))
                tablas = cur.fetchone()[0]
            con.close()
            print("  OK    %-11s %-22s %s tablas" % (alias, nombre, tablas))
        except Exception as e:  # noqa: BLE001 - se informa y se sigue con la siguiente base
            fallos += 1
            print("  FALLO %-11s %-22s %s" % (alias, nombre, e))
    return 1 if fallos else 0


if __name__ == "__main__":
    sys.exit(main())
