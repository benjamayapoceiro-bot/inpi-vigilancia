# Logos y fonética — arquitectura y pendientes

## Diagnóstico de logos (causas raíz)

1. **Asociación frágil**: se exigía que el logo estuviera a menos de ~17pt
   verticales de la etiqueta "Acta". Un logo debajo de la etiqueta se
   perdía. Ahora la asociación es por bloque (de una acta a la siguiente).
2. **Transparencia sobre negro**: `convert("RGB")` compone el alfa sobre
   negro; el mismo logo en el boletín viene sobre blanco. Distancia de
   hashes medida en sintético: pHash 32/64 bits distintos.
3. **Padding variable**: sin recorte de borde, el margen blanco cambia los
   hashes (28-33 bits en sintético).
4. **Logos chicos descartados**: área mínima 40x40pt.
5. **Objeto crudo vs render**: se hasheaba la imagen embebida ignorando la
   máscara de transparencia. Ahora se renderiza el clip de la página.

Pipeline único en `logo_utils.py` para boletín y cartera: alfa sobre
blanco, gris, recorte de borde uniforme, inversión si fondo oscuro, pad
cuadrado con margen fijo, 256x256, pHash+dHash+wHash+aHash.

**Pendiente operativo**: los hashes ya guardados en la cartera son del
pipeline viejo y no comparan bien con los nuevos. Correr
`rehash_cartera.py` (dry-run primero, `--apply` con aprobación) y después
un rescan. La columna `logo_ahash` todavía no existe: el matcher la usa
solo si está presente.

## Segunda etapa visual (preparada, no activada)

- `logo_utils.verificar_con_sift` (OpenCV SIFT + ratio test + RANSAC,
  `requirements-logo.txt`): verificador para la zona gris de hashes.
  Falta cablearlo: requiere las imágenes de ambos lados en el matching
  (hoy la cartera solo aporta hashes) y benchmark con logos reales.
- SSCD ONNX como embedding de copy-detection y OCR Tesseract spa /
  RapidOCR para el elemento denominativo: candidatos evaluados, no
  integrados hasta verificar procedencia/peso de modelos y medir con
  pares etiquetados propios. CLIP no como señal principal; DINOv2 solo
  si el benchmark lo justifica.

## Fonética

Se mantiene RapidFuzz + reglas rioplatenses (corregidos PH, X→KS, RR≠R,
HIELO→YELO) y se agrega señal IPA opcional: Epitran `spa-Latn` con
corrección de yeísmo y PH, distancia por rasgos con PanPhon. Si las
librerías faltan, el matcher degrada a las reglas propias.
Descartadas como dependencia central: Abydos y Beider-Morse (GPL),
phonemizer/espeak (binario externo), Jellyfish/Double Metaphone (inglés;
solo auxiliar para marcas extranjeras si hace falta).

Benchmark etiquetado en `tests/test_matcher_benchmark.py` con asserts de
precisión/recall. Ampliar con pares reales revisados (relevante/falso
positivo del dashboard) antes de mover umbrales.
