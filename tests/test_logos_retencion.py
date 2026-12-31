"""Tests de la regla de logos de Timmy (2026-12-31).

Comparar todos los logos en memoria, guardar solo los que generan alerta
(similitud con cartera/estudio) y borrarlos automáticamente a los 7 días.
"""
import unittest
from datetime import datetime, timedelta, timezone

from cron_check_boletines import (
    limpiar_logos_alertas_vencidos,
    subir_logos_de_alertas,
)

AHORA = datetime(2026, 12, 31, 12, 0, tzinfo=timezone.utc)
BASE = "https://proyecto.supabase.co/storage/v1/object/logos-marcas"


def fila(id_, path, dias_atras):
    return {
        "id": id_,
        "logo_url_acta": f"{BASE}/{path}",
        "created_at": (AHORA - timedelta(days=dias_atras)).isoformat(),
    }


class SubidaSoloConAlertaTests(unittest.TestCase):
    def setUp(self):
        self.subidas = []

        def upload(path, png, content_type="image/png"):
            self.subidas.append(path)
            return f"{BASE}/{path}"

        self.upload = upload
        self.actas = [{"acta": "111"}, {"acta": "222"}]
        self.logos = {
            "111": {"png": b"png-111"},
            "222": {"png": b"png-222"},
        }

    def test_acta_sin_alerta_no_sube_nada(self):
        subidos = subir_logos_de_alertas(
            [], self.actas, self.logos, "6000", self.upload)
        self.assertEqual(subidos, 0)
        self.assertEqual(self.subidas, [])
        self.assertNotIn("logo_url_acta", self.actas[0])

    def test_acta_con_alerta_sube_y_la_fila_lleva_la_url(self):
        alertas = [{"acta_nueva": "222"}, {"acta_nueva": "222"}]  # 2 estudios
        subidos = subir_logos_de_alertas(
            alertas, self.actas, self.logos, "6000", self.upload)
        self.assertEqual(subidos, 1)  # una sola subida aunque haya 2 alertas
        self.assertEqual(self.subidas, ["actas/6000/222.png"])
        # Así lo toma la fila de alertas en la corrida:
        url = next((a.get("logo_url_acta") for a in self.actas
                    if a.get("acta") == "222"), None)
        self.assertEqual(url, f"{BASE}/actas/6000/222.png")
        self.assertNotIn("logo_url_acta", self.actas[0])

    def test_fallo_de_subida_no_rompe(self):
        def upload_roto(path, png, content_type="image/png"):
            raise RuntimeError("storage caído")

        subidos = subir_logos_de_alertas(
            [{"acta_nueva": "111"}], self.actas, self.logos, "6000",
            upload_roto)
        self.assertEqual(subidos, 0)


class Retencion7DiasTests(unittest.TestCase):
    def correr(self, filas, borrar=None):
        self.borrados = []
        self.limpiadas = []

        def borrar_default(paths):
            self.borrados.extend(paths)

        return limpiar_logos_alertas_vencidos(
            lambda: filas,
            borrar or borrar_default,
            lambda alerta_id: self.limpiadas.append(alerta_id),
            ahora=AHORA,
            log=lambda _msg: None,
        )

    def test_borra_solo_mas_de_7_dias_y_no_toca_cartera(self):
        filas = [
            fila(1, "actas/5900/111.png", 8),    # vencido: se borra
            fila(2, "actas/5990/222.png", 3),    # reciente: queda
            fila(3, "logos/marca-1.png", 90),     # cartera: jamás se toca
        ]
        borrados = self.correr(filas)
        self.assertEqual(borrados, 1)
        self.assertEqual(self.borrados, ["actas/5900/111.png"])
        self.assertEqual(self.limpiadas, [1])

    def test_logo_compartido_espera_a_la_alerta_mas_nueva(self):
        filas = [
            fila(1, "actas/5900/111.png", 20),
            fila(2, "actas/5900/111.png", 2),  # otro estudio, alerta nueva
        ]
        self.assertEqual(self.correr(filas), 0)
        self.assertEqual(self.borrados, [])

    def test_fallo_de_storage_no_limpia_ni_rompe(self):
        def borrar_roto(paths):
            raise RuntimeError("storage caído")

        filas = [fila(1, "actas/5900/111.png", 8)]
        self.assertEqual(self.correr(filas, borrar=borrar_roto), 0)
        self.assertEqual(self.limpiadas, [])

    def test_fallo_de_base_no_rompe(self):
        def get_roto():
            raise RuntimeError("base restringida")

        resultado = limpiar_logos_alertas_vencidos(
            get_roto, lambda paths: None, lambda _id: None,
            ahora=AHORA, log=lambda _msg: None)
        self.assertEqual(resultado, 0)


if __name__ == "__main__":
    unittest.main()
