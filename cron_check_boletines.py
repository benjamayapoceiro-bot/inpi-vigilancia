"""
Cron diario — correr con GitHub Actions.

Flujo:
1. Lee https://portaltramites.inpi.gob.ar/Boletines?Tipo_Item=3
2. Filtra boletines "MARCAS NUEVAS" no procesados (chequea contra Supabase)
3. Descarga y parsea cada PDF nuevo (texto + logos)
4. Corre el matcher contra la cartera de marcas_vigiladas en Supabase
5. Inserta alertas y marca el boletín como procesado

Variables de entorno necesarias:
  SUPABASE_URL, SUPABASE_SERVICE_ROLE_KEY

Cualquier error, incluso de import o de variables de entorno faltantes,
se reporta a la tabla debug_logs de Supabase (si es posible) para poder
diagnosticar sin depender de los logs de GitHub Actions.
"""
import os
import sys
import time
import traceback
import requests

from http_utils import paginar

SUPABASE_URL = (os.environ.get("SUPABASE_URL") or "").rstrip("/")
SUPABASE_KEY = os.environ.get("SUPABASE_SERVICE_ROLE_KEY") or ""
HEADERS = {
    "apikey": SUPABASE_KEY,
    "Authorization": f"Bearer {SUPABASE_KEY}",
    "Content-Type": "application/json",
}


def reportar_a_supabase(mensaje: str):
    """Best-effort: si esto también falla, no rompe nada más."""
    try:
        if not SUPABASE_URL or not SUPABASE_KEY:
            print("No hay SUPABASE_URL/KEY seteados, no puedo reportar a debug_logs")
            return
        requests.post(
            f"{SUPABASE_URL}/rest/v1/debug_logs",
            headers=HEADERS,
            json=[{"mensaje": mensaje[:4000]}],
            timeout=15,
        )
    except Exception as e:
        print("no se pudo reportar a debug_logs:", e)


def escribir_heartbeat(estado: str, detalle: str = ""):
    """Heartbeat con timestamp para artifact de Actions / diagnóstico.
    Antes el único rastro era un log commiteado sin fecha, idéntico entre
    corridas normales: imposible saber si la vigilancia corrió ayer."""
    import json
    from datetime import datetime, timezone
    path = os.environ.get("HEARTBEAT_PATH", "debug/heartbeat.json")
    try:
        os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
        with open(path, "w", encoding="utf-8") as f:
            json.dump({
                "estado": estado,
                "detalle": detalle[:1000],
                "timestamp_utc": datetime.now(timezone.utc).isoformat(),
            }, f, ensure_ascii=False, indent=2)
    except Exception as e:
        print("no se pudo escribir heartbeat:", e)


def subir_logos_de_alertas(alertas, actas, logos, numero_boletin, upload):
    """Sube a Storage SOLO los logos de actas que generaron alerta.

    Regla de Timmy (2026-12-31): comparar todos los logos en memoria y
    guardar únicamente los similares a una marca de cartera/estudio. Subir
    cada acta del boletín llenó Supabase (2,07 GB). Deja la URL en
    acta["logo_url_acta"] para que la fila de alertas la tome como siempre.
    Devuelve cuántos logos se subieron.
    """
    actas_con_alerta = {al.get("acta_nueva") for al in alertas}
    subidos = 0
    for acta in actas:
        if acta.get("acta") not in actas_con_alerta:
            continue
        png = (logos.get(acta["acta"]) or {}).get("png")
        if not png:
            continue
        try:
            url_acta = upload(
                f"actas/{numero_boletin}/{acta['acta']}.png", png, "image/png"
            )
        except Exception as e:
            print(f"logo acta {acta['acta']} no se pudo subir: {e}")
            continue
        if url_acta:
            acta["logo_url_acta"] = url_acta
            subidos += 1
    return subidos


def _path_storage_desde_url(url):
    """Extrae el path dentro del bucket logos-marcas desde la URL guardada."""
    marcador = "/object/logos-marcas/"
    if not url or marcador not in url:
        return None
    return url.split(marcador, 1)[1].split("?", 1)[0] or None


