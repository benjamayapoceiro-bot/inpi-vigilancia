"""Plazo de oposición INPI.

Ley 22.362 art. 13: las oposiciones deben efectuarse dentro de los
treinta (30) días CORRIDOS de la publicación en el Boletín de Marcas.
El cómputo excluye el día de publicación (CCyC art. 6), por lo que el
vencimiento es fecha_publicacion + 30 días calendario, sin ajuste por
feriados ni fines de semana (la presentación es electrónica, art. 14).
Fuente: https://www.argentina.gob.ar/normativa/nacional/18803/actualizacion
"""
from datetime import date, timedelta

DIAS_OPOSICION = 30
TEXTO_PLAZO_OPOSICION = "30 días corridos desde la publicación (art. 13, Ley 22.362)"


def fecha_limite_oposicion(fecha_publicacion: date) -> date:
    return fecha_publicacion + timedelta(days=DIAS_OPOSICION)
