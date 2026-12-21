"""
Re-escanea boletines YA procesados contra la cartera actual de marcas_vigiladas.
Útil para cuando agregás una marca nueva a vigilar y querés chequearla contra
el historial ya descargado, sin esperar al próximo boletín.

No vuelve a tocar boletines_procesados (evita duplicar ese registro).
"""
import os
import subprocess

import requests

from http_utils import sesion_con_reintentos, descargar_pdf_inpi, paginar

from parse_boletin import parse_boletin
from matcher import buscar_coincidencias
from extract_logos import extraer_logos

SUPABASE_URL = os.environ["SUPABASE_URL"].rstrip("/")
SUPABASE_KEY = os.environ["SUPABASE_SERVICE_ROLE_KEY"]
HEADERS = {"apikey": SUPABASE_KEY, "Authorization": f"Bearer {SUPABASE_KEY}", "Content-Type": "application/json"}


_session = sesion_con_reintentos()


def supabase_get(tabla, params=""):
    def pagina(limit, offset):
        sep = "&" if params else ""
        r = _session.get(f"{SUPABASE_URL}/rest/v1/{tabla}?{params}{sep}limit={limit}&offset={offset}",
                         headers=HEADERS, timeout=30)
        r.raise_for_status()
        return r.json()
    return paginar(pagina)


def supabase_upsert_alertas(rows):
    # Upsert por la misma clave que el cron: re-escanear no duplica alertas.
    if not rows:
        return
    headers = {**HEADERS, "Prefer": "resolution=merge-duplicates"}
    r = requests.post(
        f"{SUPABASE_URL}/rest/v1/alertas?on_conflict=marca_vigilada_id,acta_nueva,boletin_numero",
        headers=headers, json=rows, timeout=60)
    r.raise_for_status()


def main():
    procesados = supabase_get("boletines_procesados", "select=numero_boletin,tipo&tipo=eq.MARCAS NUEVAS")
    cartera = supabase_get("marcas_vigiladas", "select=id,nombre,clase,cliente,tipo,logo_phash,logo_dhash,logo_whash")
    cartera = [{"id": m["id"], "nombre": m["nombre"], "clase": m["clase"],
                "cliente": m.get("cliente", ""), "tipo": m.get("tipo", "D"),
                "logo_phash": m.get("logo_phash"), "logo_dhash": m.get("logo_dhash"),
                "logo_whash": m.get("logo_whash")} for m in cartera]

    total_alertas = 0
    for p in procesados:
        numero = p["numero_boletin"]
        url = f"https://portaltramites.inpi.gob.ar/Uploads/Boletines/{numero}_3_.pdf"
        pdf_path, txt_path = f"/tmp/{numero}.pdf", f"/tmp/{numero}.txt"
        try:
            with open(pdf_path, "wb") as f:
                f.write(descargar_pdf_inpi(_session, url))
            subprocess.run(["pdftotext", "-layout", pdf_path, txt_path],
                           timeout=60, check=True)
            actas = parse_boletin(txt_path)
            logos = extraer_logos(pdf_path)
            for acta in actas:
                if acta["acta"] in logos:
                    acta["logo_phash"] = logos[acta["acta"]]["phash"]
                    acta["logo_dhash"] = logos[acta["acta"]]["dhash"]
                    if logos[acta["acta"]].get("whash"):
                        acta["logo_whash"] = logos[acta["acta"]]["whash"]

            alertas = buscar_coincidencias(cartera, actas, umbral=0.60, umbral_logo=0.75)
            rows = [{
                "marca_vigilada_id": al["marca_vigilada_id"],
                "tipo_match": al["tipo_match"], "acta_nueva": al["acta_nueva"],
                "denominacion_nueva": al["denominacion_nueva"], "clase": al["clase"],
                "titular_nuevo": al["titular_nuevo"], "boletin_numero": numero,
                "similitud_ortografica": al["similitud"]["ortografica"],
                "similitud_fonetica": al["similitud"]["fonetica"],
                "similitud_logo": al["similitud"]["score"] if al["tipo_match"] == "logo" else None,
                "similitud_score": al["similitud"]["score"],
                "requiere_oposicion": al["requiere_atencion"],
                "borrador_oposicion": al["borrador_oposicion"],
            } for al in alertas]
            supabase_upsert_alertas(rows)
            total_alertas += len(rows)
            print(f"boletin {numero}: {len(actas)} actas, {len(rows)} alertas")
        except Exception as e:
            print(f"boletin {numero}: ERROR {e}")

    print(f"TOTAL: {total_alertas} alertas")


if __name__ == "__main__":
    main()
