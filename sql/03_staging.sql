-- =====================================================================
-- Zona de aterrizaje (staging) del proceso de extracción.
-- Guarda los datos tal como se extrajeron, SIN claves foráneas: la integridad referencial se valida
-- en la etapa de carga hacia la base analítica. Cada fila lleva el id de la ejecución que la trajo.
-- Las tablas de datos tienen una clave técnica id_fila (orden de llegada) e índice por id_ejecucion, porque los
-- procedimientos de carga filtran por ejecución. Si ya tenías estas tablas de una versión anterior, bórralas (DROP TABLE de
-- stg_cliente, stg_producto, stg_encuesta, stg_resena y stg_comentario_social; son datos transitorios) y vuelve a correr este script.
-- =====================================================================
CREATE DATABASE IF NOT EXISTS opiniones_staging
  CHARACTER SET utf8mb4
  COLLATE utf8mb4_unicode_ci;

USE opiniones_staging;

CREATE TABLE IF NOT EXISTS stg_ejecucion (
    id_ejecucion CHAR(36)    NOT NULL PRIMARY KEY,
    inicio       DATETIME    NOT NULL,
    fin          DATETIME    NULL,
    estado       VARCHAR(20) NOT NULL
);

CREATE TABLE IF NOT EXISTS stg_rechazo (
    id_rechazo     INT AUTO_INCREMENT PRIMARY KEY,
    id_ejecucion   CHAR(36)     NOT NULL,
    fuente         VARCHAR(40)  NOT NULL,
    fila           INT          NOT NULL,
    motivo         VARCHAR(255) NOT NULL,
    fecha_registro DATETIME     NOT NULL,
    KEY ix_stg_rechazo_ejecucion (id_ejecucion)
);

CREATE TABLE IF NOT EXISTS stg_cliente (
    id_fila          INT          NOT NULL AUTO_INCREMENT PRIMARY KEY,
    id_cliente       VARCHAR(20)  NOT NULL,
    nombre           VARCHAR(100) NOT NULL,
    email            VARCHAR(150) NOT NULL,
    id_ejecucion     CHAR(36)     NOT NULL,
    fecha_extraccion DATETIME     NOT NULL,
    KEY ix_stg_cliente_ejecucion (id_ejecucion)
);

CREATE TABLE IF NOT EXISTS stg_producto (
    id_fila          INT          NOT NULL AUTO_INCREMENT PRIMARY KEY,
    id_producto      VARCHAR(20)  NOT NULL,
    nombre           VARCHAR(100) NOT NULL,
    categoria        VARCHAR(50)  NOT NULL,
    id_ejecucion     CHAR(36)     NOT NULL,
    fecha_extraccion DATETIME     NOT NULL,
    KEY ix_stg_producto_ejecucion (id_ejecucion)
);

CREATE TABLE IF NOT EXISTS stg_encuesta (
    id_fila          INT          NOT NULL AUTO_INCREMENT PRIMARY KEY,
    id_opinion       VARCHAR(20) NOT NULL,
    id_cliente       VARCHAR(20) NOT NULL,
    id_producto      VARCHAR(20) NOT NULL,
    fecha            DATE        NOT NULL,
    comentario       TEXT        NOT NULL,
    clasificacion    VARCHAR(20) NOT NULL,
    puntaje          TINYINT     NOT NULL,
    fuente           VARCHAR(30) NOT NULL,
    id_ejecucion     CHAR(36)    NOT NULL,
    fecha_extraccion DATETIME    NOT NULL,
    KEY ix_stg_encuesta_ejecucion (id_ejecucion)
);

CREATE TABLE IF NOT EXISTS stg_resena (
    id_fila          INT          NOT NULL AUTO_INCREMENT PRIMARY KEY,
    id_resena        VARCHAR(20) NOT NULL,
    id_cliente       VARCHAR(20) NOT NULL,
    id_producto      VARCHAR(20) NOT NULL,
    fecha            DATE        NOT NULL,
    comentario       TEXT        NOT NULL,
    rating           TINYINT     NOT NULL,
    id_ejecucion     CHAR(36)    NOT NULL,
    fecha_extraccion DATETIME    NOT NULL,
    KEY ix_stg_resena_ejecucion (id_ejecucion)
);

CREATE TABLE IF NOT EXISTS stg_comentario_social (
    id_fila          INT          NOT NULL AUTO_INCREMENT PRIMARY KEY,
    id_comentario    VARCHAR(20) NOT NULL,
    id_cliente       VARCHAR(20) NULL,
    id_producto      VARCHAR(20) NOT NULL,
    canal            VARCHAR(20) NOT NULL,
    fecha            DATE        NOT NULL,
    comentario       TEXT        NOT NULL,
    id_ejecucion     CHAR(36)    NOT NULL,
    fecha_extraccion DATETIME    NOT NULL,
    KEY ix_stg_comentario_social_ejecucion (id_ejecucion)
);
