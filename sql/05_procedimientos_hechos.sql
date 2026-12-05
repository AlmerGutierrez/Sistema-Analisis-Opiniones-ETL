SET NAMES utf8mb4;
USE opiniones_dw;

-- =====================================================================================================================
-- CARGA DE LA TABLA DE HECHOS fact_opinion
--
-- Regla de la asignación: «Antes de cargar los fact tables deben garantizar que solo se cargue lo necesario».
-- Se garantiza así:
--   1. sp_limpiar_facts vacía fact_opinion antes de cada carga (la tabla de hechos es una foto exacta de la ejecución, sin
--      restos de corridas anteriores). Usa DELETE (transaccional), no TRUNCATE: así limpieza + carga forman UNA transacción
--      y, si la carga falla, se restaura lo que había (el ETL hace commit solo si ambas terminan bien).
--   2. sp_cargar_fact_opinion solo toma el staging de LA EJECUCIÓN (id_ejecucion) y solo deja pasar opiniones válidas:
--        - PRODUCTO_INEXISTENTE : el id_producto no existe en dim_producto.
--        - CLIENTE_INEXISTENTE  : el id_cliente viene informado pero no existe en dim_cliente. «Anónimo» (sk 0) se reserva
--                                 para los comentarios cuyo id_cliente es NULL/vacío por diseño del canal (redes sociales);
--                                 una encuesta o reseña SIEMPRE debe traer cliente.
--        - FECHA_FUERA_DE_DIM_TIEMPO, CANAL_INEXISTENTE, SENTIMIENTO_INEXISTENTE, ID_DUPLICADO.
--      Cada fila descartada se audita en opiniones_staging.stg_rechazo (id_ejecucion, fuente, fila de staging y motivo);
--      una fila con varios problemas se registra una sola vez con todos los motivos.
--   3. Los ids se normalizan con fn_normalizar_id (C007 -> 7, P016 -> 16, 007 -> 7).
-- Reglas de negocio del sentimiento: encuesta = su clasificación; reseña web = según rating (>=4 Positiva, 3 Neutra,
-- <=2 Negativa); redes sociales = «Sin clasificar». El puntaje es el de la encuesta o el rating de la reseña (1..5).
-- =====================================================================================================================

-- ---------------------------------------------------------------------
-- 1. Limpieza previa obligatoria (transaccional: el commit lo hace quien llama, tras la carga)
-- ---------------------------------------------------------------------
DROP PROCEDURE IF EXISTS sp_limpiar_facts;
DELIMITER $$
CREATE PROCEDURE sp_limpiar_facts(
    IN  p_id_ejecucion CHAR(36),
    OUT p_eliminadas   INT
)
BEGIN
    DECLARE v_antes INT DEFAULT 0;

    DECLARE EXIT HANDLER FOR SQLEXCEPTION
    BEGIN
        ROLLBACK;
        RESIGNAL;
    END;

    SET p_eliminadas = 0;
    SELECT COUNT(*) INTO v_antes FROM fact_opinion;
    DELETE FROM fact_opinion;
    SET p_eliminadas = v_antes;
END$$
DELIMITER ;

