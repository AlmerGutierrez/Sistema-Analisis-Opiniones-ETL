-- Fuente OLTP de reseñas web que lee el ETL: base opiniones_fuente_web, tabla web_reviews.
-- (El esquema anterior opiniones_web.resenas de 01_fuente_web.sql ya no lo usa el ETL en Python.)
CREATE DATABASE IF NOT EXISTS opiniones_fuente_web CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci;
USE opiniones_fuente_web;
SET NAMES utf8mb4;

CREATE TABLE IF NOT EXISTS web_reviews (
    IdReview   VARCHAR(10)  NOT NULL PRIMARY KEY,
    IdCliente  VARCHAR(10)  NOT NULL,
    IdProducto VARCHAR(10)  NOT NULL,
    Fecha      DATE         NOT NULL,
    Comentario TEXT         NOT NULL,
    Rating     TINYINT      NOT NULL,
    CONSTRAINT ck_web_reviews_rating CHECK (Rating BETWEEN 1 AND 5)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;
