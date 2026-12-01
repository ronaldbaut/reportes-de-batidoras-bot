from __future__ import annotations

import discord
from discord.ext import commands
import os
import traceback
from openai import OpenAI
import json
import re
 
print(">>> Iniciando reportes-de-batidoras-bot...")
 
# ================== CONFIGURACIÓN ==================
DISCORD_TOKEN = os.getenv("DISCORD_TOKEN")
if not DISCORD_TOKEN:
    raise RuntimeError("❌ ERROR: Falta la variable de entorno DISCORD_TOKEN")
 
intents = discord.Intents.default()
intents.message_content = True
intents.messages = True
 
bot = commands.Bot(command_prefix="!", intents=intents)
 
client = OpenAI(
    api_key=os.getenv("XAI_API_KEY"),
    base_url="https://api.x.ai/v1",
)
 
# Estado por canal:
# {
#   "tipo": "encendido_batidoras" | "funcionamiento_batidoras" | "apagado_batidoras",
#   "user_id": int,
#   "batidora": 1..5,
#   "fase": "hora" | "checklist" | "horas_batida" | "video" | "funcionamiento"
#           | "agua_sal" | "limpieza" | "hora_llegada" | "batidas"
#           | "hora_culminacion" | "batidoras_dia" | "batidoras_parcial",
#   "buffer": str,
#   "answers": {...},
#   "videos_usados": [filename o url, ...],  # evita reutilizar el mismo video en 2 batidoras
#   "hora_global": str | None,
#   "pidio_horas_batida": bool,  # apagado: ya se pidieron horas o tiempos en esta batidora
# }
conversation_state = {}
 
NUM_BATIDORAS = 5
# Meta CMI con 4 batidoras a tiempo completo: 30 min por batida.
# Promedio = tiempo de reloj (llegada → culminación) / batidas. No se resta pausa:
# la meta de 30 min salió de promedios históricos que ya incluyen las pausas normales.
# N efectivo = las de todo el día + (horas parciales / horas de reloj).
# Cada tramo parcial se recorta a ese reloj. Meta = 30 + 5 × (4 − N efectivo), a 1 decimal.
# El tope de máquinas (día completo + parciales) es NUM_BATIDORAS.
META_MIN_POR_BATIDA = 30
BATIDORAS_REF_PROMEDIO = 4
MIN_EXTRA_POR_BATIDORA_FALTANTE = 5
 
# ================== TEXTOS ==================
TXT_CHECKLIST_ENCENDIDO = (
    "Revisa lo siguiente **antes de encender**: "
    "(tensión de correas, chavetas del eje de batido, engrase del piñón, "
    "protección del rodamiento 6206, nivel óptimo de agua sal, ajuste del piñón sin juego, "
    "dientes del piñón —si faltan, cuántos—, movimiento del tambor derecha-izquierda y arriba-abajo).\n\n"
    "Reporta el estado. Si la batidora **no funciona / no se enciende / está en reparación**, dilo claro."
)
 
TXT_VIDEO = (
    "Por favor envía un **video del piñón de la batidora {bat}** "
    "(muestra los dientes y el estado general). "
    "No reutilices el video de otra batidora."
)
 
TXT_CHECKLIST_APAGADO = (
    "Al apagar, cuéntame cómo quedó **esta** batidora:\n"
    "• **Dientes del piñón:** ¿están completos o faltan? Si faltan, dime cuántos "
    "(no pongas solo “igual”).\n"
    "• **Ajuste del piñón y grasa:** ¿quedó bien ajustado y engrasado?\n"
    "• **Cuchilla y protección del rodamiento:** ¿cómo quedaron, arriba y abajo?\n"
    "• **Nivel de agua sal:** ¿en qué nivel quedó?\n"
    "• **Hora de encendido y de apagado:** si se apagó y se volvió a prender, anota cada tramo.\n"
    "• **Tiempos aproximados de batida:** normal, gourmet, clásica, batipop o sundae, "
    "lo que hayan usado hoy.\n"
    "Si **no funcionó hoy**, dilo y pasamos a la siguiente."
)

# Mismos dos puntos del checklist de apagado. Se piden otra vez solo si
# la batidora sí trabajó y en la respuesta no vinieron inicio, fin y batidas.
PREGUNTA_HORAS_BATIDA = (
    "• **Hora de encendido y de apagado:** si se apagó y se volvió a prender, anota cada tramo.\n"
    "• **Tiempos aproximados de batida:** normal, gourmet, clásica, batipop o sundae, "
    "lo que hayan usado hoy."
)
 
TXT_FUNCIONAMIENTO = (
    "Verifica durante el funcionamiento:\n"
    "• Temperatura del cabezote (ideal bajo 50°) y temperatura actual\n"
    "• Si está raspando bien la mezcla\n"
    "Si la batidora no está en uso / no funciona, dilo claro."
)


# Preguntas finales del apagado: una sola vez por reporte, no por batidora.
FASES_CIERRE_APAGADO = (
    "agua_sal",
    "limpieza",
    "hora_llegada",
    "batidas",
    "hora_culminacion",
    "batidoras_dia",
    "batidoras_parcial",
)

PREGUNTAS_CIERRE = {
    "agua_sal": (
        "💧 **Agua sal.** ¿Le cambiaron el agua sal a alguna batidora hoy? "
        "Responde **sí** o **no**. Si es sí, dime el número de cada batidora y "
        "cuántas veces se la cambiaron (ejemplo: *sí, la 2 una vez y la 4 dos veces*)."
    ),
    "limpieza": (
        "🧽 **Limpieza.** ¿Quedó limpia toda el área de producción, con todos los "
        "enseres que usaron (tobos, paletas, jarras, licuadora, mesones y piso)? "
        "Responde **sí** o **no**. Si algo quedó sin limpiar, dime qué fue."
    ),
    "hora_llegada": (
        "🕖 **Hora de llegada.** ¿A qué hora llegaron hoy a la fábrica para empezar "
        "la producción? (ejemplo: *7:00 am*)"
    ),
    "batidas": (
        "🔢 **Batidas.** ¿Cuántas batidas hicieron hoy en total? "
        "Es el número de pesadas que les pasó Margaret."
    ),
    "hora_culminacion": (
        "🏁 **Hora de culminación.** ¿A qué hora terminaron **todo** el trabajo de "
        "producción de hoy, incluida la limpieza? (ejemplo: *12:40 pm*)"
    ),
    "batidoras_dia": (
        "⚙️ **Batidoras.** ¿Cuántas batidoras trabajaron todo el día?"
    ),
    "batidoras_parcial": (
        "⚙️ **Parte del día.** ¿Hubo alguna batidora que no trabajó el día completo? "
        "Escribe solo las horas que trabajó cada una, sin importar cuál fue. "
        "Ejemplo: *4*, o *4 y 2,5*. Si todas trabajaron el día completo, escribe *NO*."
    ),
}

_SYSTEM_PROMPT_CIERRE = """
Eres validador de reportes de batidoras en una fábrica de helados.
Responde ÚNICAMENTE JSON:
{
  "respuesta_valida": true o false,
  "es_fuera_de_servicio": false,
  "mensaje": null o "texto corto pidiendo SOLO lo que falta",
  "agua_sal_cambios": [{"batidora": 2, "veces": 1}] o [] o null,
  "limpio": true o false o null,
  "pendiente_limpieza": null o "qué quedó sin limpiar",
  "hora": "HH:MM" en 24 horas o null,
  "batidas": entero positivo o null
}

Principios (sin numerar: el número de la batidora no es una regla):
- Evalúa BUFFER + respuesta nueva juntos. Nunca pidas un dato que ya esté en el buffer.
- Typos y español informal de planta OK.
- Rechaza solo vacío, ".", o texto irrelevante a la pregunta.
- No calcules promedios, duraciones ni metas. Solo extrae. El tiempo lo calcula el código.
- hora: 7am → "07:00", 1:15 pm → "13:15", 12:40 pm → "12:40". Si no hay am/pm, pon la hora en 24h lo mejor que puedas.
- agua_sal_cambios solo en la fase de agua sal. Si dijeron que no, lista vacía. Si no dijeron las veces, veces=1.
- En limpieza, limpio=true si quedó limpio. Si no, limpio=false y pendiente_limpieza con lo que nombraron.
- batidas es un entero positivo. null si no hay número.
- Llena solo los campos de la fase actual; el resto null.
- mensaje en español corto, pidiendo únicamente lo que falta.
"""


# ================== TIEMPO, AGUA SAL, LIMPIEZA ==================
def _norm_es(texto: str) -> str:
    t = (texto or "").lower().strip()
    return (
        t.replace("á", "a")
        .replace("é", "e")
        .replace("í", "i")
        .replace("ó", "o")
        .replace("ú", "u")
        .replace("ü", "u")
        .replace("ñ", "n")
    )


_PALABRAS_NUM = {
    "un": 1,
    "una": 1,
    "uno": 1,
    "dos": 2,
    "tres": 3,
    "cuatro": 4,
    "cinco": 5,
    "seis": 6,
    "siete": 7,
    "ocho": 8,
    "nueve": 9,
    "diez": 10,
    "once": 11,
    "doce": 12,
    "trece": 13,
    "catorce": 14,
    "quince": 15,
    "dieciseis": 16,
    "diecisiete": 17,
    "dieciocho": 18,
    "diecinueve": 19,
    "veinte": 20,
    "veintiun": 21,
    "veintiuno": 21,
    "veintidos": 22,
    "veintitres": 23,
    "veinticuatro": 24,
    "veinticinco": 25,
    "veintiseis": 26,
    "veintisiete": 27,
    "veintiocho": 28,
    "veintinueve": 29,
    "treinta": 30,
    "cuarenta": 40,
    "cincuenta": 50,
    "sesenta": 60,
}

_ORDINALES_BAT = {
    "primera": 1,
    "primero": 1,
    "segunda": 2,
    "segundo": 2,
    "tercera": 3,
    "tercero": 3,
    "cuarta": 4,
    "cuarto": 4,
    "quinta": 5,
    "quinto": 5,
}

_PREFIJOS_BAT = {
    "la",
    "las",
    "el",
    "los",
    "batidora",
    "batidoras",
    "maquina",
    "maquinas",
    "numero",
    "num",
    "nro",
    "a",
}

_RE_MER = r"[ap]\s*\.?\s*m\s*\.?(?!\w)"


def _interpretar_mer(raw: str | None) -> str | None:
    if not raw:
        return None
    t = re.sub(r"[\s.]", "", raw.lower())
    if t.startswith("a"):
        return "am"
    if t.startswith("p"):
        return "pm"
    return None


def _aplicar_meridiano(h: int, m: int, mer: str | None) -> int | None:
    if m < 0 or m > 59:
        return None
    if mer is None:
        if 0 <= h <= 23:
            return h * 60 + m
        return None
    if mer == "pm" and 13 <= h <= 23:
        return h * 60 + m
    if not (0 <= h <= 12):
        return None
    if mer == "am":
        if h == 12:
            h = 0
    elif mer == "pm":
        if h < 12:
            h += 12
    else:
        return None
    if not (0 <= h <= 23):
        return None
    return h * 60 + m


def _mer_por_frase(texto_norm: str, h: int) -> str | None:
    if re.search(r"\b(manana|madrugada)\b", texto_norm):
        return "am"
    if re.search(r"\btarde\b", texto_norm):
        return "pm"
    if re.search(r"\bnoche\b", texto_norm):
        return "am" if h == 12 else "pm"
    return None


