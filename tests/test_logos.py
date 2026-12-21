"""Tests de extracción/normalización de logos con PDF sintéticos."""
import io
import os
import tempfile
import unittest

import pymupdf as fitz
from PIL import Image, ImageDraw

from extract_logos import extraer_logos
from logo_utils import procesar_logo_bytes, hashes_de_imagen
from matcher import distancia_logo_combinada


def logo_png(size=(200, 100), bg="white", fg="black", alpha=False):
    im = Image.new("RGBA" if alpha else "RGB", size, bg)
    d = ImageDraw.Draw(im)
    d.ellipse([10, 10, 90, 90], outline=fg, width=8)
    d.rectangle([110, 40, 190, 60], fill=fg)
    d.rectangle([110, 70, 170, 85], fill=fg)
    buf = io.BytesIO()
    im.save(buf, format="PNG")
    return buf.getvalue()


def pdf_con_logo(dy=0, rect=(400, 100, 500, 150), actas=((100, "1234567"),)):
    doc = fitz.open()
    page = doc.new_page(width=595, height=842)
    for y, numero in actas:
        page.insert_text((40, y), f"(21) Acta {numero} (51) Clase 9")
        page.insert_text((40, y + 30), "(40) M (54) EJEMPLO")
    x0, y0, x1, y1 = rect
    page.insert_image(fitz.Rect(x0, y0 + dy, x1, y1 + dy), stream=logo_png())
    fd, path = tempfile.mkstemp(suffix=".pdf")
    os.close(fd)
    doc.save(path)
    doc.close()
    return path


class ExtraccionLogosTests(unittest.TestCase):
    def test_logo_debajo_de_la_etiqueta_se_asocia(self):
        # Regresión: antes exigía |y0_logo - y0_acta| < ~17pt y se perdía.
        for dy in (0, 20, 40, 80, 150):
            path = pdf_con_logo(dy=dy)
            try:
                self.assertEqual(list(extraer_logos(path).keys()), ["1234567"], f"dy={dy}")
            finally:
                os.unlink(path)

    def test_logo_chico_no_se_descarta(self):
        path = pdf_con_logo(rect=(400, 100, 430, 130))
        try:
            self.assertEqual(list(extraer_logos(path).keys()), ["1234567"])
        finally:
            os.unlink(path)

    def test_logo_pertenece_al_bloque_anterior(self):
        path = pdf_con_logo(rect=(400, 180, 500, 230),
                            actas=((100, "1111111"), (260, "2222222")))
        try:
            self.assertEqual(list(extraer_logos(path).keys()), ["1111111"])
        finally:
            os.unlink(path)


class NormalizacionLogosTests(unittest.TestCase):
    def _score(self, png_a, png_b):
        a, b = procesar_logo_bytes(png_a), procesar_logo_bytes(png_b)
        vig = {f"logo_{k}": a[k] for k in ("phash", "dhash", "whash", "ahash")}
        acta = {f"logo_{k}": b[k] for k in ("phash", "dhash", "whash", "ahash")}
        return distancia_logo_combinada(vig, acta)

    def test_transparente_vs_fondo_blanco(self):
        # Regresión principal: convert("RGB") dejaba el transparente en negro.
        transparente = logo_png(bg=(0, 0, 0, 0), fg=(0, 0, 0, 255), alpha=True)
        self.assertGreaterEqual(self._score(logo_png(), transparente), 0.95)

    def test_padding_variable(self):
        con_padding = logo_png(size=(600, 400))
        # logo_png dibuja en la esquina; el recorte de borde debe compensar.
        self.assertGreaterEqual(self._score(logo_png(), con_padding), 0.80)

    def test_invertido(self):
        invertido = logo_png(bg="black", fg="white")
        self.assertGreaterEqual(self._score(logo_png(), invertido), 0.90)

    def test_logo_distinto_no_matchea(self):
        im = Image.new("RGB", (200, 100), "white")
        d = ImageDraw.Draw(im)
        d.polygon([(100, 5), (190, 95), (10, 95)], outline="black", width=8)
        buf = io.BytesIO()
        im.save(buf, format="PNG")
        self.assertLess(self._score(logo_png(), buf.getvalue()), 0.75)

    def test_hashes_estables(self):
        im = Image.open(io.BytesIO(logo_png()))
        self.assertEqual(hashes_de_imagen(im), hashes_de_imagen(im.copy()))


if __name__ == "__main__":
    unittest.main()
