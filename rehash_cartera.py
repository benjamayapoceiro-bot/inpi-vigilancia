"""Recalcula los hashes de logos de la cartera con el pipeline nuevo.

Necesario una vez tras el cambio de normalización: los hashes guardados
con el pipeline viejo (sin componer alfa ni recortar borde) no son
comparables con los hashes nuevos del boletín.

Uso:
  python rehash_cartera.py           # dry-run, solo cuenta
  python rehash_cartera.py --apply   # escribe logo_phash/dhash/whash

Descarga cada logo desde logo_url con service_role. No se ejecuta solo:
requiere aprobación humana porque toca datos de producción.
"""
import os
import sys

import requests

from http_utils import sesion_con_reintentos, paginar
from logo_utils import procesar_logo_bytes

SUPABASE_URL = os.environ["SUPABASE_URL"].rstrip("/")
SUPABASE_KEY = os.environ["SUPABASE_SERVICE_ROLE_KEY"]
HEADERS = {"apikey": SUPABASE_KEY, "Authorization": f"Bearer {SUPABASE_KEY}",
           "Content-Type": "application/json"}


def main():
    aplicar = "--apply" in sys.argv
    session = sesion_con_reintentos()

    def pagina(limit, offset):
        r = session.get(
            f"{SUPABASE_URL}/rest/v1/marcas_vigiladas"
            f"?select=id,nombre,logo_url&logo_url=not.is.null&limit={limit}&offset={offset}",
            headers=HEADERS, timeout=30)
        r.raise_for_status()
        return r.json()

    marcas = paginar(pagina)
    print(f"{len(marcas)} marcas con logo_url; modo={'APPLY' if aplicar else 'dry-run'}")
    ok = fallos = 0
    for m in marcas:
        try:
            r = session.get(m["logo_url"], headers=HEADERS, timeout=30)
            r.raise_for_status()
            datos = procesar_logo_bytes(r.content)
            if aplicar:
                patch = requests.patch(
                    f"{SUPABASE_URL}/rest/v1/marcas_vigiladas?id=eq.{m['id']}",
                    headers=HEADERS,
                    json={"logo_phash": datos["phash"], "logo_dhash": datos["dhash"],
                          "logo_whash": datos["whash"]},
                    timeout=30)
                patch.raise_for_status()
            ok += 1
        except Exception as e:
            fallos += 1
            print(f"  fallo {m.get('nombre')}: {e}")
    print(f"OK {ok}, fallos {fallos}")


if __name__ == "__main__":
    main()