def _extraer_reloj(texto_norm: str) -> dict | None:
    """Primera hora reconocible. mer es am/pm o None si el texto no lo trae."""
    for m in re.finditer(
        rf"\b(\d{{1,2}})\s*[:.]\s*(\d{{1,2}})\s*({_RE_MER})?",
        texto_norm,
        re.I,
    ):
        h = int(m.group(1))
        minu = int(m.group(2))
        if 0 <= h <= 23 and 0 <= minu <= 59:
            return {"h": h, "m": minu, "mer": _interpretar_mer(m.group(3))}

    for m in re.finditer(
        rf"\b(\d{{1,2}})\s*h\s*(\d{{1,2}})\s*({_RE_MER})?",
        texto_norm,
        re.I,
    ):
        h = int(m.group(1))
        minu = int(m.group(2))
        if 0 <= h <= 23 and 0 <= minu <= 59:
            return {"h": h, "m": minu, "mer": _interpretar_mer(m.group(3))}

    m = re.search(
        rf"\b(\d{{1,2}})\s+y\s+(media|cuarto|\d{{1,2}})\s*({_RE_MER})?",
        texto_norm,
        re.I,
    )
    if m:
        h = int(m.group(1))
        cola = m.group(2)
        if cola == "media":
            minu = 30
        elif cola == "cuarto":
            minu = 15
        else:
            minu = int(cola)
        if 0 <= h <= 23 and 0 <= minu <= 59:
            return {"h": h, "m": minu, "mer": _interpretar_mer(m.group(3))}

    m = re.search(rf"\b(\d{{1,2}})\s*({_RE_MER})", texto_norm, re.I)
    if m:
        h = int(m.group(1))
        if 0 <= h <= 23:
            return {"h": h, "m": 0, "mer": _interpretar_mer(m.group(2))}

    m = re.search(
        r"\b(?:a\s+las|alas|tipo|las)\s+(\d{1,2})\b",
        texto_norm,
        re.I,
    )
    if m:
        h = int(m.group(1))
        if 0 <= h <= 23:
            return {"h": h, "m": 0, "mer": None}

    palabras = "|".join(
        sorted((w for w, v in _PALABRAS_NUM.items() if 1 <= v <= 12), key=len, reverse=True)
    )
    for m in re.finditer(
        rf"\b(?:a\s+las|a\s+la|alas|las|la|tipo)?\s*\b({palabras})"
        rf"(?:\s+y\s+(media|cuarto|\d{{1,2}}))?\b",
        texto_norm,
        re.I,
    ):
        contexto = bool(
            m.group(0).strip() != m.group(1)
            or m.group(2)
            or re.search(r"\b(manana|tarde|noche|madrugada|punto)\b", texto_norm)
            or re.fullmatch(
                rf"(?:a\s+las\s+|a\s+la\s+|las\s+|la\s+|tipo\s+)?{m.group(1)}"
                rf"(?:\s+y\s+(?:media|cuarto|\d{{1,2}}))?(?:\s+horas?)?",
                texto_norm.strip(),
            )
        )
        if not contexto:
            continue
        h = _PALABRAS_NUM[m.group(1)]
        cola = m.group(2)
        minu = 0
        if cola == "media":
            minu = 30
        elif cola == "cuarto":
            minu = 15
        elif cola and str(cola).isdigit():
            minu = int(cola)
        if 0 <= minu <= 59:
            return {"h": h, "m": minu, "mer": None}

    if re.search(r"\b(?:medio\s*dia|mediodia)\b", texto_norm):
        return {"h": 12, "m": 0, "mer": "pm"}
    if re.search(r"\bmedianoche\b", texto_norm):
        return {"h": 12, "m": 0, "mer": "am"}

    nums = [int(n) for n in re.findall(r"(?<!\d)(\d{1,2})(?!\d)", texto_norm)]
    horas = [n for n in nums if 0 <= n <= 23]
    if horas:
        return {"h": horas[0], "m": 0, "mer": None}
    return None


def parsear_hora_minutos(texto: str, llegada_min: int | None = None) -> int | None:
    """
    Minutos desde medianoche.
    7, 7:00, 7am → 07:00. 12:40 pm → 12:40. 1:15 pm → 13:15.
    Si no hay am/pm y la hora queda antes de llegada_min, se asume pm.
    """
    norm = _norm_es(texto)
    if not norm:
        return None
    parsed = _extraer_reloj(norm)
    if not parsed:
        return None
    h, m, mer = parsed["h"], parsed["m"], parsed["mer"]
    mer_frase = _mer_por_frase(norm, h) if mer is None else None
    if mer is None:
        mer = mer_frase
    base = _aplicar_meridiano(h, m, mer)
    if base is None:
        return None
    if (
        parsed["mer"] is None
        and mer_frase is None
        and llegada_min is not None
        and 1 <= h <= 11
        and base < llegada_min
    ):
        return base + 12 * 60
    return base


def minutos_a_hhmm(minutos: int) -> str:
    h, m = divmod(int(minutos) % (24 * 60), 60)
    return f"{h:02d}:{m:02d}"


def formatear_hora_12(minutos: int) -> str:
    h24, m = divmod(int(minutos) % (24 * 60), 60)
    suf = "am" if h24 < 12 else "pm"
    h12 = h24 % 12 or 12
    return f"{h12}:{m:02d} {suf}"


