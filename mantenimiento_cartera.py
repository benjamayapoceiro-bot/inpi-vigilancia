"""
Se corre como parte del cron semanal:
1. Toma marcas_vigiladas con logo_pendiente (subido desde el dashboard),
   calcula su pHash con el mismo algoritmo que usa el resto del sistema,
   lo guarda en logo_phash y borra el pendiente.
2. Revisa fecha_vencimiento de todas las marcas y genera un aviso si
   faltan 90 días o menos (y todavía no se avisó).
"""
import base64
from datetime import date, timedelta

from logo_utils import procesar_logo_bytes

MAX_LOGO_BYTES = 5 * 1024 * 1024


def procesar_logos_pendientes(supabase_get, supabase_patch, supabase_insert, supabase_storage_upload=None):
    marcas = supabase_get(
        "marcas_vigiladas", "select=id,logo_pendiente&logo_pendiente=not.is.null"
    )
    for m in marcas:
        try:
            crudo = str(m["logo_pendiente"])
            if crudo.startswith("data:") and "," in crudo:
                crudo = crudo.split(",", 1)[1]
            img_bytes = base64.b64decode(crudo, validate=True)
            if len(img_bytes) > MAX_LOGO_BYTES:
                raise ValueError("logo_pendiente supera 5 MB")
            # Mismo pipeline de normalización que los logos del boletín:
            # alfa sobre blanco, recorte de borde, inversión si fondo oscuro.
            datos = procesar_logo_bytes(img_bytes)
            logo_url = None
            if supabase_storage_upload:
                try:
                    logo_url = supabase_storage_upload(f"logos/{m['id']}.png", datos["png"], "image/png")
                except Exception as e:
                    print(f"no se pudo subir logo de {m['id']}: {e}")
            patch_data = {"logo_phash": datos["phash"], "logo_dhash": datos["dhash"],
                          "logo_whash": datos["whash"], "logo_pendiente": None}
            if logo_url:
                patch_data["logo_url"] = logo_url
            supabase_patch("marcas_vigiladas", m["id"], patch_data)
        except Exception as e:
            print(f"no se pudo procesar logo de {m['id']}: {e}")


def generar_avisos_vencimiento(supabase_get, supabase_insert):
    hoy = date.today()
    limite = hoy + timedelta(days=90)
    marcas = supabase_get(
        "marcas_vigiladas",
        f"select=id,nombre,fecha_vencimiento&fecha_vencimiento=lte.{limite.isoformat()}"
        f"&fecha_vencimiento=not.is.null",
    )
    # Dedup por (marca, fecha) y no solo por marca: si el usuario actualiza
    # el vencimiento (ej. renovación), la fecha nueva es un caso distinto y
    # amerita un aviso propio, aunque esa marca ya haya sido avisada antes.
    ya_avisadas = {
        (a["marca_vigilada_id"], a["fecha_vencimiento"])
        for a in supabase_get("avisos_vencimiento", "select=marca_vigilada_id,fecha_vencimiento")
    }
    nuevos = []
    for m in marcas:
        if (m["id"], m["fecha_vencimiento"]) in ya_avisadas:
            continue
        venc = date.fromisoformat(m["fecha_vencimiento"])
        dias = (venc - hoy).days
        nuevos.append({
            "marca_vigilada_id": m["id"],
            "fecha_vencimiento": m["fecha_vencimiento"],
            "dias_restantes": dias,
        })
    supabase_insert("avisos_vencimiento", nuevos)
    return nuevos
