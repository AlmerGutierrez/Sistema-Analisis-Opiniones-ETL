# Proyecto ETL de Opiniones de Clientes

ETL 100 % Python que integra opiniones de clientes de cinco fuentes en un Data Warehouse en estrella (MySQL 8).
Sustituye a la solución anterior en C#/.NET (ADO.NET, `MySqlConnector`), que sigue disponible en el historial de Git.

```
 CSV: clientes, productos, encuestas ─┐
 BD relacional: reseñas web ──────────┼─► etl_python (PyMySQL, ThreadPoolExecutor)
 API REST (FastAPI): redes sociales ──┘        │ valida · rechaza por lote · atómico por fuente
                                               ▼
                                     opiniones_staging  (stg_*, stg_ejecucion, stg_rechazo)
                                               │ cursor.callproc(): 5 dimensiones en paralelo
                                               │ y, solo si TODAS cargan bien: sp_limpiar_facts + sp_cargar_fact_opinion
                                               ▼
                                     opiniones_dw  (dim_cliente, dim_producto, dim_tiempo, dim_fuente,
                                               │    dim_sentimiento, fact_opinion)
                                               ▼
                              API FastAPI  /api/v1/analitica/*  y  /api/v1/etl/*
```

## Estructura

| Carpeta | Contenido |
|---|---|
| `etl_python/` | `config.py` (credenciales), `validacion.py`, `pipeline.py`, `main.py`, `verificar_conexion.py` |
| `api/` | API FastAPI (fuente de comentarios sociales + consultas analíticas) y `pruebas/verificar_api.py` |
| `sql/` | Scripts en orden: `01b` y `02b` (fuente web de ejemplo), `03_staging`, `04_procedimientos_dimensiones`, `04b_tabla_fact_opinion`, `05_procedimientos_hechos`. (`01`/`02` son del esquema anterior y el ETL ya no los usa) |
| `data/` | CSV de ejemplo |
| `tests/` | Pruebas `pytest` |
| `docs/` | Informe técnico (PDF) |

## Instalación

```bash
python3 -m venv api/.venv && source api/.venv/bin/activate        # Python 3.9 o superior
pip install -r requirements-dev.txt                                # runtime + pytest (versiones fijadas)
cp api/.env.example api/.env                                       # y edita: API_KEY y DB_PASSWORD reales
```

Crea las bases y los objetos (en este orden; las bases `opiniones_staging` y `opiniones_dw` las crean los scripts 03 y 04):

```bash
for f in sql/01b_fuente_web_reviews.sql sql/02b_datos_web_reviews.sql sql/03_staging.sql \
         sql/04_procedimientos_dimensiones.sql sql/04b_tabla_fact_opinion.sql sql/05_procedimientos_hechos.sql; do
  mysql -u root -p < $f
done
```

`01b`/`02b` crean y cargan la fuente OLTP de reseñas (`opiniones_fuente_web.web_reviews`, columnas `IdReview, IdCliente, IdProducto, Fecha, Comentario, Rating`);
si ya tienes esa base con tus datos, omítelos.

### Credenciales (de dónde las lee el ETL)

Para `DB_HOST/PORT/USER/PASSWORD` y `API_KEY`, gana el primero con un valor **real** (los valores de ejemplo se ignoran):
1. variable de entorno; 2. `api/.env`; 3. user-secrets de `opiniones-etl-worker`
(`~/.microsoft/usersecrets/opiniones-etl-worker/secrets.json`); 4. valores por defecto (la contraseña no tiene). Comprueba con:

```bash
api/.venv/bin/python -m etl_python.verificar_conexion
```

## Ejecución

```bash
cd api && ../api/.venv/bin/python -m uvicorn app.main:app --port 8000 &     # la API debe estar activa (fuente de redes sociales)
cd .. && api/.venv/bin/python -m etl_python.main                            # el ETL
api/.venv/bin/python -m pytest                                              # pruebas (sin tocar tus bases)
API_KEY=tu_clave api/.venv/bin/python api/pruebas/verificar_api.py          # verificación de la API (33 comprobaciones)
```

Códigos de salida del ETL: `0` correcto · `1` error (configuración, base de datos, inesperado) · `2` alguna fuente o carga falló · `3` ya hay otra instancia ejecutándose.

## Garantía «solo se carga lo necesario» (tabla de hechos)

1. **Limpieza previa**: `sp_limpiar_facts` vacía `fact_opinion` antes de cada carga. Usa `DELETE` (transaccional) y se ejecuta en la **misma
   transacción** que `sp_cargar_fact_opinion`: si la carga falla, el *rollback* restaura los hechos anteriores.
2. **Solo la ejecución actual**: los procedimientos filtran el staging por `id_ejecucion`.
3. **Integridad referencial estricta (Opción A)**: una opinión solo entra si su producto, su cliente, su fecha, su canal y su sentimiento existen en las dimensiones.
   Se rechazan y quedan **auditadas en `stg_rechazo`** (con el id de ejecución y el motivo):
   `PRODUCTO_INEXISTENTE`, `CLIENTE_INEXISTENTE`, `FECHA_FUERA_DE_DIM_TIEMPO`, `CANAL_INEXISTENTE`, `SENTIMIENTO_INEXISTENTE`, `ID_DUPLICADO`.
4. **«Anónimo» (`sk_cliente = 0`) solo para un `id_cliente` NULL/vacío legítimo** (comentarios de redes sociales). Un cliente informado que no existe
   en el maestro **no** es anónimo: se rechaza (`CLIENTE_INEXISTENTE`).
5. **Normalización única de ids** (`fn_normalizar_id`): `C007 → 7`, `P016 → 16`, `007 → 7`. Un producto no puede llamarse `C007`.

Sentimiento: encuesta = su clasificación; reseña web = según rating (≥4 Positiva, 3 Neutra, ≤2 Negativa); redes sociales = «Sin clasificar».

## Robustez

Bloqueo de instancia única (`GET_LOCK`) · validación de longitudes y formatos antes de staging (un valor largo es un rechazo de fila, no un fallo del lote) ·
rechazos y datos en lote (`executemany`) y atómicos por fuente · reintentos con espera exponencial ante errores transitorios de la API (sin reintentar 401/403) ·
tope de páginas y corte con página vacía · si falla una fuente, no se carga el DW (`ETL_OMITIR_DW_SI_HAY_ERRORES`) · si falla una dimensión, no se cargan los hechos.

## Pruebas

`pytest` ejecuta pruebas unitarias sin base de datos (credenciales, validación, pipeline con *fakes*, códigos de salida). Las pruebas de integración SQL
(`tests/test_integracion_sql.py`: huérfanos, idempotencia) son **destructivas** (vacían staging y `fact_opinion`) y solo corren con
`ETL_TEST_INTEGRACION=1`; úsalas con bases de desarrollo.

## Problemas frecuentes

- `Access denied (1045)`: la contraseña de `api/.env` es el valor de ejemplo o no es la real. Ejecuta `verificar_conexion` para ver de dónde la tomó.
- `Unknown database`/tabla: faltan los scripts de `sql/` o la base `opiniones_fuente_web`.
- `La API rechazó la API_KEY (401)`: la `API_KEY` del ETL y la de la API deben coincidir (ambos leen `api/.env`).