def _fmt_duracion(minutos: float) -> str:
    valor = float(minutos)
    if abs(valor - round(valor)) > 1e-6:
        valor = max(0.0, valor)
        horas = int(valor // 60)
        resto = valor - horas * 60
        resto_txt = _fmt_un_decimal(resto)
        if horas and resto > 1e-9:
            return f"{horas} h {resto_txt} min"
        if horas:
            return f"{horas} h"
        return f"{resto_txt} min"
    total = max(0, int(round(valor)))
    h, m = divmod(total, 60)
    if h and m:
        return f"{h} h {m} min"
    if h:
        return f"{h} h"
    return f"{m} min"


def _numero_limpio(valor: float):
    """30.0 → 30, para no guardar 30.0 cuando el dato es entero."""
    numero = float(valor)
    if numero.is_integer():
        return int(numero)
    return numero


def _fmt_un_decimal(valor: float) -> str:
    return f"{valor:.1f}".replace(".", ",")


def _fmt_margen(valor: float) -> str:
    texto = _fmt_un_decimal(valor)
    if texto in {"0,0", "-0,0"} and valor > 0:
        return "menos de 0,1"
    return texto


def extraer_entero_positivo(texto: str) -> int | None:
    if texto is None:
        return None
    t = _norm_es(str(texto))
    nums = [int(n) for n in re.findall(r"\d+", t)]
    positivos = [n for n in nums if n > 0]
    if len(positivos) == 1:
        return positivos[0]
    if len(positivos) > 1:
        m = re.search(r"(\d+)\s*batida", t)
        if m and int(m.group(1)) > 0:
            return int(m.group(1))
        return positivos[0]
    for word, val in sorted(_PALABRAS_NUM.items(), key=lambda kv: -len(kv[0])):
        if val > 0 and re.search(rf"\b{word}\b", t):
            return val
    return None


def _como_batidas(valor):
    if isinstance(valor, bool) or valor is None:
        return None
    if isinstance(valor, int):
        return valor if valor > 0 else None
    if isinstance(valor, float):
        if valor > 0 and abs(valor - round(valor)) < 1e-9:
            return int(round(valor))
        return None
    return extraer_entero_positivo(str(valor))


def _unico_valor_numerico(texto_norm: str) -> float | None:
    """Un solo número (dígitos con coma o punto, o una palabra). None si hay dos distintos."""
    encontrados = [float(n.replace(",", ".")) for n in re.findall(r"\d+(?:[.,]\d+)?", texto_norm)]
    resto = texto_norm
    for word, val in sorted(_PALABRAS_NUM.items(), key=lambda kv: -len(kv[0])):
        if val > 0 and re.search(rf"\b{word}\b", resto):
            encontrados.append(float(val))
            resto = re.sub(rf"\b{word}\b", " ", resto, count=1)
    if not encontrados:
        return None
    unicos = set(encontrados)
    if len(unicos) != 1:
        return None
    return unicos.pop()


def _ultima_linea(texto: str) -> str:
    lineas = [ln.strip() for ln in (texto or "").splitlines() if ln.strip()]
    return lineas[-1] if lineas else ""


_DIA_CERO = {
    "0",
    "0.0",
    "0,0",
    "cero",
    "nada",
    "ninguna",
    "ninguno",
    "no",
    "nop",
    "nel",
    "nope",
}

_PARCIAL_CERO = _DIA_CERO | {
    "sin",
    "ninguna batidora",
    "no ninguna",
    "sin ninguna",
    "no trabajo",
    "no trabajo ninguna",
}


def parsear_batidoras_dia(texto: str) -> int | None:
    """Cuántas trabajaron el día completo: entero de 0 a NUM_BATIDORAS."""
    t = re.sub(r"\s+", " ", _norm_es(texto or "")).strip(" .,;")
    if not t:
        return None
    if t in _DIA_CERO or re.fullmatch(
        r"(no|ninguna|ninguno|cero|nada)(\s+batidoras?)?", t
    ):
        return 0
    if re.search(r"\d+[.,]\d+", t):
        return None
    n = _unico_valor_numerico(t)
    if n is None or not float(n).is_integer():
        return None
    n_int = int(n)
    if 0 <= n_int <= NUM_BATIDORAS:
        return n_int
    return None


def parsear_num_batidoras(texto: str) -> int | None:
    """Alias del conteo de todo el día. 0 es válido."""
    return parsear_batidoras_dia(texto)


def _palabras_a_digitos(texto: str) -> str:
    resto = texto
    for word, val in sorted(_PALABRAS_NUM.items(), key=lambda kv: -len(kv[0])):
        if val <= 0:
            continue
        resto = re.sub(rf"\b{word}\b", str(val), resto)
    return resto


def parsear_horas_parciales(texto: str) -> list | None:
    """
    Horas de cada batidora que no trabajó el día completo.
    [] si dijeron que ninguna. None si no se entiende.
    Acepta 4, 2,5, 2.5 y 4:30 (4 h 30 min).
    """
    t = re.sub(r"\s+", " ", _norm_es(texto or "")).strip(" .,;")
    if not t:
        return None
    if t in _PARCIAL_CERO or re.fullmatch(
        r"(no|sin|ninguna|ninguno|cero|nada)(\s+batidoras?)?", t
    ):
        return []
    if re.search(r"-\s*\d", t):
        return None
    t = _palabras_a_digitos(t)
    tokens = re.findall(r"\d{1,2}:\d{1,2}|\d+(?:[.,]\d+)?", t)
    if not tokens:
        return None
    horas = []
    for tok in tokens:
        if ":" in tok:
            horas_txt, min_txt = tok.split(":", 1)
            h = int(horas_txt)
            m = int(min_txt)
            if m >= 60:
                return None
            valor = h + m / 60.0
        else:
            valor = float(tok.replace(",", "."))
        if valor <= 0 or valor > 24:
            return None
        horas.append(_numero_limpio(valor))
    return horas


def _como_batidoras_dia(valor) -> int | None:
    if isinstance(valor, bool) or valor is None:
        return None
    if isinstance(valor, int):
        n = valor
    elif isinstance(valor, float):
        if not valor.is_integer():
            return None
        n = int(valor)
    else:
        return parsear_batidoras_dia(str(valor))
    if 0 <= n <= NUM_BATIDORAS:
        return n
    return None


def _como_num_batidoras(valor) -> int | None:
    return _como_batidoras_dia(valor)


def _como_horas_parciales(valor) -> list | None:
    if valor is None:
        return None
    if isinstance(valor, str):
        return parsear_horas_parciales(valor)
    if isinstance(valor, (int, float)) and not isinstance(valor, bool):
        return _horas_desde_numero(valor)
    if isinstance(valor, (list, tuple)):
        horas = []
        for item in valor:
            if isinstance(item, bool):
                return None
            if isinstance(item, str):
                parsed = parsear_horas_parciales(item)
                if parsed is None:
                    return None
                horas.extend(parsed)
                continue
            una = _horas_desde_numero(item)
            if una is None:
                return None
            horas.extend(una)
        return horas
    return None


def _horas_desde_numero(valor) -> list | None:
    try:
        h = float(valor)
    except (TypeError, ValueError):
        return None
    if h != h or h in (float("inf"), float("-inf")) or h <= 0 or h > 24:
        return None
    return [_numero_limpio(h)]


def meta_para_batidoras(n_ef: float):
    """Meta a 1 decimal: 30 + 5 × (4 − batidoras efectivas)."""
    n = float(n_ef)
    if n <= 0:
        return None
    return float(
        f"{META_MIN_POR_BATIDA + MIN_EXTRA_POR_BATIDORA_FALTANTE * (BATIDORAS_REF_PROMEDIO - n):.1f}"
    )


def _texto_batidoras_efectivas(dia: int, horas: list, n_ef: float) -> str:
    grupos = []
    conteo = {}
    for h in horas:
        clave = _fmt_horas_trabajadas(h)
        if clave not in conteo:
            grupos.append(clave)
            conteo[clave] = 0
        conteo[clave] += 1
    trozos = []
    for clave in grupos:
        c = conteo[clave]
        trozos.append(f"1 por {clave}" if c == 1 else f"{c} por {clave}")
    parcial = " y ".join(trozos)
    if parcial:
        detalle = f"{int(dia)} todo el día + {parcial}"
    else:
        detalle = f"{int(dia)} todo el día"
    return f"{detalle} (equivale a {_fmt_un_decimal(n_ef)})"


def _fmt_horas_trabajadas(horas: float) -> str:
    if float(horas).is_integer():
        return f"{int(horas)} h"
    return f"{_fmt_un_decimal(horas)} h"


def calcular_tiempo_por_batida(
    llegada: str,
    culminacion: str,
    batidas,
    num_batidoras: int | None = None,
    horas_parciales=None,
) -> dict:
    """
    Promedio de minutos por batida. La cuenta es solo Python.

    Promedio = (culminación − llegada) / batidas. No se resta ninguna pausa.
    Sin datos de batidoras, la meta es 30.
    Con datos: N efectivo = día completo + horas parciales / horas de reloj
    (cada parcial se recorta a ese reloj) y la meta es 30 + 5 × (4 − N efectivo).
    """
    t0 = parsear_hora_minutos(str(llegada or ""))
    t1 = parsear_hora_minutos(str(culminacion or ""), llegada_min=t0)
    n = _como_batidas(batidas)
    batidoras_explicitas = num_batidoras is not None or horas_parciales is not None
    if not batidoras_explicitas:
        dia = None
        horas = None
    else:
        dia = _como_batidoras_dia(0 if num_batidoras is None else num_batidoras)
        horas = [] if horas_parciales is None else _como_horas_parciales(horas_parciales)
    if t0 is None and t1 is None:
        return {
            "ok": False,
            "mensaje": (
                "No pude calcular el tiempo por batida: "
                "no entendí la hora de llegada ni la de culminación."
            ),
        }
    if t0 is None:
        return {
            "ok": False,
            "mensaje": "No pude calcular el tiempo por batida: no entendí la hora de llegada.",
        }
    if t1 is None:
        return {
            "ok": False,
            "mensaje": "No pude calcular el tiempo por batida: no entendí la hora de culminación.",
        }
    razones = []
    if t1 <= t0:
        razones.append("la hora de culminación no es posterior a la de llegada")
    if n is None:
        razones.append("el número de batidas no es válido")
    if batidoras_explicitas and dia is None:
        razones.append("el número de batidoras de todo el día no es válido")
    if batidoras_explicitas and horas is None:
        razones.append("las horas de las batidoras parciales no son válidas")
    if (
        batidoras_explicitas
        and dia is not None
        and horas is not None
        and dia + len(horas) > NUM_BATIDORAS
    ):
        razones.append(
            f"son más de {NUM_BATIDORAS} batidoras "
            "(las del día completo más las que trabajaron solo una parte)"
        )
    if (
        batidoras_explicitas
        and dia is not None
        and horas is not None
        and dia + len(horas) == 0
    ):
        razones.append("no quedó ninguna batidora en uso")
    if razones:
        return {
            "ok": False,
            "mensaje": "No pude calcular el tiempo por batida: " + " y ".join(razones) + ".",
            "llegada_min": t0,
            "culminacion_min": t1,
            "batidas": n,
        }
    total = t1 - t0
    promedio = total / n
    n_ef = None
    horas_contadas = None
    if batidoras_explicitas:
        dia_h = total / 60.0
        horas_contadas = [_numero_limpio(min(float(h), dia_h)) for h in horas]
        suma = sum(float(h) for h in horas_contadas)
        n_ef = dia + (suma / dia_h if dia_h else 0.0)
        if n_ef <= 1e-9:
            return {
                "ok": False,
                "mensaje": (
                    "No pude calcular el tiempo por batida: "
                    "no quedó ninguna batidora en uso."
                ),
                "llegada_min": t0,
                "culminacion_min": t1,
                "batidas": n,
            }
        meta = meta_para_batidoras(n_ef)
    else:
        meta = META_MIN_POR_BATIDA
    resultado = {
        "ok": True,
        "llegada_min": t0,
        "culminacion_min": t1,
        "total_min": total,
        "batidas": n,
        "promedio": promedio,
        "meta": meta,
        "cumplio": promedio <= float(meta) + 1e-9,
    }
    if batidoras_explicitas:
        resultado["batidoras_dia"] = dia
        resultado["num_batidoras"] = dia
        resultado["horas_parciales"] = horas_contadas
        resultado["n_ef"] = n_ef
    return resultado


def formatear_calculo_batidas(calc: dict) -> str:
    if not calc or not calc.get("ok"):
        motivo = (calc or {}).get("mensaje") or "No pude calcular el tiempo por batida."
        return f"📊 **Cálculo de tiempo por batida**\n{motivo}"
    meta = calc.get("meta", META_MIN_POR_BATIDA)
    diff = float(meta) - calc["promedio"]
    lineas = [
        "📊 **Cálculo de tiempo por batida**",
        f"• Llegada: {formatear_hora_12(calc['llegada_min'])}",
        f"• Culminación: {formatear_hora_12(calc['culminacion_min'])}",
        f"• Tiempo total: {_fmt_duracion(calc['total_min'])}",
        f"• Batidas: {calc['batidas']}",
    ]
    if "n_ef" in calc:
        lineas.append(
            "• Batidoras: "
            + _texto_batidoras_efectivas(
                calc.get("batidoras_dia", 0),
                calc.get("horas_parciales") or [],
                calc["n_ef"],
            )
        )
        linea_meta = f"• Meta: **{_fmt_un_decimal(meta)} min**"
    else:
        linea_meta = f"• Meta (CMI): **{META_MIN_POR_BATIDA} min por batida o menos**"
    lineas.extend(
        [
            f"• Promedio: **{_fmt_un_decimal(calc['promedio'])} min por batida**",
            linea_meta,
        ]
    )
    if calc.get("cumplio"):
        lineas.append(
            f"✅ **Cumplieron la meta** ({_fmt_margen(diff)} min por debajo)."
        )
    else:
        lineas.append(
            f"❌ **No cumplieron la meta** ({_fmt_margen(-diff)} min por encima)."
        )
    return "\n".join(lineas)


def _upsert_bat(cambios: list, index_por_bat: dict, bat: int, veces: int) -> int:
    if bat in index_por_bat:
        idx = index_por_bat[bat]
        cambios[idx]["veces"] = veces
        return idx
    index_por_bat[bat] = len(cambios)
    cambios.append({"batidora": bat, "veces": veces})
    return index_por_bat[bat]


def _extraer_cambios_agua_sal(norm: str) -> list:
    tokens = re.findall(r"\d+|[a-z]+", norm)
    cambios = []
    index_por_bat = {}
    last_idx = None
    pending = None
    i = 0
    while i < len(tokens):
        tok = tokens[i]
        nxt = tokens[i + 1] if i + 1 < len(tokens) else ""
        if tok in _PREFIJOS_BAT:
            i += 1
            continue
        if nxt in {"vez", "veces"}:
            n = None
            if tok.isdigit():
                n = int(tok)
            elif tok in _PALABRAS_NUM:
                n = _PALABRAS_NUM[tok]
            if n is not None and n > 0:
                if last_idx is not None:
                    cambios[last_idx]["veces"] = n
                else:
                    pending = n
                i += 2
                continue
        if tok in _ORDINALES_BAT:
            bat = _ORDINALES_BAT[tok]
            veces = pending or 1
            pending = None
            last_idx = _upsert_bat(cambios, index_por_bat, bat, veces)
            i += 1
            continue
        if tok.isdigit():
            n = int(tok)
            if 1 <= n <= 5:
                veces = pending or 1
                pending = None
                last_idx = _upsert_bat(cambios, index_por_bat, n, veces)
            i += 1
            continue
        if tok in _PALABRAS_NUM and 1 <= _PALABRAS_NUM[tok] <= 5:
            prev = tokens[i - 1] if i else ""
            if prev in _PREFIJOS_BAT:
                bat = _PALABRAS_NUM[tok]
                veces = pending or 1
                pending = None
                last_idx = _upsert_bat(cambios, index_por_bat, bat, veces)
                i += 1
                continue
        i += 1
    cambios.sort(key=lambda c: c["batidora"])
    return cambios


def parsear_agua_sal(texto: str) -> dict:
    """
    estado ok + cambios (vacío si no cambiaron),
    falta_numeros si dijeron que sí y no hay batidora 1-5,
    invalido si no es sí/no.
    """
    norm = _norm_es(texto or "")
    cambios = _extraer_cambios_agua_sal(norm)
    if cambios:
        return {"estado": "ok", "cambios": cambios}
    es_no = bool(re.search(r"\b(no|nop|nel|nope|ninguna|ninguno|nada)\b", norm))
    es_si = bool(re.search(r"\b(si|sip|sep|simon|afirmativo)\b", norm)) or bool(
        re.search(r"\bcambi", norm)
    )
    if es_no and not es_si:
        return {"estado": "ok", "cambios": []}
    if es_no and es_si:
        if re.match(r"^(no|nop|nel|ninguna|ninguno|nada)\b", norm):
            return {"estado": "ok", "cambios": []}
        return {"estado": "falta_numeros"}
    if es_si:
        return {"estado": "falta_numeros"}
    return {"estado": "invalido"}


def formatear_resumen_agua_sal(cambios: list | None) -> str:
    if not cambios:
        return "💧 Cambios de agua sal: ninguno"
    partes = []
    for c in sorted(cambios, key=lambda x: int(x["batidora"])):
        v = int(c.get("veces") or 1)
        palabra = "vez" if v == 1 else "veces"
        partes.append(f"batidora {c['batidora']} ({v} {palabra})")
    return "💧 Cambios de agua sal: " + ", ".join(partes)


_DETALLE_STOP = {
    "no",
    "nop",
    "nel",
    "nope",
    "si",
    "sip",
    "sep",
    "simon",
    "quedo",
    "queda",
    "quedaron",
    "todo",
    "toda",
    "todos",
    "todas",
    "el",
    "la",
    "los",
    "las",
    "un",
    "una",
    "area",
    "de",
    "del",
    "al",
    "produccion",
    "limpio",
    "limpia",
    "limpios",
    "limpias",
    "se",
    "nos",
    "hoy",
    "muy",
    "bien",
    "ya",
    "esta",
    "eso",
    "que",
    "en",
    "con",
    "por",
    "para",
    "lo",
    "y",
    "o",
    "u",
    "enser",
    "enseres",
    "ok",
    "vale",
    "listo",
    "k",
    "nada",
    "ningun",
    "ninguna",
    "ninguno",
}


def _detalle_limpieza(texto_original: str) -> str:
    lineas = []
    for linea in (texto_original or "").splitlines():
        s = re.sub(
            r"^\s*(sí|si|sip|sep|no|nop|nel)\b[\s,.:;\-]*",
            "",
            linea.strip(),
            flags=re.I,
        ).strip()
        if s:
            lineas.append(s)
    return ", ".join(lineas).strip(" ,.;")


def _tiene_detalle_limpieza(detalle: str) -> bool:
    palabras = re.findall(r"[a-z0-9]+", _norm_es(detalle))
    return any(p not in _DETALLE_STOP and len(p) > 1 for p in palabras)


def evaluar_limpieza(texto: str, ya_pedi_detalle: bool = False) -> dict:
    """
    estado ok (limpio / pendiente), pedir_detalle (un solo re-pregunta)
    o invalido.
    Si ya se pidió el detalle, manda la última línea: un "sí" posterior
    no se queda pegado al "no" del intento anterior.
    """
    lineas = [ln.strip() for ln in (texto or "").splitlines() if ln.strip()]
    if ya_pedi_detalle and len(lineas) > 1:
        texto = lineas[-1]
    norm = _norm_es(texto or "")
    detalle = _detalle_limpieza(texto or "")
    hay_detalle = _tiene_detalle_limpieza(detalle)
    es_si = bool(re.search(r"\b(si|sip|sep|simon|afirmativo)\b", norm))
    if re.search(r"\blimpi[oa]s?\b", norm) and not re.search(
        r"\b(no|sin|falto|falta|suci)\w*", norm
    ):
        es_si = True
    if re.search(r"\b(todo bien|ya quedo|quedo lista|quedo listo)\b", norm):
        es_si = True
    es_no = bool(
        re.search(
            r"\b(no|nop|nel|nope)\b|\bsin limpiar\b|\bsuci[oa]s?\b|\bfalt\w*\b|\bpendiente\b",
            norm,
        )
    )
    if (
        re.search(r"\bnada\b", norm)
        and re.search(r"\b(suci|pendiente)\w*", norm)
        and not hay_detalle
    ):
        return {"estado": "ok", "limpio": True, "pendiente": None}
    if es_si and not es_no:
        return {"estado": "ok", "limpio": True, "pendiente": None}
    if es_no and hay_detalle:
        return {"estado": "ok", "limpio": False, "pendiente": detalle}
    if es_no and not hay_detalle:
        if ya_pedi_detalle:
            return {"estado": "ok", "limpio": False, "pendiente": "no se especificó"}
        return {
            "estado": "pedir_detalle",
            "mensaje": (
                "¿Qué quedó sin limpiar? "
                "(tobos, paletas, jarras, licuadora, mesones o piso)."
            ),
        }
    if ya_pedi_detalle and (texto or "").strip():
        return {
            "estado": "ok",
            "limpio": False,
            "pendiente": detalle if hay_detalle else "no se especificó",
        }
    return {"estado": "invalido"}


def formatear_resumen_limpieza(limpio: bool, pendiente: str | None) -> str:
    if limpio:
        return "🧽 Limpieza: ✅ todo limpio"
    det = (pendiente or "no se especificó").strip()
    return f"🧽 Limpieza: ❌ quedó pendiente: {det}"


def _normalizar_cambios_grok(raw) -> list | None:
    if not isinstance(raw, list):
        return None
    vistos = {}
    for item in raw:
        if not isinstance(item, dict):
            continue
        try:
            bat = int(item.get("batidora"))
            veces = int(item.get("veces") or 1)
        except (TypeError, ValueError):
            continue
        if 1 <= bat <= 5 and veces > 0:
            vistos[bat] = veces
    if not vistos and raw:
        return None
    return [{"batidora": b, "veces": v} for b, v in sorted(vistos.items())]


def _combinar_decision_cierre(state: dict, texto: str, decision: dict) -> dict:
    """
    Grok valida el lenguaje. Python exige la estructura
    (sí/no, hora, entero) y no vuelve a pedir lo que ya está.
    """
    fase = state.get("fase")
    decision = dict(decision or {})
    decision.setdefault("respuesta_valida", False)
    decision.setdefault("es_fuera_de_servicio", False)
    decision.setdefault("mensaje", None)

    if fase == "agua_sal":
        parsed = parsear_agua_sal(texto)
        if parsed["estado"] == "ok":
            decision["respuesta_valida"] = True
            decision["mensaje"] = None
            decision["_agua"] = parsed
            return decision
        if parsed["estado"] == "falta_numeros":
            decision["respuesta_valida"] = False
            decision["mensaje"] = (
                "Dime el número de cada batidora (del 1 al 5) y cuántas veces "
                "le cambiaron el agua sal. Ejemplo: *la 2 una vez y la 4 dos veces*."
            )
            return decision
        cambios = _normalizar_cambios_grok(decision.get("agua_sal_cambios"))
        if decision.get("respuesta_valida") and cambios:
            decision["mensaje"] = None
            decision["_agua"] = {"estado": "ok", "cambios": cambios}
            return decision
        decision["respuesta_valida"] = False
        if not (decision.get("mensaje") or "").strip():
            decision["mensaje"] = (
                "Responde **sí** o **no**. Si es sí, dime el número de la batidora "
                "(1 a 5) y cuántas veces."
            )
        return decision

    if fase == "limpieza":
        ev = evaluar_limpieza(texto, bool(state.get("limpieza_pido_detalle")))
        if ev["estado"] == "ok":
            decision["respuesta_valida"] = True
            decision["mensaje"] = None
            decision["_limpieza"] = ev
            return decision
        if ev["estado"] == "pedir_detalle":
            decision["respuesta_valida"] = False
            decision["mensaje"] = ev["mensaje"]
            decision["pedir_detalle_limpieza"] = True
            return decision
        limpio = decision.get("limpio")
        if isinstance(limpio, str):
            t = limpio.strip().lower()
            if t in {"true", "si", "sí", "1"}:
                limpio = True
            elif t in {"false", "no", "0"}:
                limpio = False
            else:
                limpio = None
        if decision.get("respuesta_valida") and isinstance(limpio, bool):
            pendiente = (decision.get("pendiente_limpieza") or "").strip()
            if not limpio and not pendiente and not state.get("limpieza_pido_detalle"):
                decision["respuesta_valida"] = False
                decision["mensaje"] = (
                    "¿Qué quedó sin limpiar? "
                    "(tobos, paletas, jarras, licuadora, mesones o piso)."
                )
                decision["pedir_detalle_limpieza"] = True
                return decision
            decision["mensaje"] = None
            decision["_limpieza"] = {
                "estado": "ok",
                "limpio": limpio,
                "pendiente": None if limpio else (pendiente or "no se especificó"),
            }
            return decision
        decision["respuesta_valida"] = False
        if not (decision.get("mensaje") or "").strip():
            decision["mensaje"] = (
                "Responde **sí** o **no**. Si algo quedó sin limpiar, dime qué fue."
            )
        return decision

    if fase in {"hora_llegada", "hora_culminacion"}:
        llegada_min = None
        if fase == "hora_culminacion":
            llegada_min = parsear_hora_minutos(
                (state.get("answers") or {}).get("hora_llegada") or ""
            )
        mins = parsear_hora_minutos(texto, llegada_min=llegada_min)
        if mins is None:
            decision["respuesta_valida"] = False
            if not (decision.get("mensaje") or "").strip():
                ejemplo = "*7:00 am*" if fase == "hora_llegada" else "*12:40 pm*"
                decision["mensaje"] = f"Dime la hora. Ejemplo: {ejemplo}."
            return decision
        decision["respuesta_valida"] = True
        decision["mensaje"] = None
        decision["_minutos"] = mins
        return decision

    if fase == "batidas":
        n = extraer_entero_positivo(texto)
        if n is None:
            gb = decision.get("batidas")
            try:
                if isinstance(gb, bool) or gb is None:
                    gb = None
                else:
                    gb = int(gb)
            except (TypeError, ValueError):
                gb = None
            if gb and gb > 0 and re.search(rf"\b{gb}\b", _norm_es(texto)):
                n = gb
        if n is None or n <= 0:
            decision["respuesta_valida"] = False
            if not (decision.get("mensaje") or "").strip():
                decision["mensaje"] = (
                    "Dime cuántas batidas hicieron hoy, con un número "
                    "(las pesadas que pasó Margaret)."
                )
            return decision
        decision["respuesta_valida"] = True
        decision["mensaje"] = None
        decision["_batidas"] = n
        return decision

    if fase == "batidoras_dia":
        n_bat = parsear_batidoras_dia(texto)
        if n_bat is None:
            ultima = _ultima_linea(texto)
            if ultima and ultima != (texto or "").strip():
                n_bat = parsear_batidoras_dia(ultima)
        if n_bat is None:
            decision["respuesta_valida"] = False
            decision["mensaje"] = (
                "Dime cuántas batidoras trabajaron todo el día, con un número del 0 al "
                f"{NUM_BATIDORAS}. Si ninguna, escribe 0."
            )
            return decision
        decision["respuesta_valida"] = True
        decision["mensaje"] = None
        decision["_batidoras_dia"] = n_bat
        return decision

    if fase == "batidoras_parcial":
        horas = parsear_horas_parciales(texto)
        if horas is None:
            ultima = _ultima_linea(texto)
            if ultima and ultima != (texto or "").strip():
                horas = parsear_horas_parciales(ultima)
        if horas is None:
            decision["respuesta_valida"] = False
            decision["mensaje"] = (
                "No entendí. Si una trabajó 4 horas, escribe 4. "
                "Si fueron dos, una de 4 horas y otra de 2 horas y media, escribe 4 y 2,5. "
                "Si todas las que trabajaron hicieron el día entero, escribe NO."
            )
            return decision
        if _hay_marca_trabajo(state):
            trabajaron = _batidoras_que_trabajaron(state)
            if len(horas) > len(trabajaron):
                decision["respuesta_valida"] = False
                decision["mensaje"] = _MSG_MAS_HORAS_QUE_TRABAJARON
                return decision
        dia = (state.get("answers") or {}).get("batidoras_dia")
        if dia is None:
            dia = (state.get("answers") or {}).get("num_batidoras")
        try:
            dia = int(dia)
        except (TypeError, ValueError):
            dia = 0
        if dia + len(horas) > NUM_BATIDORAS:
            decision["respuesta_valida"] = False
            decision["mensaje"] = (
                f"En total no pueden ser más de {NUM_BATIDORAS} batidoras "
                "(las del día completo más las que trabajaron solo una parte)."
            )
            return decision
        if dia + len(horas) == 0 and not _hay_marca_trabajo(state):
            decision["respuesta_valida"] = False
            decision["mensaje"] = (
                "Tiene que haber trabajado al menos una batidora, todo el día o una parte. "
                "Si ninguna trabajó el día completo, dime las horas de la que sí trabajó."
            )
            return decision
        decision["respuesta_valida"] = True
        decision["mensaje"] = None
        decision["_horas_parciales"] = horas
        return decision

    return decision


# ================== HELPERS ==================
def _como_bool(valor) -> bool:
    """JSON a veces manda false como texto. bool("false") en Python es True."""
    if isinstance(valor, bool):
        return valor
    if isinstance(valor, (int, float)):
        return valor != 0
    if isinstance(valor, str):
        return valor.strip().lower() in {"true", "1", "si", "sí", "yes", "verdadero"}
    return False


def _texto_fuera_de_servicio(texto: str) -> bool:
    """
    La máquina no se usó hoy, dicho por la trabajadora.
    No basta con que el modelo lo marque: en la batidora 4 confundía
    la regla del prompt con la máquina y se saltaba una que sí trabajó.
    Un «no» suelto sí cuenta; «no está floja» o «apagado 12:00» no.
    """
    t = re.sub(r"\s+", " ", _norm_es(texto)).strip(" .,;:!")
    if not t:
        return False
    if re.fullmatch(r"(no|nop|nel|nope|nada|ninguna|ninguno)(\s+hoy)?", t):
        return True
    return bool(
        re.search(
            r"\bno\s+funcion\w*"
            r"|\bno\s+esta\s+en\s+(funcionamiento|uso|servicio)"
            r"|\bno\s+esta\s+trabajando\b"
            r"|\bno\s+se\s+enciend\w*"
            r"|\bno\s+se\s+prend\w*"
            r"|\bno\s+enciend\w*"
            r"|\bno\s+trabaj\w*\b(?!\s+(bien|mal|igual|parejo))"
            r"|\bno\s+se\s+uso\b(?!\s+(grasa|aceite|sal|agua|bien))"
            r"|\bno\s+la\s+us\w*"
            r"|\bno\s+lo\s+us\w*"
            r"|\bsin\s+uso\b"
            r"|\ben\s+reparacion\b"
            r"|\breparacion\b"
            r"|\bmantenimiento\b"
            r"|\bfuera\s+de\s+servicio\b"
            r"|\bno\s+sirve\b"
            r"|\bmecanico\b"
            r"|(?<!no )(?<!no esta )\bdanad[ao]s?\b"
            r"|(?<!no )se\s+dan\w*"
            r"|(?<!no )(?<!no esta )\bparad[ao]s?\b"
            r"|(?<!no )(?<!no esta )\brot[ao]s?\b"
            r"|(?<!no )(?:esta|quedo|queda|dejo|dejamos|sigue)\s+apagad[ao]s?\b",
            t,
        )
    )


def _mensaje_pide_horas_batida(mensaje: str) -> bool:
    """El validador ya pidió horas de encendido/apagado o tiempos de batida."""
    t = _norm_es(mensaje or "")
    if re.search(r"\bhoras?\b", t):
        return True
    return bool(re.search(r"\btiempos?\b", t) and re.search(r"\bbatid", t))


def _respuesta_trae_horas_y_batidas(texto: str) -> bool:
    """El checklist de apagado ya trae hora de inicio, hora de fin y tiempo de batida."""
    import unicodedata

    t = unicodedata.normalize("NFKC", texto or "")
    t = _norm_es(t)
    t = re.sub(r"\ba\s*\.?\s*m\.?\b|\bp\s*\.?\s*m\.?\b", " ", t)
    relojes = list(re.finditer(r"\b\d{1,2}\s*[:.]\s*\d{1,2}\b", t))
    palabras = list(
        re.finditer(
            r"\b(?:encend\w*|prend\w*|inicio\w*|empez\w*|arranc\w*"
            r"|apag\w*|termin\w*|fin"
            r"|paus\w*|paro|reparad\w*)\b",
            t,
        )
    )

    def _clase(palabra: str) -> str:
        if re.match(r"(?:paus\w*|paro|reparad\w*)$", palabra):
            return "pausa"
        if re.match(r"(?:apag\w*|termin\w*|fin)$", palabra):
            return "fin"
        return "inicio"

    def _mas_cercana(reloj, candidatas, tope):
        mejor = None
        for pal in candidatas:
            if pal.end() <= reloj.start():
                dist = reloj.start() - pal.end()
            elif pal.start() >= reloj.end():
                dist = pal.start() - reloj.end()
            else:
                dist = 0
            if tope is not None and dist > tope:
                continue
            clase = _clase(pal.group())
            if mejor is None or dist < mejor[0]:
                mejor = (dist, clase)
        return mejor

    tiene_inicio = False
    tiene_fin = False
    for rel in relojes:
        ini = t.rfind("\n", 0, rel.start()) + 1
        fin_linea = t.find("\n", rel.start())
        if fin_linea < 0:
            fin_linea = len(t)
        en_linea = [p for p in palabras if ini <= p.start() and p.end() <= fin_linea]
        # Una palabra de otra línea no gana a la de la línea del reloj.
        if en_linea:
            mejor = _mas_cercana(rel, en_linea, None)
        else:
            mejor = _mas_cercana(rel, palabras, 24)
        if mejor and mejor[1] == "inicio":
            tiene_inicio = True
        elif mejor and mejor[1] == "fin":
            tiene_fin = True
    if not (tiene_inicio and tiene_fin):
        return False
    if re.search(r"\bbatidas?\b", t):
        return True
    sabor = r"(?:normal|gourmet|clasica|batipop|sundae)\w*"
    return bool(
        re.search(rf"\b{sabor}\b.{{0,40}}\d+\s*minut", t)
        or re.search(rf"\d+\s*minut\w*.{{0,40}}\b{sabor}\b", t)
    )


def _vacio_o_basura(texto: str, tiene_media: bool) -> bool:
    t = (texto or "").strip()
    if tiene_media:
        return False
    if not t:
        return True
    return t.lower() in {".", "..", "...", "ok", "vale", "listo", "k", "ya", "-", "—"}
 
 
_RE_CANCELAR = re.compile(
    r"^(?:por favor |quiero |necesito )?"
    r"(?:cancelar|cancela|canelar|cancel|detener)"
    r"(?:\s+(?:el\s+)?reporte)?$"
    r"|^reporte cancelado$"
)


def _es_orden_cancelar(texto: str) -> bool:
    """Acepta cancelar, cancelar., **cancelar**, cancelar el reporte, cancela."""
    import unicodedata

    t = unicodedata.normalize("NFKC", texto or "")
    t = _norm_es(t)
    t = t.replace("*", " ").replace("_", " ").replace("`", " ")
    t = re.sub(r"[^\w\s]", " ", t)
    t = re.sub(r"\s+", " ", t).strip()
    return bool(_RE_CANCELAR.match(t))


def _parece_cancelar(content_lower: str) -> bool:
    return _es_orden_cancelar(content_lower)
 
 
def _tiene_media(message: discord.Message) -> bool:
    for att in message.attachments:
        ct = (att.content_type or "").lower()
        name = (att.filename or "").lower()
        if ct.startswith("video/") or ct.startswith("image/"):
            return True
        if name.endswith((".mp4", ".mov", ".webm", ".mkv", ".avi", ".jpg", ".jpeg", ".png", ".webp", ".gif")):
            return True
    return False
 
 
def _media_ids(message: discord.Message) -> list:
    """Identificadores estables del adjunto para detectar reuso."""
    ids = []
    for att in message.attachments:
        # filename + size es un proxy razonable; url cambia por expiry
        ids.append(f"{att.filename}|{att.size}")
    return ids
 
 
def _msg_inicio(tipo: str, user: discord.abc.User) -> str:
    base_cancel = (
        f"_Solo {user.display_name} puede responder este reporte._\n"
        f"_Escribe **cancelar** para detenerlo y empezar de cero. "
        f"Cualquiera en el canal puede cancelarlo._"
    )
    if tipo == "encendido_batidoras":
        return (
            f"**Reporte de Encendido de Batidoras iniciado** por {user.mention}\n\n"
            f"¿A qué hora se encendieron las batidoras?\n"
            f"(Si alguna no se enciende, lo dirás batidora por batidora.)\n\n"
            f"{base_cancel}"
        )
    if tipo == "funcionamiento_batidoras":
        return (
            f"**Reporte de Funcionamiento de Batidoras iniciado** por {user.mention}\n\n"
            f"**Batidora 1**\n\n{TXT_FUNCIONAMIENTO}\n\n{base_cancel}"
        )
    return (
        f"**Reporte de Apagado de Batidoras iniciado** por {user.mention}\n\n"
        f"**Batidora 1**\n\n{TXT_CHECKLIST_APAGADO}\n\n{base_cancel}"
    )
 
 
def _estado_inicial(tipo: str, user_id: int) -> dict:
    if tipo == "encendido_batidoras":
        return {
            "tipo": tipo,
            "user_id": user_id,
            "fase": "hora",
            "batidora": 1,
            "buffer": "",
            "answers": {},
            "videos_usados": [],
            "hora_global": None,
        }
    if tipo == "funcionamiento_batidoras":
        return {
            "tipo": tipo,
            "user_id": user_id,
            "fase": "funcionamiento",
            "batidora": 1,
            "buffer": "",
            "answers": {},
            "videos_usados": [],
            "hora_global": None,
        }
    # apagado
    return {
        "tipo": tipo,
        "user_id": user_id,
        "fase": "checklist",
        "batidora": 1,
        "buffer": "",
        "answers": {},
        "videos_usados": [],
        "hora_global": None,
        "pidio_horas_batida": False,
    }
 
 
async def _iniciar(channel, user: discord.abc.User, tipo: str):
    channel_id = str(channel.id)
    if channel_id in conversation_state:
        dueño = conversation_state[channel_id]["user_id"]
        await channel.send(
            f"Ya hay un reporte de batidoras en curso (iniciado por <@{dueño}>). "
            f"Escribe **cancelar** en este canal para borrarlo y empezar de cero."
        )
        return
    conversation_state[channel_id] = _estado_inicial(tipo, user.id)
    await channel.send(_msg_inicio(tipo, user))
 
 
def _texto_checklist_para(state: dict) -> str:
    bat = state["batidora"]
    if state["tipo"] == "encendido_batidoras":
        return f"**Batidora {bat}**\n\n{TXT_CHECKLIST_ENCENDIDO}"
    if state["tipo"] == "apagado_batidoras":
        return f"**Batidora {bat}**\n\n{TXT_CHECKLIST_APAGADO}"
    return f"**Batidora {bat}**\n\n{TXT_FUNCIONAMIENTO}"
 
 
async def _ir_siguiente_batidora_o_fin(message: discord.Message, state: dict):
    bat = state["batidora"]
    tipo = state["tipo"]
 
    if bat < NUM_BATIDORAS:
        state["batidora"] = bat + 1
        state["buffer"] = ""
        if tipo == "apagado_batidoras":
            state["pidio_horas_batida"] = False
        if tipo == "funcionamiento_batidoras":
            state["fase"] = "funcionamiento"
            await message.channel.send(
                f"**Batidora {state['batidora']}**\n\n{TXT_FUNCIONAMIENTO}"
            )
        else:
            state["fase"] = "checklist"
            await message.channel.send(_texto_checklist_para(state))
        return
 
    if tipo == "apagado_batidoras" and state.get("fase") not in FASES_CIERRE_APAGADO:
        state["buffer"] = ""
        state["fase"] = "agua_sal"
        await message.channel.send(
            "Listo con las 5 batidoras. Ahora van las preguntas del cierre, para todas juntas.\n\n"
            + PREGUNTAS_CIERRE["agua_sal"]
        )
        return

    await _finalizar_reporte(message, state)


async def _finalizar_reporte(message: discord.Message, state: dict):
    channel_id = str(message.channel.id)
    tipo = state["tipo"]
    nombres = {
        "encendido_batidoras": "Encendido de Batidoras",
        "apagado_batidoras": "Apagado de Batidoras",
        "funcionamiento_batidoras": "Funcionamiento de Batidoras",
    }
    await message.channel.send(
        f"✅ **Reporte de {nombres.get(tipo, 'Batidoras')} completado.** ¡Gracias!\n"
        f"_Respondido por <@{state['user_id']}>._"
    )
    print(f"[BATIDORAS OK] tipo={tipo} answers={json.dumps(state['answers'], ensure_ascii=False)}")
    del conversation_state[channel_id]


async def _cerrar_apagado(message: discord.Message, state: dict):
    calc = calcular_tiempo_por_batida(
        state["answers"].get("hora_llegada") or "",
        state["answers"].get("hora_culminacion") or "",
        state["answers"].get("batidas"),
        num_batidoras=state["answers"].get("batidoras_dia"),
        horas_parciales=state["answers"].get("batidoras_parciales"),
    )
    guardado = {"ok": bool(calc.get("ok"))}
    if calc.get("ok"):
        guardado.update(
            {
                "llegada_24h": minutos_a_hhmm(calc["llegada_min"]),
                "culminacion_24h": minutos_a_hhmm(calc["culminacion_min"]),
                "total_min": calc["total_min"],
                "batidas": calc["batidas"],
                "batidoras_dia": calc.get("batidoras_dia", calc.get("num_batidoras")),
                "horas_parciales": calc.get("horas_parciales", []),
                "n_ef": (
                    float(f"{calc['n_ef']:.1f}") if calc.get("n_ef") is not None else None
                ),
                "num_batidoras": calc.get("num_batidoras"),
                "promedio_min": round(calc["promedio"], 1),
                "meta_min": calc.get("meta", META_MIN_POR_BATIDA),
                "cumplio": bool(calc["cumplio"]),
            }
        )
    else:
        guardado["motivo"] = calc.get("mensaje")
    state["answers"]["calculo_tiempo"] = guardado
    await message.channel.send(formatear_calculo_batidas(calc))
    await message.channel.send(
        formatear_resumen_agua_sal(state["answers"].get("agua_sal_cambios") or [])
        + "\n"
        + formatear_resumen_limpieza(
            bool(state["answers"].get("limpio")),
            state["answers"].get("limpieza_pendiente"),
        )
    )
    await _finalizar_reporte(message, state)


def _hay_marca_trabajo(state: dict) -> bool:
    tipo = state.get("tipo") or ""
    answers = state.get("answers") or {}
    return any(
        f"{tipo}_bat{n}_trabajo" in answers for n in range(1, NUM_BATIDORAS + 1)
    )


def _batidoras_que_trabajaron(state: dict) -> list[int]:
    tipo = state.get("tipo") or ""
    answers = state.get("answers") or {}
    return [
        n
        for n in range(1, NUM_BATIDORAS + 1)
        if answers.get(f"{tipo}_bat{n}_trabajo") == "si"
    ]


def _lista_la(nums: list[int]) -> str:
    partes = [f"la {n}" for n in nums]
    if len(partes) <= 1:
        return partes[0] if partes else ""
    if len(partes) == 2:
        return f"{partes[0]} y {partes[1]}"
    return ", ".join(partes[:-1]) + " y " + partes[-1]


def _pregunta_batidoras_parcial(nums: list[int]) -> str:
    if len(nums) == 1:
        cierre = "Si esa hizo el día entero, escribe NO."
    else:
        cierre = "Si todas hicieron el día entero, escribe NO."
    return (
        f"De las que sí trabajaron hoy ({_lista_la(nums)}): si alguna no hizo el día entero, "
        "escribe solo las horas que sí trabajó. Si una trabajó 4 horas, escribe 4. "
        "Si fueron dos, una de 4 horas y otra de 2 horas y media, escribe 4 y 2,5. "
        f"{cierre}"
    )


_MSG_MAS_HORAS_QUE_TRABAJARON = (
    "Hay más horas que batidoras que trabajaron hoy. "
    "Escribe solo las de las que no hicieron el día entero, o NO si todas lo hicieron."
)


async def _avanzar_cierre_apagado(
    message: discord.Message,
    state: dict,
    buffer_completo: str,
    decision: dict,
):
    fase = state["fase"]
    if fase == "agua_sal":
        agua = decision.get("_agua") or parsear_agua_sal(buffer_completo)
        state["answers"]["agua_sal"] = buffer_completo
        state["answers"]["agua_sal_cambios"] = agua.get("cambios") or []
    elif fase == "limpieza":
        ev = decision.get("_limpieza") or evaluar_limpieza(buffer_completo, True)
        state["answers"]["limpieza"] = buffer_completo
        state["answers"]["limpio"] = bool(ev.get("limpio"))
        state["answers"]["limpieza_pendiente"] = ev.get("pendiente")
    elif fase == "hora_llegada":
        mins = decision.get("_minutos")
        if mins is None:
            mins = parsear_hora_minutos(buffer_completo)
        state["answers"]["hora_llegada"] = buffer_completo
        state["answers"]["hora_llegada_24h"] = (
            minutos_a_hhmm(mins) if mins is not None else None
        )
    elif fase == "batidas":
        n = decision.get("_batidas")
        if n is None:
            n = extraer_entero_positivo(buffer_completo)
        state["answers"]["batidas_texto"] = buffer_completo
        state["answers"]["batidas"] = n
    elif fase == "hora_culminacion":
        llegada_min = parsear_hora_minutos(state["answers"].get("hora_llegada") or "")
        mins = decision.get("_minutos")
        if mins is None:
            mins = parsear_hora_minutos(buffer_completo, llegada_min=llegada_min)
        state["answers"]["hora_culminacion"] = buffer_completo
        state["answers"]["hora_culminacion_24h"] = (
            minutos_a_hhmm(mins) if mins is not None else None
        )
    elif fase == "batidoras_dia":
        state["answers"]["batidoras_dia_texto"] = buffer_completo
        state["answers"]["batidoras_dia"] = decision.get("_batidoras_dia")
        state["answers"]["num_batidoras"] = decision.get("_batidoras_dia")
    elif fase == "batidoras_parcial":
        horas = decision.get("_horas_parciales") or []
        if _hay_marca_trabajo(state):
            trabajaron = _batidoras_que_trabajaron(state)
            dia = len(trabajaron) - len(horas)
            if dia < 0:
                state["buffer"] = buffer_completo
                await message.channel.send(_MSG_MAS_HORAS_QUE_TRABAJARON)
                return
            state["answers"]["batidoras_dia"] = dia
            state["answers"]["num_batidoras"] = dia
        state["answers"]["batidoras_parcial_texto"] = buffer_completo
        state["answers"]["batidoras_parciales"] = horas
        state["buffer"] = ""
        await _cerrar_apagado(message, state)
        return

    state["buffer"] = ""
    if fase == "hora_culminacion":
        trabajaron = _batidoras_que_trabajaron(state)
        if not trabajaron:
            state["answers"]["batidoras_dia"] = 0
            state["answers"]["num_batidoras"] = 0
            state["answers"]["batidoras_parciales"] = []
            await _cerrar_apagado(message, state)
            return
        state["fase"] = "batidoras_parcial"
        await message.channel.send(_pregunta_batidoras_parcial(trabajaron))
        return
    orden = list(FASES_CIERRE_APAGADO)
    state["fase"] = orden[orden.index(fase) + 1]
    await message.channel.send(PREGUNTAS_CIERRE[state["fase"]])
 
 
# ================== SLASH COMMANDS ==================
@bot.tree.command(
    name="reporte-encendido-batidoras",
    description="Inicia el Reporte de Encendido de Batidoras",
)
async def slash_encendido(interaction: discord.Interaction):
    await interaction.response.defer(ephemeral=True)
    await _iniciar(interaction.channel, interaction.user, "encendido_batidoras")
    try:
        await interaction.followup.send("Reporte de encendido iniciado en el canal.", ephemeral=True)
    except Exception:
        pass
 
 
@bot.tree.command(
    name="reporte-funcionamiento-batidoras",
    description="Inicia el Reporte de Funcionamiento de Batidoras",
)
async def slash_funcionamiento(interaction: discord.Interaction):
    await interaction.response.defer(ephemeral=True)
    await _iniciar(interaction.channel, interaction.user, "funcionamiento_batidoras")
    try:
        await interaction.followup.send("Reporte de funcionamiento iniciado en el canal.", ephemeral=True)
    except Exception:
        pass
 
 
@bot.tree.command(
    name="reporte-apagado-batidoras",
    description="Inicia el Reporte de Apagado de Batidoras",
)
async def slash_apagado(interaction: discord.Interaction):
    await interaction.response.defer(ephemeral=True)
    await _iniciar(interaction.channel, interaction.user, "apagado_batidoras")
    try:
        await interaction.followup.send("Reporte de apagado iniciado en el canal.", ephemeral=True)
    except Exception:
        pass


@bot.tree.command(
    name="cancelar-reporte-batidoras",
    description="Borra el reporte de batidoras en curso en este canal",
)
async def slash_cancelar(interaction: discord.Interaction):
    channel_id = str(interaction.channel.id)
    habia = channel_id in conversation_state
    conversation_state.pop(channel_id, None)
    parent = getattr(interaction.channel, "parent_id", None)
    if parent:
        habia = conversation_state.pop(str(parent), None) is not None or habia
    if habia:
        await interaction.response.send_message(
            "✅ Reporte de batidoras cancelado. Ya pueden empezar uno nuevo."
        )
    else:
        await interaction.response.send_message(
            "No hay un reporte de batidoras en curso en este canal.",
            ephemeral=True,
        )
 
 
@bot.event
async def on_ready():
    print(f"✅ Bot conectado como {bot.user}")
    try:
        synced = await bot.tree.sync()
        print(f"✅ {len(synced)} slash commands sincronizados")
    except Exception as e:
        print(f"❌ Error al sincronizar comandos: {e}")
        traceback.print_exc()
 
 
@bot.event
async def on_message(message: discord.Message):
    if message.author.bot:
        return
 
    content_lower = (message.content or "").strip().lower()
    channel_id = str(message.channel.id)
    state = conversation_state.get(channel_id)
 
    # Cancelar: cualquiera en el canal, y siempre respondemos.
    # Antes, si no eras quien lo abrió, "cancelar" se ignoraba en silencio.
    if _es_orden_cancelar(message.content):
        habia = conversation_state.pop(channel_id, None) is not None
        parent = getattr(message.channel, "parent_id", None)
        if parent:
            habia = conversation_state.pop(str(parent), None) is not None or habia
        if habia:
            await message.channel.send(
                "✅ Reporte de batidoras cancelado. Ya pueden empezar uno nuevo."
            )
        else:
            await message.channel.send(
                "No hay un reporte de batidoras en curso en este canal."
            )
        return
 
    # Inicio por texto
    inicios = {
        "reporte de encendido de batidoras": "encendido_batidoras",
        "iniciar reporte de encendido de batidoras": "encendido_batidoras",
        "reporte de funcionamiento de batidoras": "funcionamiento_batidoras",
        "iniciar reporte de funcionamiento de batidoras": "funcionamiento_batidoras",
        "reporte de apagado de batidoras": "apagado_batidoras",
        "iniciar reporte de apagado de batidoras": "apagado_batidoras",
    }
    if content_lower in inicios:
        await _iniciar(message.channel, message.author, inicios[content_lower])
        return
 
    if not state:
        return
 
    # Solo el dueño avanza el reporte
    if message.author.id != state["user_id"]:
        return
 
    await manejar_respuesta(message)
 
 
# ================== GROK ==================
async def consultar_grok(
    state: dict,
    respuesta_nueva: str,
    tiene_media: bool,
) -> dict:
    """
    Devuelve:
      respuesta_valida: bool
      es_fuera_de_servicio: bool   # no funciona / reparación / no se usó
      mensaje: str | null
      En las fases finales del apagado, también agua_sal_cambios, limpio,
      pendiente_limpieza, hora (HH:MM) y batidas. El promedio no lo calcula el modelo.
    """
    tipo = state["tipo"]
    fase = state["fase"]
    bat = state["batidora"]
    buffer = state.get("buffer") or ""
 
    if fase == "hora":
        contexto_pregunta = (
            "Pregunta: ¿A qué hora se encendieron las batidoras?\n"
            "Válido: una hora o varias (ej. '7:20', 'La 3 a las 7:00 las demás a las 7:20').\n"
            "Inválido: punto, vacío, sin ninguna hora."
        )
    elif fase == "video":
        contexto_pregunta = (
            f"Fase: VIDEO del piñón de la batidora {bat}.\n"
            "Si hay video/imagen adjunta → válido.\n"
            "Si solo texto sin media → inválido. Mensaje: pide el video del piñón.\n"
            "No evalúes checklist aquí."
        )
    elif fase == "funcionamiento":
        contexto_pregunta = f"""
Fase: FUNCIONAMIENTO batidora {bat}.
Pide: temperatura del cabezote + si raspa bien la mezcla.
- Válido: temp (número o rango) + raspando sí/no o equivalente.
- Válido fuera de servicio: "no funciona", "no está en uso", "apagada", "en reparación".
- NO exijas copiar la pregunta. NO digas "confirma el encendido".
- Español de planta informal OK.
"""
    elif fase == "agua_sal":
        contexto_pregunta = """
Fase: AGUA SAL, una sola vez en todo el reporte (NO por batidora).
Pregunta: ¿Le cambiaron el agua sal a alguna batidora hoy?
Válido:
- "no", "ninguna", "no se cambió" → respuesta_valida true y agua_sal_cambios [].
- "sí" más al menos una batidora del 1 al 5.
  Ejemplo: "sí, la 2 una vez y la 4 dos veces"
  → agua_sal_cambios [{"batidora": 2, "veces": 1}, {"batidora": 4, "veces": 2}].
  Si no dicen las veces, veces=1.
Inválido:
- vacío, ".", irrelevante.
- "sí" sin ningún número de batidora. En mensaje pide SOLO los números (1 a 5) y las veces.
  No vuelvas a pedir el sí/no.
NO pidas datos que ya estén en el buffer. Español informal y typos OK.
hora=null, batidas=null, limpio=null.
"""
    elif fase == "limpieza":
        ya_detalle = bool(state.get("limpieza_pido_detalle"))
        contexto_pregunta = f"""
Fase: LIMPIEZA del área de producción, una sola vez (NO por batidora).
Válido: "sí" / "todo limpio" → limpio true, pendiente_limpieza null.
Válido: "no" y qué quedó sin limpiar → limpio false y pendiente_limpieza con ese texto.
Si dijeron "no" sin decir qué, y ya_se_pidio_el_detalle es false: respuesta_valida false
y el mensaje pide SOLO qué quedó (tobos, paletas, jarras, licuadora, mesones o piso).
Si ya_se_pidio_el_detalle es true: acepta esta respuesta aunque no detallen. limpio false.
ya_se_pidio_el_detalle: {ya_detalle}
Inválido: vacío, ".", irrelevante.
No pidas de nuevo lo que ya está en el buffer. Español informal OK.
"""
    elif fase == "hora_llegada":
        contexto_pregunta = """
Fase: HORA DE LLEGADA a la fábrica, una sola vez.
Válido si hay una hora (7, 7:00, 7am, 7:00 am, 7 de la mañana).
hora en 24h "HH:MM" (7am → "07:00", 1:15 pm → "13:15").
Inválido: sin ninguna hora, vacío, ".", irrelevante.
No calcules duraciones. Español informal OK.
"""
    elif fase == "batidas":
        contexto_pregunta = """
Fase: BATIDAS totales del día (pesadas que pasó Margaret). Una sola vez.
Válido si hay un entero positivo: "12", "doce", "hicimos 12".
batidas = ese entero.
Inválido: sin número, cero, negativo, vacío, ".", irrelevante.
No calcules promedios. Español informal OK.
"""
    elif fase == "hora_culminacion":
        llegada_txt = (state.get("answers") or {}).get("hora_llegada") or ""
        llegada_24 = (state.get("answers") or {}).get("hora_llegada_24h") or ""
        contexto_pregunta = f"""
Fase: HORA DE CULMINACIÓN de todo el trabajo, incluida la limpieza. Una sola vez.
Válido si hay una hora.
hora en 24h "HH:MM".
Llegada ya reportada: "{llegada_txt}" ({llegada_24}).
Si la hora NO trae am/pm y quedaría antes de la llegada, asume pm
(1:15 con llegada 07:00 → "13:15"; 12:40 con llegada 07:00 → "12:40").
NO calcules el promedio ni la duración: solo extrae la hora.
Inválido: sin hora, vacío, ".", irrelevante.
Español informal OK. No pidas la hora si ya está en el buffer.
"""
    elif tipo == "encendido_batidoras":
        contexto_pregunta = f"""
Fase: CHECKLIST DE ENCENDIDO batidora {bat}.
Pide estado de: correas, chaveta, grasa/piñón, protección rodamiento, agua sal, ajuste piñón, dientes (completos o cuántos faltan), movimiento tambor.
REGLAS:
- NO es una pregunta de "¿está encendida?". Es revisión de estado ANTES/AL encender.
- NUNCA digas "te falta confirmar el encendido".
- Respuesta natural con varios puntos del checklist ES válida aunque no cubra el 100% palabra por palabra.
- Si reporta problemas (falta diente, grasa, correa floja) SIGUE siendo válida: es información útil, no un rechazo.
- Válido fuera de servicio: "no está en funcionamiento", "en reparación", "no se enciende", "batidora X no trabaja".
- "Todo bien" corto es débil: si es muy corto sin detalle, pide al menos 2-3 puntos del checklist O que diga si no funciona.
- Si el buffer + respuesta nueva ya tienen info suficiente de estado → válido.
- Inválido: solo ".", vacío, irrelevante.
- Sé razonable, no legalista.
"""
    else:  # apagado checklist
        contexto_pregunta = f"""
Fase: CHECKLIST DE APAGADO batidora {bat}.
Pide: dientes del piñón (completos o cuántos faltan, NO solo "igual"), ajuste del piñón y grasa, cuchilla y protección del rodamiento, nivel de agua sal (solo el nivel; si la cambiaron se pregunta al final del reporte, no aquí), hora de encendido y de apagado con tramos si se apagó y se prendió, tiempos aproximados de batida.
REGLAS:
- Acepta respuestas de planta incompletas al 100% si traen lo esencial: estado del piñón/protección + horas + algún tiempo de batida.
- "Dientes igual" es aceptable si además trae horas y protección; si puedes, en mensaje (solo si inválida) pide especificar si faltan dientes.
- Válido fuera de servicio: "no funcionó", "no está en funcionamiento", "no se usó hoy".
- NO exijas cantidad exacta de "colores batidos" si no la dieron pero sí tiempos y horas.
- NO pidas si cambiaron el agua sal en esta fase.
- NO entres en bucle pidiendo lo que ya está en el buffer.
- Inválido: solo "." o basura.
"""
 
    system_prompt = """
Eres validador de reportes de batidoras en una fábrica de helados.
Responde ÚNICAMENTE JSON:
{
  "respuesta_valida": true o false,
  "es_fuera_de_servicio": true o false,
  "mensaje": null o "texto corto pidiendo SOLO lo que falta"
}
 
Principios (sin numerar: la batidora 4 no es la regla 4):
- Evalúa si la INFORMACIÓN esencial está (buffer + respuesta nueva), no si la frase es perfecta.
- Typos y español informal OK ("se pagado", "hechar grasa", "iso").
- es_fuera_de_servicio=true SOLO si el texto dice que no funciona, está en reparación, no se usó o no se encendió.
- Si es_fuera_de_servicio y se entiende → respuesta_valida=true.
- Nunca uses el mensaje genérico "Tu mensaje está incompleto" sin decir qué falta.
- Nunca pidas "confirmar el encendido" en la fase de checklist de estado.
- temperature-level: sé práctico para operarios de planta, no un auditor legal.
- El número de la batidora (1, 2, 3, 4 o 5) NO cambia estas reglas.
 
Errores reales que DEBES evitar:
- Rechazar un checklist detallado (correas, grasa, dientes, agua sal) como "incompleto".
- Aceptar un punto "." como respuesta.
- Confundir checklist de estado con confirmación de encendido.
- Pedir video cuando dijeron que la máquina no funciona (eso lo maneja el código con es_fuera_de_servicio).
- Exigir copiar toda la lista del prompt.
"""
    if fase in FASES_CIERRE_APAGADO:
        system_prompt = _SYSTEM_PROMPT_CIERRE
 
    user_content = f"""
Tipo de reporte: {tipo}
Fase actual: {fase}
Batidora actual: {bat}
Tiene_media_en_este_mensaje: {tiene_media}
 
{contexto_pregunta}
 
BUFFER de la misma fase (intentos previos):
\"\"\"{buffer or "(vacío)"}\"\"\"
 
Respuesta NUEVA:
\"\"\"{respuesta_nueva}\"\"\"
 
Evalúa BUFFER + respuesta nueva juntos.
"""
 
    try:
        response = client.chat.completions.create(
            model="grok-4-1-fast",
            messages=[
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_content},
            ],
            temperature=0.0,
            response_format={"type": "json_object"},
        )
        data = json.loads(response.choices[0].message.content)
        limpio = data.get("limpio")
        if isinstance(limpio, str):
            tlim = limpio.strip().lower()
            if tlim in {"true", "si", "sí", "1"}:
                limpio = True
            elif tlim in {"false", "no", "0"}:
                limpio = False
            else:
                limpio = None
        elif not isinstance(limpio, bool):
            limpio = None
        batidas_n = data.get("batidas")
        if isinstance(batidas_n, bool) or batidas_n is None:
            batidas_n = None
        else:
            try:
                batidas_n = int(batidas_n)
            except (TypeError, ValueError):
                batidas_n = None
        return {
            "respuesta_valida": _como_bool(data.get("respuesta_valida", False)),
            "es_fuera_de_servicio": _como_bool(data.get("es_fuera_de_servicio", False)),
            "mensaje": data.get("mensaje"),
            "agua_sal_cambios": data.get("agua_sal_cambios"),
            "limpio": limpio,
            "pendiente_limpieza": data.get("pendiente_limpieza"),
            "hora": data.get("hora"),
            "batidas": batidas_n,
        }
    except Exception as e:
        print(f"Error al consultar Grok: {e}")
        traceback.print_exc()
        if _vacio_o_basura(respuesta_nueva, tiene_media):
            return {
                "respuesta_valida": False,
                "es_fuera_de_servicio": False,
                "mensaje": "Escribe la respuesta con datos (no uses solo un punto).",
            }
        # Fail-open con texto real
        return {
            "respuesta_valida": True,
            "es_fuera_de_servicio": _texto_fuera_de_servicio(respuesta_nueva),
            "mensaje": None,
        }
 
 
