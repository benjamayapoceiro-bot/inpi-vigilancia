"""Tests de plazo de oposición, paginación, descarga PDF y parser."""
import os
import tempfile
import unittest
from datetime import date

from http_utils import paginar, descargar_pdf_inpi
from cron_check_boletines import cargar_ledger_ya_enviadas
from plazos import fecha_limite_oposicion
from parse_boletin import parse_boletin


class PlazoTests(unittest.TestCase):
    def test_30_dias_corridos(self):
        # Ley 22.362 art. 13: corridos, sin ajuste por fin de semana.
        self.assertEqual(fecha_limite_oposicion(date(2026, 11, 11)), date(2026, 12, 11))
        self.assertEqual(fecha_limite_oposicion(date(2026, 12, 19)), date(2027, 1, 18))


class PaginacionTests(unittest.TestCase):
    def test_pagina_hasta_agotar(self):
        datos = list(range(2500))
        resultado = paginar(lambda limit, offset: datos[offset:offset + limit],
                            page_size=1000)
        self.assertEqual(resultado, datos)

    def test_pagina_vacia(self):
        self.assertEqual(paginar(lambda limit, offset: []), [])

    def test_ledger_pagina_mas_de_1000_filas(self):
        # Regresión: el ledger se leía sin paginar; con >1000 registros
        # PostgREST cortaba y volvían los emails duplicados.
        filas = [{
            "alerta_key": f"alerta-{i}",
            "destinatario_hash": f"hash-{i}",
            "tipo": "admin",
        } for i in range(2500)]
        offsets = []

        def get_pagina(limit, offset):
            offsets.append(offset)
            return filas[offset:offset + limit]

        resultado = cargar_ledger_ya_enviadas(get_pagina)
        self.assertEqual(offsets, [0, 1000, 2000])
        self.assertEqual(len(resultado), 2500)
        self.assertIn(("alerta-2499", "hash-2499", "admin"), resultado)


class _RespuestaFalsa:
    def __init__(self, datos, headers=None):
        self._datos = datos
        self.headers = headers or {}

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def raise_for_status(self):
        pass

    def iter_content(self, chunk_size=8192):
        yield self._datos


class _SesionFalsa:
    def __init__(self, datos):
        self._datos = datos

    def get(self, url, timeout=60, stream=True):
        return _RespuestaFalsa(self._datos)


class DescargaPdfTests(unittest.TestCase):
    def test_rechaza_host_ajeno(self):
        with self.assertRaises(ValueError):
            descargar_pdf_inpi(_SesionFalsa(b"%PDF-1.4"), "https://evil.example/x.pdf")

    def test_rechaza_no_pdf(self):
        with self.assertRaises(ValueError):
            descargar_pdf_inpi(
                _SesionFalsa(b"<html>error</html>"),
                "https://portaltramites.inpi.gob.ar/Uploads/Boletines/1_3_.pdf")

    def test_acepta_pdf_valido(self):
        datos = descargar_pdf_inpi(
            _SesionFalsa(b"%PDF-1.4 contenido"),
            "https://portaltramites.inpi.gob.ar/Uploads/Boletines/1_3_.pdf")
        self.assertTrue(datos.startswith(b"%PDF"))


class ParserTests(unittest.TestCase):
    def test_parsea_acta_mixta(self):
        texto = (
            "(21) Acta 1234567 (51) Clase 9\n"
            "(40) M (54) EJEMPLO LOGO\n"
            "(22) 01/11/2026\n"
            "(73) JUAN PEREZ - AR *\n"
            "(57) Software y aplicaciones\n"
            "(74) AGENTE - (44) 11/11/2026\n"
        )
        fd, path = tempfile.mkstemp(suffix=".txt")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                f.write(texto)
            records = parse_boletin(path)
        finally:
            os.unlink(path)
        self.assertEqual(len(records), 1)
        self.assertEqual(records[0]["acta"], "1234567")
        self.assertEqual(records[0]["clase"], 9)
        self.assertEqual(records[0]["tipo"], "M")
        self.assertEqual(records[0]["denominacion"], "EJEMPLO LOGO")


if __name__ == "__main__":
    unittest.main()
