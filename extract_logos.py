"""
Extrae los logos embebidos en el PDF del boletín y los asocia a su acta.

Asociación por BLOQUE, no por proximidad de y0: cada acta ocupa desde su
etiqueta "(21) Acta N" hasta la etiqueta de la próxima acta de la página, y
un logo pertenece al bloque que contiene el centro vertical de su rect.
La versión anterior exigía |y0_logo - y0_acta| < ~17pt, así que cualquier
logo ubicado debajo de la etiqueta (el layout habitual) se perdía.

La imagen se obtiene renderizando el rect de la página (clip), no el
objeto crudo: así se respeta la máscara de transparencia (SMask) y el
fondo real de la página. Después pasa por logo_utils.normalizar_logo,
el mismo pipeline que usa la cartera, antes de hashear.

Devuelve {numero_acta: {"phash","dhash","whash","ahash","png"}} y deja
estadísticas en extraer_logos.stats para diagnóstico.
"""
from __future__ import annotations

import io
import re

import pymupdf as fitz
from PIL import Image

from logo_utils import procesar_logo_bytes

# Filtros en puntos de página: descartan líneas/divisores y fondos de
# página completa sin perder logos chicos (antes AREA_MIN=1600 descartaba
# todo logo menor a 40x40pt).
LADO_MIN = 12
AREA_MIN = 400
ASPECTO_MAX = 20
FRACCION_PAGINA_MAX = 0.85


def _actas_en_pagina(page) -> list[dict]:
    words = page.get_text("words")
    actas = []
    for i, w in enumerate(words):
        if w[4] == "Acta" and i + 1 < len(words) and re.fullmatch(r"\d+", words[i + 1][4]):
            # Evitar duplicar la misma acta si la etiqueta se repite.
            if actas and actas[-1]["numero"] == words[i + 1][4]:
                continue
            actas.append({"numero": words[i + 1][4], "y0": w[1]})
    actas.sort(key=lambda a: a["y0"])
    return actas


def _acta_del_bloque(actas: list[dict], centro_y: float, alto_pagina: float):
    """Acta cuyo bloque [y0_acta, y0_siguiente) contiene centro_y."""
    elegida = None
    for acta in actas:
        if centro_y >= acta["y0"] - 6:  # margen chico sobre la etiqueta
            elegida = acta
        else:
            break
    return elegida["numero"] if elegida else None


def extraer_logos(pdf_path: str, tolerancia_y: float = None) -> dict:
    # tolerancia_y queda por compatibilidad; ya no se usa (asociación por bloque).
    doc = fitz.open(pdf_path)
    resultado: dict[str, dict] = {}
    stats = {"paginas": 0, "imagenes_vistas": 0, "descartadas_filtro": 0,
             "sin_bloque": 0, "asociadas": 0, "errores": 0}

    for page in doc:
        stats["paginas"] += 1
        actas = _actas_en_pagina(page)
        if not actas:
            continue
        area_pagina = page.rect.width * page.rect.height

        for img in page.get_images(full=True):
            xref = img[0]
            for rect in page.get_image_rects(xref):
                stats["imagenes_vistas"] += 1
                area = rect.width * rect.height
                aspecto = max(rect.width, rect.height) / max(1.0, min(rect.width, rect.height))
                if (rect.width < LADO_MIN or rect.height < LADO_MIN
                        or area < AREA_MIN or aspecto > ASPECTO_MAX
                        or area > area_pagina * FRACCION_PAGINA_MAX):
                    stats["descartadas_filtro"] += 1
                    continue

                numero = _acta_del_bloque(actas, (rect.y0 + rect.y1) / 2, page.rect.height)
                if not numero:
                    stats["sin_bloque"] += 1
                    continue

                # Si el acta ya tiene un logo más grande, conservar ese:
                # en un bloque puede haber íconos chicos además del logo.
                previa = resultado.get(numero)
                if previa and previa.get("_area", 0) >= area:
                    continue
                try:
                    # Render del clip: respeta SMask/transparencia y fondo.
                    pix = page.get_pixmap(clip=rect, matrix=fitz.Matrix(3, 3), alpha=False)
                    png_crudo = pix.tobytes("png")
                    datos = procesar_logo_bytes(png_crudo)
                    datos["_area"] = area
                    resultado[numero] = datos
                    stats["asociadas"] += 1
                except Exception:
                    stats["errores"] += 1
                    continue

    for datos in resultado.values():
        datos.pop("_area", None)
    extraer_logos.stats = stats
    return resultado


if __name__ == "__main__":
    import sys
    import json

    logos = extraer_logos(sys.argv[1])
    print(f"{len(logos)} logos asociados a actas")
    print("stats:", extraer_logos.stats)
    if len(sys.argv) > 2:
        serializable = {
            acta: {k: v for k, v in datos.items() if k != "png"}
            for acta, datos in logos.items()
        }
        with open(sys.argv[2], "w", encoding="utf-8") as f:
            json.dump(serializable, f, indent=2)
        print(f"-> guardado en {sys.argv[2]}")
