"""HTTP robusto y paginación PostgREST, compartidos por cron y rescan."""
from __future__ import annotations

from urllib.parse import urlparse

import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

HOST_INPI = "portaltramites.inpi.gob.ar"
MAX_PDF_BYTES = 50 * 1024 * 1024


def sesion_con_reintentos() -> requests.Session:
    """Sesión con retry/backoff solo para métodos idempotentes (GET)."""
    session = requests.Session()
    retry = Retry(
        total=4,
        backoff_factor=1.5,
        status_forcelist=(429, 500, 502, 503, 504),
        allowed_methods=frozenset({"GET"}),
        respect_retry_after_header=True,
    )
    adapter = HTTPAdapter(max_retries=retry)
    session.mount("https://", adapter)
    session.mount("http://", adapter)
    return session


def descargar_pdf_inpi(session: requests.Session, url: str,
                       max_bytes: int = MAX_PDF_BYTES) -> bytes:
    """Descarga un PDF del INPI validando host, tamaño y magic bytes."""
    parsed = urlparse(url)
    if parsed.scheme != "https" or parsed.hostname != HOST_INPI:
        raise ValueError(f"URL de boletín fuera del host INPI: {url!r}")
    with session.get(url, timeout=60, stream=True) as r:
        r.raise_for_status()
        largo = r.headers.get("Content-Length")
        if largo and int(largo) > max_bytes:
            raise ValueError(f"PDF demasiado grande: {largo} bytes")
        chunks, total = [], 0
        for chunk in r.iter_content(chunk_size=256 * 1024):
            total += len(chunk)
            if total > max_bytes:
                raise ValueError("PDF supera el tamaño máximo permitido")
            chunks.append(chunk)
    datos = b"".join(chunks)
    if not datos.startswith(b"%PDF"):
        raise ValueError("La descarga no es un PDF (magic bytes ausentes)")
    return datos


def paginar(get_pagina, page_size: int = 1000) -> list:
    """Junta todas las páginas. get_pagina(limit, offset) -> lista.

    PostgREST devuelve como máximo ~1000 filas por defecto: sin paginar,
    una cartera grande se procesaba incompleta y en silencio.
    """
    filas, offset = [], 0
    while True:
        pagina = get_pagina(page_size, offset) or []
        filas.extend(pagina)
        if len(pagina) < page_size:
            return filas
        offset += page_size
