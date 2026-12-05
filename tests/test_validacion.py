import pytest

from etl_python.validacion import (ErrorFuente, normalizar_id, validar_cliente, validar_comentario_social,
                                   validar_encuesta, validar_producto, validar_resena, verificar_columnas)


@pytest.mark.parametrize("valor,prefijo,esperado", [
    ("C007", "C", 7), ("c007", "C", 7), ("P016", "P", 16), ("007", "C", 7), ("7", "P", 7), ("  C12 ", "C", 12),
    ("P016", "C", None),          # un cliente no puede llamarse P016
    ("C007", "P", None),
    ("0", "C", None), ("C0", "C", None),       # 0 está reservado
    ("abc", "C", None), ("", "C", None), (None, "C", None),
    ("1234567890", "C", None),   # más de 9 dígitos
    ("C-7", "C", None),
])
def test_normalizar_id(valor, prefijo, esperado):
    assert normalizar_id(valor, prefijo) == esperado


def test_cliente_valido():
    valores, motivo = validar_cliente({"IdCliente": "1", "Nombre": "Ana", "Email": "ana@mail.com"})
    assert motivo is None and valores == ("1", "Ana", "ana@mail.com")


@pytest.mark.parametrize("email", ["ana@mail", "sin-arroba.com", "a b@mail.com", ""])
def test_cliente_email_invalido(email):
    valores, motivo = validar_cliente({"IdCliente": "1", "Nombre": "Ana", "Email": email})
    assert valores is None and "Email" in motivo


def test_longitudes_de_staging_son_rechazo_de_fila():
    _, motivo = validar_cliente({"IdCliente": "x" * 21, "Nombre": "n" * 101, "Email": "a@b.co"})
    assert "IdCliente excede 20" in motivo and "Nombre excede 100" in motivo      # acumula todos los motivos
    _, motivo = validar_producto({"IdProducto": "1", "Nombre": "p", "Categoría": "c" * 51})
    assert "Categoría excede 50" in motivo


def _encuesta(**cambios):
    base = {"IdOpinion": "1", "IdCliente": "2", "IdProducto": "3", "Fecha": "2025-07-15", "Comentario": "ok",
            "Clasificación": "Positiva", "PuntajeSatisfacción": "5", "Fuente": "EncuestaInterna"}
    base.update(cambios)
    return validar_encuesta(base)


def test_encuesta_valida_y_casos_invalidos():
    valores, motivo = _encuesta()
    assert motivo is None and valores[3] == "2025-07-15" and valores[6] == 5
    assert _encuesta(Fecha="15/07/2025")[1] is not None
    assert _encuesta(**{"PuntajeSatisfacción": "6"})[1] is not None
    assert _encuesta(**{"PuntajeSatisfacción": "tres"})[1] is not None
    assert _encuesta(**{"Clasificación": "Regular"})[1] is not None
    assert "excede 30" in _encuesta(Fuente="f" * 31)[1]


def test_resena_acepta_fecha_de_base_de_datos():
    import datetime
    valores, motivo = validar_resena({"IdReview": "W1", "IdCliente": "C1", "IdProducto": "P1",
                                      "Fecha": datetime.date(2025, 3, 1), "Comentario": "bien", "Rating": 4})
    assert motivo is None and valores[3] == "2025-03-01" and valores[5] == 4


def test_comentario_social_cliente_opcional_pero_canal_cerrado():
    base = {"id_comentario": "T1", "id_cliente": None, "id_producto": "P1", "canal": "Twitter",
            "fecha": "2025-01-02", "comentario": "hola"}
    valores, motivo = validar_comentario_social(base)
    assert motivo is None and valores[1] is None            # anónimo legítimo
    assert validar_comentario_social(dict(base, id_cliente=""))[0][1] is None
    assert validar_comentario_social(dict(base, canal="TikTok"))[1] is not None
    assert "id_cliente excede 20" in validar_comentario_social(dict(base, id_cliente="C" * 21))[1]


def test_columnas_faltantes_invalidan_la_fuente():
    with pytest.raises(ErrorFuente) as e:
        verificar_columnas(["IdCliente", "Nombre"], ("IdCliente", "Nombre", "Email"), "CSV: clientes")
    assert "Email" in str(e.value)