def limpiar_logos_alertas_vencidos(get_alertas, borrar_objetos, limpiar_url,
                                   ahora=None, dias=7, log=print):
    """Borra logos de alertas guardados hace más de `dias` días (regla: 7).

    La alerta conserva enlace_inpi para ver el logo en la fuente. Nunca toca
    logos de cartera (logos/{id}.png): solo paths actas/. Si el mismo logo
    está referenciado por varias alertas, se borra recién cuando TODAS
    superaron la retención. Tolerante a fallos: ante cualquier error loguea
    y devuelve 0 sin romper la corrida.
    """
    from datetime import datetime, timedelta, timezone

    ahora = ahora or datetime.now(timezone.utc)
    corte = ahora - timedelta(days=dias)
    try:
        filas = get_alertas() or []
    except Exception as e:
        log(f"retención logos: no se pudieron leer alertas, se saltea: {e}")
        return 0

    por_path = {}
    for fila in filas:
        path = _path_storage_desde_url(fila.get("logo_url_acta"))
        if not path or not path.startswith("actas/"):
            continue  # cartera (logos/) y URLs ajenas: jamás se tocan
        try:
            creada = datetime.fromisoformat(
                str(fila.get("created_at") or "").replace("Z", "+00:00"))
        except ValueError:
            continue
        if creada.tzinfo is None:
            creada = creada.replace(tzinfo=timezone.utc)
        por_path.setdefault(path, []).append((fila, creada))

    vencidos = {
        path: entradas for path, entradas in por_path.items()
        if all(creada < corte for _, creada in entradas)
    }
    if not vencidos:
        return 0
    try:
        borrar_objetos(sorted(vencidos))
    except Exception as e:
        log(f"retención logos: falló el borrado en Storage, se reintenta "
            f"la próxima corrida: {e}")
        return 0
    for entradas in vencidos.values():
        for fila, _ in entradas:
            try:
                limpiar_url(fila["id"])
            except Exception as e:
                log(f"retención logos: no se pudo limpiar logo_url_acta "
                    f"de la alerta {fila.get('id')}: {e}")
    log(f"retención logos: {len(vencidos)} logo(s) de alertas de más de "
        f"{dias} días borrados de Storage")
    return len(vencidos)


def cargar_ledger_ya_enviadas(get_pagina):
    """Claves del ledger anti-duplicados, paginando hasta agotar.

    get_pagina(limit, offset) -> filas de notificaciones_enviadas.
    Sin paginar, al superar ~1000 registros PostgREST cortaría la
    lectura y volverían los emails duplicados que el ledger evita.
    """
    filas = paginar(get_pagina)
    return {(f["alerta_key"], f["destinatario_hash"], f["tipo"]) for f in filas}