# ================== ¿TRABAJÓ HOY? (ANTES DEL VIDEO) ==================
def _motivo_corto(texto: str) -> str:
    t = re.sub(r"\s+", " ", (texto or "").strip())
    if not t:
        return "No, está en reparación o parada"
    if len(t) > 180:
        return t[:177] + "…"
    return t


def _respuesta_si_trabajo(texto: str) -> bool:
    if _texto_fuera_de_servicio(texto):
        return False
    t = re.sub(r"\s+", " ", _norm_es(texto)).strip(" .,;:!")
    return bool(
        re.fullmatch(
            r"(si|sip|sep|simon|claro|si trabajo|si trabajo hoy|si trabaj[oó])",
            t,
        )
    )


class _Envio:
    """Para reutilizar _ir_siguiente cuando el origen es un botón."""

    def __init__(self, channel):
        self.channel = channel


async def _registrar_fuera_y_seguir(channel, state: dict, motivo: str):
    tipo = state["tipo"]
    bat = state["batidora"]
    motivo = _motivo_corto(motivo)
    state["answers"][f"{tipo}_bat{bat}_checklist"] = (
        state["answers"].get(f"{tipo}_bat{bat}_checklist") or motivo
    )
    state["answers"][f"{tipo}_bat{bat}_trabajo"] = "no"
    state["answers"][f"{tipo}_bat{bat}_video"] = (
        f"N/A — fuera de servicio / no usada: {motivo}"
    )
    state["buffer"] = ""
    await channel.send(
        f"Batidora {bat} marcada como **no en uso / fuera de servicio** "
        f"({motivo}). No pido video. Siguiente…"
    )
    await _ir_siguiente_batidora_o_fin(_Envio(channel), state)