-- ---------------------------------------------------------------------
-- 2. Carga de fact_opinion desde staging (solo lo válido de la ejecución)
-- ---------------------------------------------------------------------
DROP PROCEDURE IF EXISTS sp_cargar_fact_opinion;
DELIMITER $$
CREATE PROCEDURE sp_cargar_fact_opinion(
    IN  p_id_ejecucion CHAR(36),
    OUT p_leidas       INT,
    OUT p_insertadas   INT,
    OUT p_actualizadas INT,
    OUT p_rechazadas   INT
)
BEGIN
    DECLARE v_ins INT DEFAULT 0;
    DECLARE v_rec INT DEFAULT 0;

    DECLARE EXIT HANDLER FOR SQLEXCEPTION
    BEGIN
        ROLLBACK;
        RESIGNAL;
    END;

    SET p_leidas = 0;
    SET p_insertadas = 0;
    SET p_actualizadas = 0;
    SET p_rechazadas = 0;

    -- Miembro «Anónimo» (sk 0): lo normal es que ya exista (lo crea sp_cargar_dim_cliente); se asegura sin ocultar errores.
    INSERT INTO dim_cliente (sk_cliente, nombre)
    SELECT 0, 'Anónimo' FROM DUAL WHERE NOT EXISTS (SELECT 1 FROM dim_cliente WHERE sk_cliente = 0);

    -- 1) Unión de las tres fuentes de la ejecución, con los ids ya normalizados. id_opinion queda determinista
    --    (orden por origen y por llegada), de modo que dos corridas con los mismos datos producen los mismos ids.
    DROP TEMPORARY TABLE IF EXISTS tmp_stg_hechos;
    CREATE TEMPORARY TABLE tmp_stg_hechos (
        id_opinion    INT AUTO_INCREMENT PRIMARY KEY,
        fila_staging  INT          NOT NULL,
        origen_tabla  VARCHAR(30)  CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci NOT NULL,
        id_origen     VARCHAR(20)  CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci NOT NULL,
        raw_cliente   VARCHAR(20)  CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci NULL,
        raw_producto  VARCHAR(20)  CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci NOT NULL,
        canal         VARCHAR(20)  CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci NOT NULL,
        fecha         DATE         NOT NULL,
        puntaje       TINYINT      NULL,
        clasificacion VARCHAR(20)  CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci NOT NULL,
        sk_cliente    INT          NULL,
        sk_producto   INT          NULL
    ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

    INSERT INTO tmp_stg_hechos (fila_staging, origen_tabla, id_origen, raw_cliente, raw_producto, canal, fecha, puntaje,
                                clasificacion, sk_cliente, sk_producto)
    SELECT u.fila_staging, u.origen_tabla, u.id_origen, u.raw_cliente, u.raw_producto, u.canal, u.fecha, u.puntaje,
           u.clasificacion,
           CASE
               WHEN u.es_social = 1 AND (u.raw_cliente IS NULL OR u.raw_cliente = '') THEN 0   -- anónimo legítimo
               ELSE fn_normalizar_id(u.raw_cliente, 'C')                                       -- NULL si no es un id válido
           END,
           fn_normalizar_id(u.raw_producto, 'P')
    FROM (
        SELECT 1 AS orden, 0 AS es_social, id_fila AS fila_staging, 'stg_encuesta' AS origen_tabla,
               TRIM(id_opinion) AS id_origen, TRIM(id_cliente) AS raw_cliente, TRIM(id_producto) AS raw_producto,
               'EncuestaInterna' AS canal, fecha,
               IF(puntaje BETWEEN 1 AND 5, puntaje, NULL) AS puntaje,
               CASE
                   WHEN LOWER(TRIM(clasificacion)) LIKE 'positiv%' THEN 'Positiva'
                   WHEN LOWER(TRIM(clasificacion)) LIKE 'neutr%'   THEN 'Neutra'
                   WHEN LOWER(TRIM(clasificacion)) LIKE 'negativ%' THEN 'Negativa'
                   ELSE 'Sin clasificar'
               END AS clasificacion
        FROM opiniones_staging.stg_encuesta
        WHERE id_ejecucion = p_id_ejecucion
        UNION ALL
        SELECT 2, 0, id_fila, 'stg_resena', TRIM(id_resena), TRIM(id_cliente), TRIM(id_producto), 'SitioWeb', fecha,
               IF(rating BETWEEN 1 AND 5, rating, NULL),
               CASE
                   WHEN rating >= 4 THEN 'Positiva'
                   WHEN rating = 3  THEN 'Neutra'
                   WHEN rating IN (1, 2) THEN 'Negativa'
                   ELSE 'Sin clasificar'
               END
        FROM opiniones_staging.stg_resena
        WHERE id_ejecucion = p_id_ejecucion
        UNION ALL
        SELECT 3, 1, id_fila, 'stg_comentario_social', TRIM(id_comentario), TRIM(id_cliente), TRIM(id_producto),
               CASE
                   WHEN LOWER(TRIM(canal)) = 'facebook'  THEN 'Facebook'
                   WHEN LOWER(TRIM(canal)) = 'instagram' THEN 'Instagram'
                   WHEN LOWER(TRIM(canal)) = 'twitter'   THEN 'Twitter'
                   ELSE TRIM(canal)
               END,
               fecha, NULL, 'Sin clasificar'
        FROM opiniones_staging.stg_comentario_social
        WHERE id_ejecucion = p_id_ejecucion
    ) u
    ORDER BY u.orden, u.fila_staging;

    SELECT COUNT(*) INTO p_leidas FROM tmp_stg_hechos;

    -- 2) Validación de integridad referencial: se calcula UNA vez el motivo de rechazo de cada fila (NULL = válida)
    DROP TEMPORARY TABLE IF EXISTS tmp_hechos_val;
    CREATE TEMPORARY TABLE tmp_hechos_val AS
    SELECT h.id_opinion, h.fila_staging, h.origen_tabla, h.id_origen, h.puntaje, h.clasificacion,
           dt.sk_tiempo, dp.sk_producto, dc.sk_cliente, df.sk_fuente, ds.sk_sentimiento,
           NULLIF(CONCAT_WS(' | ',
               IF(dp.sk_producto IS NULL,  CONCAT('PRODUCTO_INEXISTENTE: id_producto="', h.raw_producto, '"'), NULL),
               IF(dc.sk_cliente  IS NULL,  CONCAT('CLIENTE_INEXISTENTE: id_cliente="', COALESCE(h.raw_cliente, ''), '"'), NULL),
               IF(dt.sk_tiempo   IS NULL,  CONCAT('FECHA_FUERA_DE_DIM_TIEMPO: ', h.fecha), NULL),
               IF(df.sk_fuente   IS NULL,  CONCAT('CANAL_INEXISTENTE: ', h.canal), NULL),
               IF(ds.sk_sentimiento IS NULL, CONCAT('SENTIMIENTO_INEXISTENTE: ', h.clasificacion), NULL),
               IF(ROW_NUMBER() OVER (PARTITION BY h.origen_tabla, h.id_origen ORDER BY h.id_opinion) > 1,
                  CONCAT('ID_DUPLICADO: ', h.id_origen), NULL)
           ), '') AS motivo
    FROM tmp_stg_hechos h
    LEFT JOIN dim_producto    dp ON dp.sk_producto = h.sk_producto
    LEFT JOIN dim_cliente     dc ON dc.sk_cliente  = h.sk_cliente
    LEFT JOIN dim_tiempo      dt ON dt.fecha       = h.fecha
    LEFT JOIN dim_fuente      df ON df.canal       = h.canal
    LEFT JOIN dim_sentimiento ds ON ds.nombre      = h.clasificacion;

    -- 3) Auditoría de rechazos y carga de los válidos (sin START TRANSACTION/COMMIT: la transacción es de quien llama)
    INSERT INTO opiniones_staging.stg_rechazo (id_ejecucion, fuente, fila, motivo, fecha_registro)
    SELECT p_id_ejecucion,
           CONCAT('DW: fact_opinion (', v.origen_tabla, ')'),
           v.fila_staging,
           LEFT(v.motivo, 255),
           UTC_TIMESTAMP()
    FROM tmp_hechos_val v
    WHERE v.motivo IS NOT NULL
    ORDER BY v.id_opinion;
    SET v_rec = ROW_COUNT();

    INSERT INTO fact_opinion (id_opinion, id_origen, sk_tiempo, sk_producto, sk_cliente, sk_fuente, sk_sentimiento,
                              puntaje, es_positiva, es_neutra, es_negativa, cantidad)
    SELECT v.id_opinion, v.id_origen, v.sk_tiempo, v.sk_producto, v.sk_cliente, v.sk_fuente, v.sk_sentimiento,
           v.puntaje,
           IF(v.clasificacion = 'Positiva', 1, 0),
           IF(v.clasificacion = 'Neutra', 1, 0),
           IF(v.clasificacion = 'Negativa', 1, 0),
           1
    FROM tmp_hechos_val v
    WHERE v.motivo IS NULL
    ORDER BY v.id_opinion;
    SET v_ins = ROW_COUNT();

    DROP TEMPORARY TABLE IF EXISTS tmp_hechos_val;
    DROP TEMPORARY TABLE IF EXISTS tmp_stg_hechos;
    SET p_insertadas   = v_ins;
    SET p_actualizadas = 0;     -- carga completa: siempre se parte de una tabla vacía (sp_limpiar_facts)
    SET p_rechazadas   = v_rec;
END$$
DELIMITER ;
