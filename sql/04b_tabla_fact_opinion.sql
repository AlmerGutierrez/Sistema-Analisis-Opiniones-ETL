-- Tabla de hechos fact_opinion. RECONSTRUIDA a partir de la descripción del proyecto (PK compuesta, UNIQUE en id_opinion,
-- FKs a las 5 dimensiones, índices en las claves sustitutas y CHECK de puntaje 1..5). Compárala con tu DDL real:
--   SHOW CREATE TABLE opiniones_dw.fact_opinion;
USE opiniones_dw;
CREATE TABLE IF NOT EXISTS fact_opinion (
    id_opinion     INT         NOT NULL,
    id_origen      VARCHAR(20) NOT NULL,
    sk_tiempo      INT         NOT NULL,
    sk_producto    INT         NOT NULL,
    sk_cliente     INT         NOT NULL,
    sk_fuente      INT         NOT NULL,
    sk_sentimiento INT         NOT NULL,
    puntaje        TINYINT     NULL,
    es_positiva    TINYINT(1)  NOT NULL DEFAULT 0,
    es_neutra      TINYINT(1)  NOT NULL DEFAULT 0,
    es_negativa    TINYINT(1)  NOT NULL DEFAULT 0,
    cantidad       TINYINT     NOT NULL DEFAULT 1,
    PRIMARY KEY (sk_tiempo, id_opinion),
    UNIQUE KEY uq_fact_id_opinion (id_opinion),
    KEY ix_fact_producto (sk_producto),
    KEY ix_fact_cliente (sk_cliente),
    KEY ix_fact_fuente (sk_fuente),
    KEY ix_fact_sentimiento (sk_sentimiento),
    CONSTRAINT ck_fact_puntaje CHECK (puntaje IS NULL OR puntaje BETWEEN 1 AND 5),
    CONSTRAINT fk_fact_tiempo      FOREIGN KEY (sk_tiempo)      REFERENCES dim_tiempo (sk_tiempo),
    CONSTRAINT fk_fact_producto    FOREIGN KEY (sk_producto)    REFERENCES dim_producto (sk_producto),
    CONSTRAINT fk_fact_cliente     FOREIGN KEY (sk_cliente)     REFERENCES dim_cliente (sk_cliente),
    CONSTRAINT fk_fact_fuente      FOREIGN KEY (sk_fuente)      REFERENCES dim_fuente (sk_fuente),
    CONSTRAINT fk_fact_sentimiento FOREIGN KEY (sk_sentimiento) REFERENCES dim_sentimiento (sk_sentimiento)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;
