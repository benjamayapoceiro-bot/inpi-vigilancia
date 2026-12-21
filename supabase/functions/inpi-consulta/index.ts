// ═══════════════════════════════════════════════════════════
//  inpi-consulta — Proxy SOAP hacia ws.inpi.gob.ar/wsinpi.asmx
// ═══════════════════════════════════════════════════════════
// Consultas de SOLO LECTURA del Servicio Web de ingreso de trámites
// del INPI. No presenta trámites ni usa credenciales de usuario, pero
// ConsultaDenominacion y ConsultaCuitOTitular exigen token de integrador
// (elemento <tokenIntegrador> según el WSDL oficial de wsinpi.asmx).
// El token vive SOLO como secret de Supabase: INPI_TOKEN_INTEGRADOR.
// El WSDL no define campo de ID de integrador para estas consultas:
// solo viaja el token, así que el ID no se manda ni se guarda acá.
//
// Body esperado (JSON):
//   { "tipo": "denominacion", "valor": "MARCA A BUSCAR" }
//   { "tipo": "cuit", "valor": "20XXXXXXXXX" }

const INPI_WS_URL = "https://ws.inpi.gob.ar/wsinpi.asmx";
const CORS_HEADERS = {
  "Access-Control-Allow-Origin": "*",
  "Access-Control-Allow-Headers": "authorization, x-client-info, apikey, content-type",
  "Access-Control-Allow-Methods": "POST, OPTIONS",
};

function envelopeConsultaDenominacion(denominacion: string, tokenIntegrador: string): string {
  return `<?xml version="1.0" encoding="utf-8"?>
<soap:Envelope xmlns:soap="http://www.w3.org/2003/05/soap-envelope" xmlns:tem="http://tempuri.org/">
  <soap:Header/>
  <soap:Body>
    <tem:ConsultaDenominacion>
      <tem:Denominacion>${escapeXml(denominacion)}</tem:Denominacion>
      <tem:tokenIntegrador>${escapeXml(tokenIntegrador)}</tem:tokenIntegrador>
    </tem:ConsultaDenominacion>
  </soap:Body>
</soap:Envelope>`;
}

function envelopeConsultaCuitOTitular(cuit: string, titular: string, tokenIntegrador: string): string {
  return `<?xml version="1.0" encoding="utf-8"?>
<soap:Envelope xmlns:soap="http://www.w3.org/2003/05/soap-envelope" xmlns:tem="http://tempuri.org/">
  <soap:Header/>
  <soap:Body>
    <tem:ConsultaCuitOTitular>
      <tem:cuit>${escapeXml(cuit)}</tem:cuit>
      <tem:titular>${escapeXml(titular)}</tem:titular>
      <tem:tokenIntegrador>${escapeXml(tokenIntegrador)}</tem:tokenIntegrador>
    </tem:ConsultaCuitOTitular>
  </soap:Body>
</soap:Envelope>`;
}

function escapeXml(s: string): string {
  return String(s || "")
    .replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;").replace(/'/g, "&apos;");
}

// Parseo específico de la respuesta real de ConsultaDenominacion:
// <ConsultaDenominacionResult><total>N</total><estado>...</estado>
//   <rows><GrillaMarcas>...campos...</GrillaMarcas><GrillaMarcas>...</GrillaMarcas>...</rows>
// </ConsultaDenominacionResult>
// Nota: <estado> a nivel resultado es un flag de estado del SERVICIO, no de
// la marca — cada <GrillaMarcas> tiene su propio <Estado> (código de la marca).
function extraerCampoSimple(xml: string, tag: string): string | null {
  const m = xml.match(new RegExp(`<${tag}>([^<]*)<\\/${tag}>`));
  return m ? m[1].trim() : null;
}

function parsearConsultaDenominacion(xml: string) {
  const total = extraerCampoSimple(xml, "total");
  const estadoServicio = extraerCampoSimple(xml, "estado");

  const bloques = [...xml.matchAll(/<GrillaMarcas>([\s\S]*?)<\/GrillaMarcas>/g)].map(m => m[1]);
  const resultados = bloques.map(b => ({
    acta: extraerCampoSimple(b, "Acta"),
    titulares: extraerCampoSimple(b, "Titulares"),
    fecha_ingreso: extraerCampoSimple(b, "Fecha_Ingreso"),
    clase: extraerCampoSimple(b, "Clase"),
    denominacion: extraerCampoSimple(b, "Denominacion"),
    tipo_marca: extraerCampoSimple(b, "Tipo_Marca"),
    numero_resolucion: extraerCampoSimple(b, "Numero_Resolucion"),
    estado: extraerCampoSimple(b, "Estado"),
  }));

  const totalNum = total ? parseInt(total, 10) : NaN;
  return { total: Number.isFinite(totalNum) ? totalNum : resultados.length, estado_servicio: estadoServicio, resultados };
}