def run():
    import re
    import subprocess
    from datetime import datetime, timedelta, timezone

    from parse_boletin import parse_boletin
    from matcher import buscar_coincidencias
    from extract_logos import extraer_logos
    from mantenimiento_cartera import procesar_logos_pendientes, generar_avisos_vencimiento
    from notificar_email import enviar_resumen, repartir_por_estudio, es_email_real
    from consultar_notificaciones_inpi import consultar_oposiciones_nuevas
    from http_utils import sesion_con_reintentos, descargar_pdf_inpi
    from plazos import fecha_limite_oposicion
    import hashlib

    session = sesion_con_reintentos()

    INPI_LISTADO = "https://portaltramites.inpi.gob.ar/Boletines?Tipo_Item=3"

    if not SUPABASE_URL or not SUPABASE_KEY:
        raise RuntimeError(
            f"Faltan variables de entorno. SUPABASE_URL presente: {bool(SUPABASE_URL)}, "
            f"SUPABASE_SERVICE_ROLE_KEY presente: {bool(SUPABASE_KEY)}"
        )

    def supabase_get_pagina(tabla, params, limit, offset):
        sep = "&" if params else ""
        r = session.get(
            f"{SUPABASE_URL}/rest/v1/{tabla}?{params}{sep}limit={limit}&offset={offset}",
            headers=HEADERS, timeout=30,
        )
        r.raise_for_status()
        return r.json()

    def supabase_get(tabla, params=""):
        # Paginado siempre: PostgREST corta en ~1000 filas y una cartera
        # grande se procesaba incompleta sin error visible.
        return paginar(lambda limit, offset: supabase_get_pagina(tabla, params, limit, offset))

    def supabase_rpc(nombre, payload=None):
        r = requests.post(
            f"{SUPABASE_URL}/rest/v1/rpc/{nombre}",
            headers=HEADERS,
            json=payload or {},
            timeout=30,
        )
        r.raise_for_status()
        return r.json()

    def supabase_upsert(tabla, rows, on_conflict):
        if not rows:
            return
        headers = {**HEADERS, "Prefer": "resolution=merge-duplicates,return=representation"}
        r = requests.post(
            f"{SUPABASE_URL}/rest/v1/{tabla}?on_conflict={on_conflict}",
            headers=headers, json=rows, timeout=60,
        )
        try:
            r.raise_for_status()
        except Exception:
            cuerpo = ""
            try:
                cuerpo = (r.text or "")[:2000]
            except Exception:
                pass
            raise RuntimeError(f"upsert {tabla} falló ({r.status_code}): {cuerpo}")
        return r.json()

    def supabase_insert(tabla, rows):
        if not rows:
            return
        r = requests.post(f"{SUPABASE_URL}/rest/v1/{tabla}", headers=HEADERS, json=rows, timeout=30)
        r.raise_for_status()

    def supabase_patch(tabla, id_, campos):
        r = requests.patch(f"{SUPABASE_URL}/rest/v1/{tabla}?id=eq.{id_}", headers=HEADERS, json=campos, timeout=30)
        r.raise_for_status()

    def supabase_patch_boletin(numero, campos):
        r = requests.patch(
            f"{SUPABASE_URL}/rest/v1/boletines_procesados?numero_boletin=eq.{numero}",
            headers={**HEADERS, "Prefer": "return=representation"}, json=campos, timeout=30,
        )
        r.raise_for_status()
        if not r.json():
            raise RuntimeError(f"No se pudo actualizar el estado del boletín {numero}")

    # Mantenimiento de cartera: procesa logos subidos desde el dashboard y
    # genera avisos de vencimiento — se hace en cada corrida, haya o no boletines nuevos.
    def supabase_storage_upload(path, img_bytes, content_type="image/png"):
        """Sube bytes al bucket logos-marcas vía Storage REST con service_role.
        Reintenta 3 veces con backoff (el 520 de Storage es transitorio).
        Devuelve la URL del objeto o None si falla (no rompe el cron)."""
        import time as _time
        # Asegurar bucket (idempotente, ignora si ya existe)
        try:
            requests.post(
                f"{SUPABASE_URL}/storage/v1/bucket",
                headers={**HEADERS, "Content-Type": "application/json"},
                json={"id": "logos-marcas", "name": "logos-marcas", "public": False},
                timeout=15,
            )
        except Exception:
            pass
        ultimo_error = None
        for intento in range(3):
            try:
                r = requests.post(
                    f"{SUPABASE_URL}/storage/v1/object/logos-marcas/{path}",
                    headers={**HEADERS, "Content-Type": content_type, "x-upsert": "true"},
                    data=img_bytes,
                    timeout=30,
                )
                r.raise_for_status()
                return f"{SUPABASE_URL}/storage/v1/object/logos-marcas/{path}"
            except Exception as e:
                ultimo_error = e
                cuerpo = ""
                try:
                    cuerpo = (r.text or "")[:200]
                except Exception:
                    pass
                print(f"storage upload intento {intento + 1}/3 falló para {path}: {e} {cuerpo}")
                _time.sleep(2 * (intento + 1))
        print(f"storage upload falló para {path} tras 3 intentos: {ultimo_error}")
        return None

    def supabase_storage_delete(paths):
        """Borra objetos del bucket logos-marcas vía Storage API (en tandas)."""
        for i in range(0, len(paths), 100):
            r = requests.delete(
                f"{SUPABASE_URL}/storage/v1/object/logos-marcas",
                headers=HEADERS, json={"prefixes": paths[i:i + 100]}, timeout=30,
            )
            r.raise_for_status()

    # Retención: los logos de alertas viven 7 días y se borran solos (la
    # alerta conserva enlace_inpi). Best-effort: nunca rompe la corrida.
    try:
        limpiar_logos_alertas_vencidos(
            lambda: supabase_get(
                "alertas",
                "select=id,logo_url_acta,created_at&logo_url_acta=not.is.null",
            ),
            supabase_storage_delete,
            lambda alerta_id: supabase_patch(
                "alertas", alerta_id, {"logo_url_acta": None}),
            log=reportar_a_supabase,
        )
    except Exception as e:
        print(f"retención logos: error inesperado, se sigue igual: {e}")

    procesar_logos_pendientes(
        supabase_get, supabase_patch, supabase_insert, supabase_storage_upload,
    )
    avisos_venc = generar_avisos_vencimiento(
        supabase_get, supabase_insert,
    )

    def listar_boletines_marcas_nuevas():
        r = session.get(INPI_LISTADO, timeout=30)
        r.raise_for_status()
        html = r.text
        filas = re.findall(
            r'(\d{4,5})\s*</td>\s*<td[^>]*>\s*Boletines\s*</td>\s*<td[^>]*>\s*Marcas\s*</td>\s*'
            r'<td[^>]*>\s*([\d/]+)[^<]*</td>\s*<td[^>]*>.*?href="([^"]+\.pdf)".*?</td>\s*'
            r'<td[^>]*>\s*MARCAS NUEVAS',
            html, re.DOTALL | re.IGNORECASE,
        )
        return [{"numero": n, "fecha": f, "url": u if u.startswith("http") else f"https://portaltramites.inpi.gob.ar{u}"}
                for n, f, u in filas]

    ya_procesados = {
        b["numero_boletin"] for b in supabase_get(
            "boletines_procesados", "select=numero_boletin&estado=eq.completo"
        )
    }

    boletines = listar_boletines_marcas_nuevas()
    reportar_a_supabase(f"Listado INPI: {len(boletines)} boletines encontrados en la página")

    nuevos = [b for b in boletines if b["numero"] not in ya_procesados]
    nuevos = sorted(nuevos, key=lambda b: b["numero"])
    reportar_a_supabase(f"Pendientes o reintentables: {len(nuevos)} boletines")

    cartera = supabase_get("marcas_vigiladas", "select=id,nombre,clase,cliente,tipo,logo_phash,logo_dhash,logo_whash,logo_url,numero_acta,estudio_id,estado")
    cartera = [{"id": m["id"], "nombre": m["nombre"], "clase": m["clase"],
                "cliente": m.get("cliente", ""), "tipo": m.get("tipo", "D"),
                "logo_phash": m.get("logo_phash"), "logo_dhash": m.get("logo_dhash"),
                "logo_whash": m.get("logo_whash"),
                "estado": m.get("estado"),
                "logo_url": m.get("logo_url"),
                "numero_acta": m.get("numero_acta"),
                "estudio_id": m.get("estudio_id")} for m in cartera]
    logo_por_marca = {m["id"]: m.get("logo_url") for m in cartera}
    estudio_por_marca = {m["id"]: m.get("estudio_id") for m in cartera if m.get("estudio_id")}
    nombre_por_marca = {m["id"]: m.get("nombre") for m in cartera}
    for v in (avisos_venc or []):
        v["nombre_marca"] = nombre_por_marca.get(v.get("marca_vigilada_id"), "Marca")

    # Emails por estudio: email_contacto primero, fallback a perfiles con mail real.
    # El estudio no configura nada: demo-signup y admin-create-user ya guardan el mail.
    info_estudios = {}
    try:
        for e in supabase_get("estudios", "select=id,nombre,email_contacto"):
            info_estudios[e["id"]] = {"nombre": e.get("nombre") or "estudio",
                                      "email": e.get("email_contacto")}
        sin_mail = [eid for eid, i in info_estudios.items() if not es_email_real(i.get("email"))]
        if sin_mail:
            for p in supabase_get("perfiles", "select=email,estudio_id"):
                eid = p.get("estudio_id")
                if eid in sin_mail and es_email_real(p.get("email")):
                    info_estudios[eid]["email"] = p["email"]
                    sin_mail.remove(eid)
                if not sin_mail:
                    break
    except Exception as e:
        reportar_a_supabase(f"WARN no se pudieron cargar emails de estudios: {e}")

    # Ledger anti-duplicados de notificaciones. Si la tabla todavía no
    # existe (migración sin aplicar), se degrada al comportamiento anterior
    # con un WARN, sin romper el cron.
    def clave_alerta(a):
        return "|".join(str(a.get(k) or "") for k in
                        ("marca_vigilada_id", "acta_nueva", "boletin_numero", "tipo_match"))

    def hash_destinatario(email):
        return hashlib.sha256(str(email).strip().lower().encode()).hexdigest()

    _ledger_cache = {}

    def ledger_ya_enviadas():
        if "set" in _ledger_cache:
            return _ledger_cache["set"]
        try:
            # Paginado explícito con orden estable por id: sin order,
            # offset puede saltear o repetir filas entre páginas.
            resultado = cargar_ledger_ya_enviadas(
                lambda limit, offset: supabase_get_pagina(
                    "notificaciones_enviadas",
                    "select=alerta_key,destinatario_hash,tipo&order=id.asc",
                    limit, offset,
                )
            )
        except Exception as e:
            reportar_a_supabase(f"WARN ledger de notificaciones no disponible: {e}")
            resultado = set()
        _ledger_cache["set"] = resultado
        return resultado

    def ledger_registrar(alertas, email, tipo):
        if not alertas or not email:
            return
        filas = [{
            "alerta_key": clave_alerta(a),
            "destinatario_hash": hash_destinatario(email),
            "canal": "email",
            "tipo": tipo,
        } for a in alertas]
        try:
            supabase_upsert("notificaciones_enviadas", filas,
                            "alerta_key,destinatario_hash,canal,tipo")
            ledger_ya_enviadas().update(
                (f["alerta_key"], f["destinatario_hash"], f["tipo"]) for f in filas)
        except Exception as e:
            reportar_a_supabase(f"WARN no se pudo registrar ledger: {e}")

    def agrupar_para_estudios(alertas_fuertes, avisos_venc):
        grupos = {}
        def anotar(estudio_id, alerta=None, venc=None):
            info = info_estudios.get(estudio_id or "")
            if not info or not es_email_real(info.get("email")):
                return
            g = grupos.setdefault(info["email"], {"nombre": info["nombre"], "alertas": [], "vencimientos": []})
            if alerta is not None:
                ya = ledger_ya_enviadas()
                if (clave_alerta(alerta), hash_destinatario(info["email"]), "estudio") in ya:
                    return
                g["alertas"].append(alerta)
            if venc is not None:
                g["vencimientos"].append(venc)
        for a in (alertas_fuertes or []):
            anotar(estudio_por_marca.get(a.get("marca_vigilada_id")), alerta=a)
        for v in (avisos_venc or []):
            anotar(estudio_por_marca.get(v.get("marca_vigilada_id")), venc=v)
        return grupos

    def notificar_todo(alertas_fuertes, avisos_venc, contexto=None):
        """Admin recibe resumen global + cada estudio lo suyo. Best-effort.
        Incluye también alertas recientes no revisadas para cubrir detecciones
        guardadas en una corrida anterior cuyo filtro de correo las hubiera omitido."""
        alertas_para_enviar = list(alertas_fuertes or [])
        try:
            desde = (datetime.now(timezone.utc) - timedelta(days=7)).strftime("%Y-%m-%dT%H:%M:%SZ")
            recientes = supabase_get(
                "alertas",
                f"select=*,marcas_vigiladas(nombre,cliente)&created_at=gte.{desde}&revisada=eq.false&order=created_at.desc"
            )
            claves = {
                (str(a.get("marca_vigilada_id")), str(a.get("acta_nueva")), str(a.get("boletin_numero")))
                for a in alertas_para_enviar
            }
            ya_admin = ledger_ya_enviadas()
            admin_email = os.environ.get("GMAIL_ADDRESS") or ""
            for a in recientes or []:
                clave = (str(a.get("marca_vigilada_id")), str(a.get("acta_nueva")), str(a.get("boletin_numero")))
                if clave in claves:
                    continue
                if admin_email and (clave_alerta(a), hash_destinatario(admin_email), "admin") in ya_admin:
                    continue
                marca = a.get("marcas_vigiladas") or {}
                a["marca_vigilada"] = marca.get("nombre") or "Marca vigilada"
                a["cliente"] = marca.get("cliente") or ""
                a["similitud"] = {
                    "score": float(a.get("similitud_score") or 0),
                    "ortografica": float(a.get("similitud_ortografica") or 0),
                    "fonetica": float(a.get("similitud_fonetica") or 0),
                }
                alertas_para_enviar.append(a)
                claves.add(clave)
            if recientes:
                reportar_a_supabase(f"Alertas recientes no revisadas incorporadas al correo: {len(recientes)}")
        except Exception as e:
            reportar_a_supabase(f"WARN no se pudieron recuperar alertas recientes para correo: {e}")

        grupos = agrupar_para_estudios(alertas_para_enviar, avisos_venc)
        if grupos:
            try:
                n = repartir_por_estudio(
                    grupos, contexto=contexto,
                    on_enviado=lambda email, g: ledger_registrar(g.get("alertas"), email, "estudio"),
                )
                reportar_a_supabase(f"Mails por estudio enviados: {n}/{len(grupos)}")
            except Exception as e:
                reportar_a_supabase(f"WARN reparto por estudio falló: {e}")
        try:
            if enviar_resumen(alertas_para_enviar, avisos_venc, contexto=contexto):
                ledger_registrar(alertas_para_enviar, os.environ.get("GMAIL_ADDRESS"), "admin")
        except Exception as e:
            reportar_a_supabase(f"WARN resumen admin falló (se reintentará próxima corrida): {e}")

    todas_las_alertas_fuertes = []
    
    # ── CHECK RESOLUCIONES (cambios de estado) — el INPI no avisa cuando te conceden
    resoluciones = []
    for m in cartera:
        if not m.get("numero_acta"):
            continue
        try:
            # Grilla puntual con acta trae Estado, Fecha_Vencimiento, etc.
            gr = requests.post("https://portaltramites.inpi.gob.ar/MarcasConsultas/GrillaMarcasPuntual",
                               data={"search":"","sort":"","order":"asc","offset":0,"limit":10,"acta":m["numero_acta"]},
                               timeout=20)
            gr.raise_for_status()
            j = gr.json()
            row = (j.get("rows") or [None])[0]
            if not row:
                continue
            estado_nuevo = (row.get("Estado") or "").strip()
            # Normalizar códigos del portal. La consulta se ejecuta para TODA
            # la cartera con acta, no sólo para marcas con alertas previas.
            mapa = {"C":"Concedida","R":"Registrada","T":"En trámite","D":"Denegada","V":"Vencida","A":"Abandonada","O":"En oposición","P":"Publicada","S":"Solicitada"}
            estado_norm = mapa.get(estado_nuevo.upper(), estado_nuevo) or None
            estado_viejo = (m.get("estado") or "").strip()
            if estado_norm and estado_norm.casefold() != estado_viejo.casefold():
                fecha_venc = row.get("Fecha_Vencimiento")
                patch = {"estado": estado_norm}
                if fecha_venc:
                    try:
                        patch["fecha_vencimiento"] = datetime.fromtimestamp(
                            int(re.sub(r"\\D", "", str(fecha_venc))) / 1000,
                            tz=timezone.utc
                        ).date().isoformat()
                    except (ValueError, TypeError, OSError):
                        pass
                try:
                    supabase_patch("marcas_vigiladas", m["id"], patch)
                    m["estado"] = estado_norm
                except Exception as e:
                    reportar_a_supabase(f"No se pudo actualizar estado de {m['id']} {m.get('nombre')}: {e}")
                # El mail usa estos campos para identificar correctamente la
                # marca del estudio y describir el cambio de estado.
                resoluciones.append({
                    "marca_vigilada_id": m["id"],
                    "marca_vigilada": m.get("nombre") or row.get("Denominacion") or "Marca vigilada",
                    "cliente": m.get("cliente") or "",
                    "tipo_match": "resolucion",
                    "acta_nueva": m["numero_acta"],
                    "denominacion_nueva": row.get("Denominacion") or m.get("nombre"),
                    "clase": m["clase"],
                    "clase_acta": m["clase"],
                    "relacion_clases": "misma",
                    "titular_nuevo": row.get("Titulares") or "",
                    "boletin_numero": "0",
                    "similitud_ortografica": 1.0,
                    "similitud_fonetica": 1.0,
                    "similitud_score": 1.0,
                    "score_ajustado": 1.0,
                    "nivel_riesgo": "informativo",
                    "requiere_oposicion": False,
                    "borrador_oposicion": None,
                    "fecha_publicacion": datetime.now(timezone.utc).date().isoformat(),
                    "fecha_limite_oposicion": None,
                    "enlace_inpi": f"https://portaltramites.inpi.gob.ar/MarcasConsultas/Resultado?acta={m['numero_acta']}",
                    "evidencia": [{
                        "metodo":"resolucion",
                        "estado_nuevo":estado_norm,
                        "estado_viejo":estado_viejo or "Sin estado previo",
                        "numero_resolucion": str(row.get("Numero_Resolucion") or ""),
                    }],
                })
                reportar_a_supabase(f"Resolución detectada: {m.get('nombre')} ({m['numero_acta']}) {estado_viejo or 'sin estado'} → {estado_norm}")
        except Exception as e:
            reportar_a_supabase(f"Error chequeando resolución de {m.get('id')}: {e}")
            continue
    if resoluciones:
        # Las resoluciones usan boletin_numero=0, cuya fila padre satisface
        # la FK de alertas. Se asegura aunque no haya oposiciones recibidas.
        try:
            supabase_upsert("boletines_procesados", [{
                "numero_boletin": "0",
                "tipo": "SISTEMA",
                "estado": "completo",
                "actas_encontradas": 0,
                "ultimo_error": None,
            }], "numero_boletin")
        except Exception as e:
            reportar_a_supabase(f"WARN no se pudo asegurar boletín SISTEMA 0 para resoluciones: {e}")
        # El mail es el camino crítico: se agregan ANTES de persistir para
        # que un fallo de upsert no las borre del resumen (CRON-04).
        todas_las_alertas_fuertes.extend(resoluciones)
        try:
            supabase_upsert("alertas", resoluciones, "marca_vigilada_id,acta_nueva,boletin_numero")
            reportar_a_supabase(f"Resoluciones guardadas: {len(resoluciones)}")
        except Exception as e:
            reportar_a_supabase(f"Error guardando resoluciones (igual van en el mail): {e}")

    # ── CHECK OPOSICIONES RECIBIDAS (API SOAP) ──
    try:
        credenciales_por_estudio = supabase_rpc("cron_listar_credenciales_inpi")
        reportar_a_supabase(
            f"Credenciales INPI disponibles para consulta: {len(credenciales_por_estudio or [])} estudio(s)."
        )
    except Exception as e:
        credenciales_por_estudio = []
        reportar_a_supabase(
            f"ERROR recuperando credenciales INPI cifradas desde Vault: {type(e).__name__}: {str(e)[:400]}"
        )

    oposiciones = consultar_oposiciones_nuevas(
        cartera, credenciales_por_estudio or [], dias_atras=7,
        reportar=lambda msg: reportar_a_supabase(msg),
    )
    if oposiciones:
        # boletin_numero "0" es fila fantasma SISTEMA: la FK de alertas exige
        # padre en boletines_procesados, se asegura idempotente (CRON-03).
        try:
            supabase_upsert("boletines_procesados", [{
                "numero_boletin": "0",
                "tipo": "SISTEMA",
                "estado": "completo",
                "actas_encontradas": 0,
                "ultimo_error": None,
            }], "numero_boletin")
        except Exception as e:
            reportar_a_supabase(f"WARN no se pudo asegurar boletín SISTEMA 0: {e}")
        for op in oposiciones:
            op["boletin_numero"] = "0"
            op["fecha_publicacion"] = datetime.now(timezone.utc).date().isoformat()
            op["nivel_riesgo"] = "alto"
            op["similitud_score"] = 1.0
            op["enlace_inpi"] = f"https://portaltramites.inpi.gob.ar/MarcasConsultas/Resultado?acta={op.get('acta_nueva')}"

        todas_las_alertas_fuertes.extend(oposiciones)
        try:
            # Usar acta_nueva como clave única secundaria
            supabase_upsert("alertas", oposiciones, "marca_vigilada_id,acta_nueva,boletin_numero")
            reportar_a_supabase(f"Oposiciones recibidas y guardadas: {len(oposiciones)}")
        except Exception as e:
            reportar_a_supabase(f"Error guardando oposiciones (igual van en el mail): {e}")

    if not nuevos:
        notificar_todo(todas_las_alertas_fuertes, avisos_venc,
                       contexto="Sin boletines nuevos esta semana. Cartera al día.")
        reportar_a_supabase("OK: corrida completa, sin boletines nuevos")
        escribir_heartbeat("ok", "sin boletines nuevos")
        return
    inicio = time.time()
    PRESUPUESTO_SEGUNDOS = 20 * 60  # deja margen dentro del límite de GitHub Actions
    procesados_esta_corrida = 0

    for b in nuevos:
        if time.time() - inicio > PRESUPUESTO_SEGUNDOS:
            reportar_a_supabase(
                f"Presupuesto de tiempo agotado: {procesados_esta_corrida}/{len(nuevos)} procesados esta corrida, "
                f"el resto sigue en la próxima."
            )
            break

        try:
            fecha_publicacion = datetime.strptime(b["fecha"], "%d/%m/%Y").date()
            # Queda pendiente hasta que las alertas se hayan persistido correctamente.
            supabase_upsert("boletines_procesados", [{
                "numero_boletin": b["numero"],
                "fecha_boletin": fecha_publicacion.isoformat(),
                "tipo": "MARCAS NUEVAS",
                "actas_encontradas": 0,
                "estado": "pendiente",
                "ultimo_error": None,
            }], "numero_boletin")

            pdf_path = f"/tmp/{b['numero']}.pdf"
            txt_path = f"/tmp/{b['numero']}.txt"
            with open(pdf_path, "wb") as f:
                f.write(descargar_pdf_inpi(session, b["url"]))
            subprocess.run(["pdftotext", "-layout", pdf_path, txt_path], timeout=60, check=True)

            actas = parse_boletin(txt_path)
            try:
                st = getattr(parse_boletin, "stats", {}) or {}
                reportar_a_supabase(
                    f"boletin {b['numero']} parseo: {st.get('records', len(actas))} actas "
                    f"de {st.get('chunks', '?')} chunks, {st.get('descartadas', 0)} descartadas, "
                    f"{st.get('d_vacias', 0)} D sin denominación"
                )
            except Exception:
                pass

            logos = extraer_logos(pdf_path)
            reportar_a_supabase(
                f"boletin {b['numero']} logos: {len(logos)} asociados, stats={getattr(extraer_logos, 'stats', {})}"
            )
            for acta in actas:
                if acta["acta"] in logos:
                    acta["logo_phash"] = logos[acta["acta"]]["phash"]
                    acta["logo_dhash"] = logos[acta["acta"]]["dhash"]
                    if logos[acta["acta"]].get("whash"):
                        acta["logo_whash"] = logos[acta["acta"]]["whash"]
                    if logos[acta["acta"]].get("ahash"):
                        acta["logo_ahash"] = logos[acta["acta"]]["ahash"]
                    # El PNG NO se sube acá: se compara en memoria y solo se
                    # guarda si el acta genera alerta (ver subir_logos_de_alertas).
                    # Subir todos los logos llenó Supabase (2,07 GB).

            try:
                historico_rows = [{"acta": a["acta"], "clase": a["clase"], "tipo": a["tipo"], "denominacion": a["denominacion"] or None, "titulares": a["titulares"], "boletin_numero": b["numero"], "fecha_publicacion": fecha_publicacion.isoformat()} for a in actas if a.get("acta")]
                if historico_rows:
                    supabase_upsert("actas_historicas", historico_rows, "acta")
            except Exception as e:
                reportar_a_supabase(f"boletin {b['numero']} WARN actas_historicas upsert falló: {e}")

            alertas = buscar_coincidencias(cartera, actas, umbral=0.60, umbral_logo=0.75)

            # Recién ahora, con las alertas conocidas, se guardan los logos
            # similares a la cartera/estudios; el resto nunca toca Storage.
            subir_logos_de_alertas(
                alertas, actas, logos, b["numero"], supabase_storage_upload,
            )

            fecha_limite = fecha_limite_oposicion(fecha_publicacion)
            rows = []
            plazos_rows = []
            for al in alertas:
                score = al["similitud"]["score"]
                rows.append({
                    "marca_vigilada_id": al["marca_vigilada_id"],
                    "tipo_match": al["tipo_match"],
                    "acta_nueva": al["acta_nueva"],
                    "denominacion_nueva": al["denominacion_nueva"],
                    "clase": al["clase"],
                    "clase_acta": al.get("clase_acta", al["clase"]),
                    "relacion_clases": al.get("relacion_clases", "misma"),
                    "titular_nuevo": al["titular_nuevo"],
                    "boletin_numero": b["numero"],
                    "similitud_ortografica": al["similitud"]["ortografica"],
                    "similitud_fonetica": al["similitud"]["fonetica"],
                    "similitud_logo": score if al["tipo_match"] == "logo" else None,
                    "similitud_score": score,
                    "score_ajustado": al.get("score_ajustado", score),
                    "logo_url_acta": next((a.get("logo_url_acta") for a in actas if a.get("acta") == al["acta_nueva"]), None),
                    "logo_url_cartera": logo_por_marca.get(al["marca_vigilada_id"]),
                    "requiere_oposicion": al.get("requiere_oposicion", al["requiere_atencion"]),
                    "borrador_oposicion": al["borrador_oposicion"],
                    "fecha_publicacion": fecha_publicacion.isoformat(),
                    "fecha_limite_oposicion": fecha_limite.isoformat(),
                    "enlace_inpi": f"https://portaltramites.inpi.gob.ar/MarcasConsultas/Resultado?acta={al['acta_nueva']}",
                    "nivel_riesgo": al.get("nivel_riesgo", "alto" if score >= 0.85 else "medio" if score >= 0.72 else "bajo"),
                    "evidencia": [{
                        "metodo": al["tipo_match"], "score": score, "score_ajustado": al.get("score_ajustado", score),
                        "ortografica": al["similitud"]["ortografica"],
                        "fonetica": al["similitud"]["fonetica"],
                        "relacion_clases": al.get("relacion_clases", "misma"),
                    }],
                })
                
                if al["requiere_atencion"]:
                    titulo_plazo = f"Oposición a acta {al['acta_nueva']} ({al['denominacion_nueva'] or 'logo'})"
                    if not any(p["titulo"] == titulo_plazo for p in plazos_rows):
                        plazos_rows.append({
                            "marca_vigilada_id": al["marca_vigilada_id"],
                            "tipo": "oposicion",
                            "titulo": titulo_plazo,
                            "fecha_origen": fecha_publicacion.isoformat(),
                            "fecha_vencimiento": fecha_limite.isoformat(),
                            "estado": "pendiente",
                            "fuente": "automatica"
                        })

            # Upsert por clave de origen: seguro ante reintentos del mismo boletín.
            supabase_upsert("alertas", rows, "marca_vigilada_id,acta_nueva,boletin_numero")
            
            if plazos_rows:
                # Evitar duplicados ante reintentos consultando los plazos ya creados en esta fecha
                existentes = supabase_get("plazos_legales", f"select=titulo&fuente=eq.automatica&fecha_origen=eq.{fecha_publicacion.isoformat()}")
                titulos_existentes = {p["titulo"] for p in existentes}
                plazos_a_insertar = [p for p in plazos_rows if p["titulo"] not in titulos_existentes]
                if plazos_a_insertar:
                    supabase_insert("plazos_legales", plazos_a_insertar)
                    
            if not actas:
                raise RuntimeError(f"boletin {b['numero']}: 0 actas parseadas, no se marca completo (revisar formato PDF)")
            supabase_patch_boletin(b["numero"], {
                "actas_encontradas": len(actas), "estado": "completo",
                "ultimo_error": None, "actualizado_at": datetime.now(timezone.utc).isoformat(),
            })
            reportar_a_supabase(f"boletin {b['numero']} OK: {len(actas)} actas, {len(alertas)} alertas")
            procesados_esta_corrida += 1
            for al in alertas:
                al["boletin_numero"] = b["numero"]
                al["fecha_publicacion"] = fecha_publicacion.isoformat()
                al["fecha_limite_oposicion"] = fecha_limite.isoformat()
                al["enlace_inpi"] = f"https://portaltramites.inpi.gob.ar/MarcasConsultas/Resultado?acta={al['acta_nueva']}"
            # Toda coincidencia detectada se notifica al estudio: el nivel de riesgo
            # informa la prioridad, pero no elimina alertas medias/bajas del correo.
            todas_las_alertas_fuertes.extend(alertas)
        except Exception as e:
            try:
                supabase_patch_boletin(b["numero"], {
                    "estado": "fallido", "ultimo_error": str(e)[:3500],
                    "actualizado_at": datetime.now(timezone.utc).isoformat(),
                })
            except Exception:
                pass
            reportar_a_supabase(f"boletin {b['numero']} FALLO, se reintentará: {e}")
            continue

    contexto = (f"Boletines procesados esta corrida: {procesados_esta_corrida}/{len(nuevos)}. "
                f"Quedan {len(nuevos) - procesados_esta_corrida} pendientes para la próxima.")
    notificar_todo(todas_las_alertas_fuertes, avisos_venc, contexto=contexto)
    reportar_a_supabase(f"OK: corrida completa, {procesados_esta_corrida} de {len(nuevos)} boletines procesados")
    escribir_heartbeat("ok", f"{procesados_esta_corrida}/{len(nuevos)} boletines procesados")


if __name__ == "__main__":
    escribir_heartbeat("corriendo", "arrancó el script")
    reportar_a_supabase("heartbeat: arrancó el script")
    try:
        run()
    except Exception:
        tb = traceback.format_exc()
        print(tb, file=sys.stderr)
        escribir_heartbeat("error", tb[-1000:])
        reportar_a_supabase(tb)
        sys.exit(1)