async def _pedir_video(channel, state: dict):
    bat = state["batidora"]
    state["fase"] = "video"
    state["buffer"] = ""
    state["answers"][f"{state['tipo']}_bat{bat}_trabajo"] = "si"
    await channel.send(TXT_VIDEO.format(bat=bat))


async def _pedir_pregunta_trabajo(channel, state: dict):
    bat = state["batidora"]
    state["fase"] = "trabajo_hoy"
    state["buffer"] = ""
    await channel.send(
        f"¿La **batidora {bat}** trabajó hoy?",
        view=TrabajoHoyView(str(channel.id), bat),
    )


class TrabajoHoyView(discord.ui.View):
    """Sí pide el video. No la deja fuera de servicio y pasa a la siguiente."""

    def __init__(self, channel_id: str, bat: int):
        super().__init__(timeout=None)
        self.channel_id = str(channel_id)
        self.bat = int(bat)
        si = discord.ui.Button(
            label="Sí, trabajó",
            style=discord.ButtonStyle.success,
            custom_id=f"bat-trabajo:{self.channel_id}:{bat}:si",
        )
        no = discord.ui.Button(
            label="No, está en reparación o parada",
            style=discord.ButtonStyle.danger,
            custom_id=f"bat-trabajo:{self.channel_id}:{bat}:no",
        )
        si.callback = self._si
        no.callback = self._no
        self.add_item(si)
        self.add_item(no)

    async def _si(self, interaction: discord.Interaction):
        await self._resolver(interaction, True)

    async def _no(self, interaction: discord.Interaction):
        await self._resolver(interaction, False)

    async def _resolver(self, interaction: discord.Interaction, trabajo: bool):
        channel = interaction.channel
        cid = str(channel.id)
        state = conversation_state.get(cid)
        if (
            not state
            or state.get("fase") != "trabajo_hoy"
            or int(state.get("batidora") or 0) != self.bat
        ):
            await interaction.response.send_message(
                "Esa pregunta ya no está activa.", ephemeral=True
            )
            return
        if interaction.user.id != state["user_id"]:
            await interaction.response.send_message(
                "Solo quien abrió el reporte puede responder.", ephemeral=True
            )
            return
        for child in self.children:
            child.disabled = True
        try:
            await interaction.response.edit_message(view=self)
        except Exception:
            if not interaction.response.is_done():
                await interaction.response.defer()
        if trabajo:
            await _pedir_video(channel, state)
        else:
            await _registrar_fuera_y_seguir(
                channel, state, "No, está en reparación o parada"
            )


