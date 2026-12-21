"""Benchmark etiquetado del matcher.

Antes este archivo definía funciones test_* sueltas que
`python -m unittest discover` NO ejecutaba, y el benchmark solo imprimía
sin asserts. Ahora es un TestCase real con precisión/recall medibles.
"""
import unittest

from matcher import similitud, distancia_logo_combinada, relacion_clases, buscar_coincidencias

# (a, b, debería_alertar_en_misma_clase)
PARES_ETIQUETADOS = [
    # Positivos: misma marca con variación ortográfica/fonética
    ("CASA CUMBRE", "CASA CUMBRRE", True),
    ("CASA CUMBRE", "CASA CUMBRE", True),
    ("CRESPO THURN", "CRESPO THURM", True),
    ("AYUDIN", "AYUDIN ANTI-SPLASH", True),
    ("CASA DE CUMBRE", "CASA CUMBRE", True),
    ("CUMBRES PATAGONICAS", "CUMBRE PATAGONICA", True),
    ("PHARMA", "FARMA", True),
    ("LLAVE", "YAVE", True),
    ("CASA", "CAZA", True),
    ("TAXI", "TACSI", True),
    ("HIELO", "YELO", True),
    ("QUESO", "KESO", True),
    ("ZAPATO", "SAPATO", True),
    ("CUMBRE", "KUMBRE", True),
    ("BACA", "VAKA", True),
    ("TORTE", "TORTEN", True),
    # Negativos: marcas distintas o contrastes fonológicos reales
    ("REALLY UP", "REAL AGENCY", False),
    ("CHICO", "YICO", False),
    ("PEÑA", "PENA", False),
    ("WAKA", "BAKA", False),
    ("GUERRA", "JERRA", False),
    ("PERRO", "PERO", False),
    ("CASA CUMBRE", "CASA LUNA", False),
    ("ALPHA", "OMEGA", False),
]

UMBRAL = 0.60


class BenchmarkTests(unittest.TestCase):
    def test_precision_y_recall(self):
        tp = fp = fn = tn = 0
        for a, b, esperado in PARES_ETIQUETADOS:
            alerta = similitud(a, b, "misma")["score"] >= UMBRAL
            if alerta and esperado:
                tp += 1
            elif alerta and not esperado:
                fp += 1
            elif not alerta and esperado:
                fn += 1
            else:
                tn += 1
        precision = tp / (tp + fp) if tp + fp else 1.0
        recall = tp / (tp + fn) if tp + fn else 1.0
        print(f"\nbenchmark: TP={tp} FP={fp} FN={fn} TN={tn} "
              f"precision={precision:.3f} recall={recall:.3f}")
        self.assertGreaterEqual(recall, 0.90)
        self.assertGreaterEqual(precision, 0.85)

    def test_siglas_no_matchean(self):
        vig = [{"id": "9", "nombre": "IBM", "clase": 9, "cliente": "x", "tipo": "D"}]
        actas = [{"acta": "5000009", "denominacion": "IBN", "clase": 9, "titulares": []}]
        self.assertEqual(buscar_coincidencias(vig, actas), [])

    def test_mixta_matchea_texto(self):
        vig = [{"id": "1", "nombre": "CASA CUMBRE", "clase": 42, "cliente": "Casa Cumbre",
                "tipo": "M", "logo_phash": "ffff0000ffff0000", "logo_dhash": "ffff0000ffff0000"}]
        actas = [{"acta": "5000010", "denominacion": "CASA CUMBRE", "clase": 42, "titulares": []}]
        tipos = [a["tipo_match"] for a in buscar_coincidencias(vig, actas)]
        self.assertIn("texto", tipos)

    def test_logo_identico_y_distinto(self):
        vig = {"logo_phash": "ffff0000ffff0000", "logo_dhash": "ffff0000ffff0000"}
        self.assertEqual(distancia_logo_combinada(vig, dict(vig)), 1.0)
        distinto = {"logo_phash": "0000000000000000", "logo_dhash": "0000000000000000"}
        self.assertLess(distancia_logo_combinada(vig, distinto), 0.60)

    def test_relaciones_de_clase(self):
        self.assertEqual(relacion_clases(36, 36), "misma")
        self.assertEqual(relacion_clases(9, 35), "afin")
        self.assertEqual(relacion_clases(42, 5), "distinta")


if __name__ == "__main__":
    unittest.main()