// Extracción genérica de respaldo (para tipo "cuit" u otras consultas de
// registro único, sin listas repetidas) — sin asumir esquema exacto.
function extraerCampos(xml: string): Record<string, string> {
  const campos: Record<string, string> = {};
  const regex = /<(?:\\w+:)?(\\w+)>([^<]*)<\/(?:\\w+:)?\1>/g;
  let m;
  while ((m = regex.exec(xml)) !== null) {
    if (m[2] && m[2].trim()) campos[m[1]] = m[2].trim();
  }
  return campos;
}


// Un SOAP Fault puede venir con HTTP 200 o 500: nunca debe leerse como
// "sin coincidencias". El faultstring oficial de token inválido / integrador
// inactivo / correo sin confirmar se devuelve como error 502 saneado.
function extraerSoapFault(xml: string): string | null {
  if (!/<(?:\w+:)?Fault[\s>]/.test(xml)) return null;
  const m = xml.match(/<(?:\w+:)?faultstring>([^<]*)<\/(?:\w+:)?faultstring>/i)
    || xml.match(/<(?:\w+:)?Text[^>]*>([^<]*)<\/(?:\w+:)?Text>/i);
  return (m ? m[1].trim() : "El INPI devolvió un SOAP Fault sin detalle");
}

Deno.serve(async (req: Request) => {
  if (req.method === "OPTIONS") {
    return new Response("ok", { headers: CORS_HEADERS });
  }

  try {
    const tokenIntegrador = (Deno.env.get("INPI_TOKEN_INTEGRADOR") || "").trim();
    if (!tokenIntegrador) {
      return new Response(JSON.stringify({
        ok: false,
        error: "Falta el secret INPI_TOKEN_INTEGRADOR en Supabase: sin token de integrador el INPI no responde ConsultaDenominacion/ConsultaCuitOTitular",
      }), { status: 503, headers: { ...CORS_HEADERS, "Content-Type": "application/json" } });
    }

    const { tipo, valor, titular } = await req.json();

    if (!tipo || !valor) {
      return new Response(JSON.stringify({ ok: false, error: "Faltan 'tipo' y 'valor' en el body" }), {
        status: 400,
        headers: { ...CORS_HEADERS, "Content-Type": "application/json" },
      });
    }

    let soapAction: string;
    let envelope: string;

    if (tipo === "denominacion") {
      soapAction = "http://tempuri.org/ConsultaDenominacion";
      envelope = envelopeConsultaDenominacion(valor, tokenIntegrador);
    } else if (tipo === "cuit") {
      soapAction = "http://tempuri.org/ConsultaCuitOTitular";
      envelope = envelopeConsultaCuitOTitular(valor, titular || "", tokenIntegrador);
    } else {
      return new Response(JSON.stringify({ ok: false, error: `tipo desconocido: ${tipo}` }), {
        status: 400,
        headers: { ...CORS_HEADERS, "Content-Type": "application/json" },
      });
    }

    const resp = await fetch(INPI_WS_URL, {
      method: "POST",
      headers: {
        "Content-Type": "text/xml; charset=utf-8",
        "SOAPAction": soapAction,
      },
      body: envelope,
      signal: AbortSignal.timeout(20000),
    });

    const xmlTexto = await resp.text();

    const soapFault = extraerSoapFault(xmlTexto);
    if (soapFault || !resp.ok) {
      return new Response(JSON.stringify({
        ok: false,
        error: soapFault ? `INPI rechazó la consulta: ${soapFault}` : `INPI respondió HTTP ${resp.status}`,
      }), { status: 502, headers: { ...CORS_HEADERS, "Content-Type": "application/json" } });
    }

    const campos = extraerCampos(xmlTexto);

    if (tipo === "denominacion") {
      const { total, estado_servicio, resultados } = parsearConsultaDenominacion(xmlTexto);
      return new Response(JSON.stringify({
        ok: true,
        tipo,
        valor,
        total,
        estado_servicio,
        resultados,
      }), { headers: { ...CORS_HEADERS, "Content-Type": "application/json" } });
    }

    return new Response(JSON.stringify({
      ok: true,
      tipo,
      valor,
      campos,
    }), { headers: { ...CORS_HEADERS, "Content-Type": "application/json" } });

  } catch (err) {
    return new Response(JSON.stringify({ ok: false, error: String(err) }), {
      status: 500,
      headers: { ...CORS_HEADERS, "Content-Type": "application/json" },
    });
  }
});