# ================== MANEJO ==================
async def manejar_respuesta(message: discord.Message):
    channel_id = str(message.channel.id)
    state = conversation_state.get(channel_id)
    if not state:
        return
 
    texto = (message.content or "").strip()
    tiene_media = _tiene_media(message)
    fase = state["fase"]
    bat = state["batidora"]
    tipo = state["tipo"]
 
    # ---- FASE VIDEO: si el texto dice que no trabaja, no seguir pidiendo el video ----
    if fase == "video":
        dicho = ((state.get("buffer") or "") + "\n" + texto).strip()
        if not tiene_media and _texto_fuera_de_servicio(dicho):
            await _registrar_fuera_y_seguir(message.channel, state, dicho)
            return
        if not tiene_media:
            if _vacio_o_basura(texto, False):
                await message.channel.send(
                    f"Necesito el **video del piñón de la batidora {bat}**, no un punto. "
                    f"Graba y envíalo aquí."
                )
            else:
                await message.channel.send(
                    f"Anota eso, pero aún falta el **video del piñón de la batidora {bat}**. "
                    f"Si no trabajó, escribe *en reparación* o *no* y seguimos sin video."
                )
                if texto:
                    state["buffer"] = ((state.get("buffer") or "") + "\n" + texto).strip()
            return
 
        # Detectar reuso del mismo archivo
        ids = _media_ids(message)
        reusado = [i for i in ids if i in state.get("videos_usados", [])]
        if reusado:
            await message.channel.send(
                f"⚠️ Ese video/archivo ya se usó en otra batidora. "
                f"Envía un **video nuevo del piñón de la batidora {bat}**."
            )
            return
 
        # Video OK
        try:
            await message.add_reaction("✅")
        except Exception:
            pass
 
        key = f"{tipo}_bat{bat}_video"
        state["answers"][key] = {
            "archivos": ids,
            "nota": texto or state.get("buffer") or "",
        }
        state["videos_usados"].extend(ids)
        state["buffer"] = ""
        await _ir_siguiente_batidora_o_fin(message, state)
        return
 
    if fase == "trabajo_hoy":
        if _respuesta_si_trabajo(texto):
            try:
                await message.add_reaction("✅")
            except Exception:
                pass
            await _pedir_video(message.channel, state)
            return
        if _texto_fuera_de_servicio(texto):
            try:
                await message.add_reaction("✅")
            except Exception:
                pass
            await _registrar_fuera_y_seguir(message.channel, state, texto)
            return
        await message.channel.send(
            "Responde **Sí** o **No** con los botones, o escribe *sí* / *no* / *en reparación*."
        )
        await _pedir_pregunta_trabajo(message.channel, state)
        return

    if fase == "horas_batida":
        if _texto_fuera_de_servicio(texto):
            try:
                await message.add_reaction("✅")
            except Exception:
                pass
            await _registrar_fuera_y_seguir(message.channel, state, texto)
            return
        if _vacio_o_basura(texto, tiene_media) or (tiene_media and not texto):
            await message.channel.send(PREGUNTA_HORAS_BATIDA)
            return
        try:
            await message.add_reaction("✅")
        except Exception:
            pass
        state["answers"][f"{tipo}_bat{bat}_horas"] = texto
        await _pedir_video(message.channel, state)
        return

    # ---- Prefiltro basura (no video) ----
    if _vacio_o_basura(texto, tiene_media):
        # En limpieza, el segundo intento cuenta aunque sea corto ("ok", "no").
        segunda_limpieza = (
            fase == "limpieza"
            and state.get("limpieza_pido_detalle")
            and (texto or "").strip().lower() not in {"", ".", "..", "...", "-", "—"}
        )
        if not segunda_limpieza:
            if fase in FASES_CIERRE_APAGADO:
                await message.channel.send(
                    "Escribe la respuesta con datos (no uses solo un punto)."
                )
            else:
                await message.channel.send(
                    "Escribe la respuesta con datos (no uses solo un punto). "
                    "Si la batidora no funciona, dilo con palabras: *no está en funcionamiento*."
                )
            return

    # Media en fase checklist no sustituye el texto del checklist
    # (el video se pide después). Si mandan solo media en checklist, avisar.
    if tiene_media and not texto and fase in {"checklist", "hora", "funcionamiento"}:
        await message.channel.send(
            "Primero escribe el **estado/datos** en texto. "
            "El video del piñón te lo pediré en el siguiente paso (si la máquina está en uso)."
        )
        return

    if tiene_media and not texto and fase in FASES_CIERRE_APAGADO:
        await message.channel.send(
            "Escribe la respuesta en texto (sí o no, la hora o el número)."
        )
        return

    # Cierre (agua sal, limpieza, horas, batidas): solo código.
    # Un «no» aquí no es «la máquina no trabaja» y no pasa por el modelo.
    if fase in FASES_CIERRE_APAGADO:
        buffer_prev = state.get("buffer") or ""
        buffer_completo = (buffer_prev + "\n" + texto).strip() if buffer_prev else texto
        decision = _combinar_decision_cierre(state, buffer_completo, {})
        if not decision.get("respuesta_valida", False):
            state["buffer"] = buffer_completo
            msg = decision.get("mensaje") or "Falta un dato. Completa solo lo que falta."
            await message.channel.send(msg)
            return
        try:
            await message.add_reaction("✅")
        except Exception:
            pass
        await _avanzar_cierre_apagado(message, state, buffer_completo, decision)
        return
 
    respuesta_para_ia = texto
    if tiene_media:
        nombres = ", ".join(a.filename for a in message.attachments)
        respuesta_para_ia = f"{texto}\n[Adjuntos: {nombres}]".strip()
 
    buffer_prev = state.get("buffer") or ""
    buffer_completo = (buffer_prev + "\n" + texto).strip() if buffer_prev else texto
 
    decision = await consultar_grok(state, respuesta_para_ia, tiene_media)

    if fase in FASES_CIERRE_APAGADO:
        decision = _combinar_decision_cierre(state, buffer_completo, decision)

    if not decision.get("respuesta_valida", False):
        state["buffer"] = buffer_completo
        if decision.get("pedir_detalle_limpieza"):
            state["limpieza_pido_detalle"] = True
        msg = decision.get("mensaje") or "Falta un dato. Completa solo lo que falta."
        # Neutralizar genéricos tóxicos
        if msg.strip().lower() in {
            "tu mensaje está incompleto.",
            "tu mensaje está incompleto",
            "tu respuesta está incompleta. di exactamente lo que se te pidió.",
            "responde completo lo que se te preguntó.",
        }:
            msg = "Me falta un dato concreto. Complétalo en un mensaje más (o di si la batidora no funciona)."
        if (
            tipo == "apagado_batidoras"
            and fase == "checklist"
            and _mensaje_pide_horas_batida(msg)
        ):
            state["pidio_horas_batida"] = True
        await message.channel.send(msg)
        return
 
    # ===== Válida =====
    try:
        await message.add_reaction("✅")
    except Exception:
        pass
 
    if fase in FASES_CIERRE_APAGADO:
        await _avanzar_cierre_apagado(message, state, buffer_completo, decision)
        return

    # --- Hora global (solo encendido) ---
    if fase == "hora":
        state["hora_global"] = buffer_completo
        state["answers"]["hora_encendido"] = buffer_completo
        state["buffer"] = ""
        state["fase"] = "checklist"
        state["batidora"] = 1
        await message.channel.send(_texto_checklist_para(state))
        return
 
    # --- Funcionamiento ---
    if fase == "funcionamiento":
        state["answers"][f"func_bat{bat}"] = buffer_completo
        state["buffer"] = ""
        await _ir_siguiente_batidora_o_fin(message, state)
        return
 
    # --- Checklist encendido / apagado ---
    if fase == "checklist":
        state["answers"][f"{tipo}_bat{bat}_checklist"] = buffer_completo
        state["buffer"] = ""
        if _texto_fuera_de_servicio(buffer_completo):
            await _registrar_fuera_y_seguir(message.channel, state, buffer_completo)
        elif (
            tipo == "apagado_batidoras"
            and not state.get("pidio_horas_batida")
            and not _respuesta_trae_horas_y_batidas(buffer_completo)
        ):
            state["pidio_horas_batida"] = True
            state["fase"] = "horas_batida"
            await message.channel.send(PREGUNTA_HORAS_BATIDA)
        else:
            await _pedir_video(message.channel, state)
        return
 
 
# ================== INICIO ==================
if __name__ == "__main__":
    bot.run(DISCORD_TOKEN)
