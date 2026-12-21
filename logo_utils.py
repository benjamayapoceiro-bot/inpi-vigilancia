"""Normalización y hashes de logos.

La causa principal de falsos negativos era comparar imágenes sin normalizar:
un logo transparente convertido con ``convert("RGB")`` queda sobre fondo
negro, mientras que el mismo logo en el boletín viene sobre blanco; y el
padding blanco variable cambia por completo los hashes perceptuales.

Toda imagen que entra al sistema (boletín o cartera) pasa por el mismo
pipeline: componer alfa sobre blanco, pasar a gris, recortar el borde
uniforme, invertir si el fondo es oscuro, pad cuadrado con margen fijo y
redimensionar. Recién ahí se calculan pHash/dHash/wHash/aHash.
"""
from __future__ import annotations

import io

import imagehash
from PIL import Image, ImageOps

TAMANO_NORMALIZADO = 256
MARGEN_RATIO = 0.08


def _componer_sobre_blanco(im: Image.Image) -> Image.Image:
    if im.mode in ("RGBA", "LA") or (im.mode == "P" and "transparency" in im.info):
        rgba = im.convert("RGBA")
        fondo = Image.new("RGBA", rgba.size, (255, 255, 255, 255))
        fondo.alpha_composite(rgba)
        return fondo.convert("RGB")
    return im.convert("RGB")


def _recortar_borde_uniforme(gris: Image.Image) -> Image.Image:
    """Recorta el margen uniforme (blanco o negro) alrededor del dibujo."""
    # Fondo estimado por las esquinas: si es oscuro, el logo viene invertido.
    w, h = gris.size
    esquinas = [gris.getpixel((0, 0)), gris.getpixel((w - 1, 0)),
                gris.getpixel((0, h - 1)), gris.getpixel((w - 1, h - 1))]
    fondo_oscuro = sum(esquinas) / len(esquinas) < 128
    if fondo_oscuro:
        gris = ImageOps.invert(gris)
    # Máscara de "tinta": píxeles claramente más oscuros que el fondo blanco.
    mascara = gris.point(lambda p: 255 if p < 242 else 0)
    bbox = mascara.getbbox()
    if bbox:
        gris = gris.crop(bbox)
    return gris


def normalizar_logo(im: Image.Image, tamano: int = TAMANO_NORMALIZADO) -> Image.Image:
    """Devuelve el logo en gris, recortado, cuadrado y con margen fijo."""
    gris = _componer_sobre_blanco(im).convert("L")
    gris = _recortar_borde_uniforme(gris)
    lado = max(gris.size)
    margen = max(2, int(lado * MARGEN_RATIO))
    cuadrado = Image.new("L", (lado + 2 * margen, lado + 2 * margen), 255)
    cuadrado.paste(gris, ((cuadrado.width - gris.width) // 2,
                          (cuadrado.height - gris.height) // 2))
    return cuadrado.resize((tamano, tamano), Image.LANCZOS)


def hashes_de_imagen(im: Image.Image) -> dict:
    norm = normalizar_logo(im)
    return {
        "phash": str(imagehash.phash(norm)),
        "dhash": str(imagehash.dhash(norm)),
        "whash": str(imagehash.whash(norm)),
        "ahash": str(imagehash.average_hash(norm)),
    }


def procesar_logo_bytes(img_bytes: bytes) -> dict:
    """Hashes + PNG normalizado a partir de bytes (PNG/JPG/etc.)."""
    im = Image.open(io.BytesIO(img_bytes))
    im.load()
    norm = normalizar_logo(im)
    buf = io.BytesIO()
    norm.convert("RGB").save(buf, format="PNG")
    return {
        "phash": str(imagehash.phash(norm)),
        "dhash": str(imagehash.dhash(norm)),
        "whash": str(imagehash.whash(norm)),
        "ahash": str(imagehash.average_hash(norm)),
        "png": buf.getvalue(),
    }


def verificar_con_sift(png_a: bytes, png_b: bytes) -> float | None:
    """Verificación local opcional con OpenCV SIFT + ratio test + RANSAC.

    Devuelve score 0-1 (inliers sobre el menor número de keypoints) o None
    si OpenCV no está instalado o alguna imagen no tiene keypoints.
    Es una segunda señal para la zona gris de los hashes, no un reemplazo.
    """
    try:
        import cv2
        import numpy as np
    except ImportError:
        return None

    def descriptores(png):
        arr = np.frombuffer(png, dtype=np.uint8)
        img = cv2.imdecode(arr, cv2.IMREAD_GRAYSCALE)
        if img is None:
            return None, None
        img = cv2.resize(img, (256, 256))
        sift = cv2.SIFT_create()
        kp, des = sift.detectAndCompute(img, None)
        return kp, des

    kp_a, des_a = descriptores(png_a)
    kp_b, des_b = descriptores(png_b)
    if des_a is None or des_b is None or len(kp_a) < 4 or len(kp_b) < 4:
        return None
    matcher = cv2.BFMatcher()
    pares = matcher.knnMatch(des_a, des_b, k=2)
    buenos = []
    for par in pares:
        if len(par) == 2 and par[0].distance < 0.75 * par[1].distance:
            buenos.append(par[0])
    if len(buenos) < 4:
        return round(len(buenos) / max(1, min(len(kp_a), len(kp_b))), 3)
    import numpy as np
    src = np.float32([kp_a[m.queryIdx].pt for m in buenos]).reshape(-1, 1, 2)
    dst = np.float32([kp_b[m.trainIdx].pt for m in buenos]).reshape(-1, 1, 2)
    _, mascara = cv2.estimateAffinePartial2D(src, dst, method=cv2.RANSAC,
                                             ransacReprojThreshold=5.0)
    inliers = int(mascara.sum()) if mascara is not None else len(buenos)
    return round(min(1.0, inliers / max(1, min(len(kp_a), len(kp_b)))), 3)
