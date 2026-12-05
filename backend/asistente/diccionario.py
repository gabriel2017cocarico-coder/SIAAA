"""
asistente/diccionario.py

Normalización multiformato, diccionario de sinónimos institucionales SIA (EMI)
y emparejamiento tolerante (exacto + multi-token + difuso) para que Tati
comprenda cualquier variación escrita o dictada por voz.
"""

import re
from difflib import SequenceMatcher


# Mapeo de abreviaciones, jerga y errores frecuentes de dictado por voz.
REEMPLAZOS_LEXICOS = (
    (r"\bmantto\b|\bmanto\b|\bmtto\b|\bmant\b", "mantenimiento"),
    (r"\btics?\b|\bsoporte tecnico\b|\bsoporte utic\b", "soporte"),
    (r"\bv\s*°\s*b\s*°|\bv\.?\s*b\.?\b", "visto bueno"),
    (r"\bnotis\b|\bavisos\b", "notificaciones"),
    (r"\badquisiciones\b|\bcompas\b", "compras"),
    (r"\brepuestos\b|\binsumos\b|\bmateriales\b", "componentes"),
    (r"\bbodega\b|\binventario\b|\bstock\b", "almacen"),
    (r"\b2fa\b|\bfacial\b|\brostro\b|\bcara\b", "biometria facial"),
    (r"\bretrabajo\b|\breapertur\w*\b|\bdevuelt\w*\b", "retrabajo"),
    (r"\bcuell\w*\s+de\s+botella\b|\bestancad\w*\b|\batrasad\w*\b|\bdemorad\w*\b", "estancado"),
    (r"\bsin\s+leer\b|\bno\s+leidas?\b", "sin leer"),
    (r"\bcaja\s+chica\b|\bcaja\s+chik+a\b|\bfondo\s+rotatorio\b|\bchica\b|\bchik+a\b", "caja chica"),
    (r"\bsuger\w*\b|\brecomiend\w*\b|\ba quien asigno\b|\bquien esta libre\b", "sugerencia asignacion"),
    (r"\bvencid\w*\b|\bexpirad\w*\b|\bfuera de tiempo\b", "vencido"),
    (r"\brechazad\w*\b|\banulad\w*\b|\bno viables?\b", "rechazado"),
    (r"\bconformidad\b|\bvalidar\b|\bvalidacion\b|\baprobar cierre\b|\bverificar funcionamiento\b", "conformidad"),
    (r"\binforme final\b|\bacta final\b", "informe final"),
    (r"\breporte mensual\b|\binforme mensual\b", "reporte mensual"),
    (r"\bdelegacion\w*\b|\bsuplencia\w*\b|\bencargatura\w*\b", "delegaciones"),
    (r"\binfomes\b|\bimformes\b", "informes"),
)

# Muletillas iniciales que no cambian la intención real de la consulta.
PREFIJOS_MULETILLA = re.compile(
    r"^(?:(?:oye|hola|hey|tati|por favor|porfa|porfavor|disculpa|perdona|dime|decime|"
    r"muestrame|ensename|indica|indicame|listame|lista|dame|quiero saber|necesito saber|"
    r"puedes decirme|podrias decirme|me puedes decir|me dices|sabes|ayudame a ver|consultar)[,\s]+)+",
    re.IGNORECASE,
)

SINONIMOS_TOKEN = {
    "pendiente": {"pendiente", "pendientes", "espera", "esperando", "falta", "faltan", "faltante", "faltantes", "por"},
    "asignar": {"asignar", "asignacion", "asignado", "asignados", "derivar", "derivacion", "designar"},
    "carga": {"carga", "disponibilidad", "ocupado", "ocupados", "libre", "libres", "capacidad", "especialistas", "auxiliares"},
    "sla": {"sla", "tiempo", "tiempos", "plazo", "plazos", "vencido", "vencer", "atrasado", "urgente"},
    "compra": {"compra", "compras", "adquisicion", "expediente", "expedientes", "cmp"},
    "certificacion": {"certificacion", "certificar", "certificadas", "presupuestaria", "presupuesto"},
    "evaluacion": {"evaluacion", "evaluar", "evaluado", "inicial", "iniciales"},
    "autorizacion": {"autorizacion", "autorizar", "autorizadas", "visto", "bueno", "preventiva"},
    "desembolso": {"desembolso", "desembolsar", "desembolsadas", "desembolsados", "pago", "pagos", "pagar"},
    "almacen": {"almacen", "ingreso", "ingresar", "despacho", "despachar", "stock", "componentes"},
    "acta": {"acta", "actas", "entrega", "entregar", "conformidad", "firma", "firmar", "recepcion"},
    "auditoria": {"auditoria", "bitacora", "seguridad", "eventos", "errores", "login", "bloqueado", "bloqueados"},
    "usuario": {"usuario", "usuarios", "cuenta", "cuentas", "rol", "roles", "area", "areas"},
    "biometria": {"biometria", "facial", "rostro", "cara", "2fa"},
    "estadistica": {"estadistica", "estadisticas", "resumen", "conteo", "metricas", "totales", "desglose", "prioridad", "prioridades", "categoria", "categorias"},
    "informe": {"informe", "informes", "reporte", "reportes", "cierre", "cierres", "elevado", "elevados", "tecnico", "tecnicos"},
    "activo": {"activo", "activos", "vigente", "vigentes", "configurado", "configurados"},
}

PREFIJOS_CONCEPTUALES = re.compile(
    r"^(?:explicame|que\s+es\s+|que\s+significa|por\s+que\s+(?:es|se|hay)|para\s+que\s+sirve|defineme|concepto\s+de)\b",
    re.IGNORECASE,
)


def es_consulta_conceptual(texto_norm: str) -> bool:
    """Detecta preguntas abiertas o teóricas para delegarlas al LLM."""
    limpio = limpiar_muletillas_inicio(texto_norm)
    return bool(PREFIJOS_CONCEPTUALES.search(limpio) or PREFIJOS_CONCEPTUALES.search(texto_norm))


def normalizar_texto_diccionario(texto: str) -> str:
    """Normaliza tildes, signos, abreviaciones y jerga manteniendo el sentido completo."""
    s = str(texto or "").casefold()
    s = s.translate(str.maketrans({
        "á": "a", "é": "e", "í": "i", "ó": "o", "ú": "u", "ü": "u", "ñ": "n",
    }))
    s = re.sub(r"[¿?¡!.,;:()\"'«»]+", " ", s)
    s = re.sub(r"\s+", " ", s).strip()
    for patron, reemplazo in REEMPLAZOS_LEXICOS:
        s = re.sub(patron, reemplazo, s)
    return re.sub(r"\s+", " ", s).strip()


def limpiar_muletillas_inicio(texto_norm: str) -> str:
    """Quita saludos o frases de cortesía iniciales sin alterar los términos clave."""
    limpio = PREFIJOS_MULETILLA.sub("", texto_norm or "").strip()
    return limpio or (texto_norm or "")


def _token_coincide(objetivo: str, palabras_consulta: list[str], umbral_fuzzy: float) -> bool:
    variantes = SINONIMOS_TOKEN.get(objetivo, {objetivo})
    for pal in palabras_consulta:
        for var in variantes:
            if pal == var or (len(var) >= 4 and pal.startswith(var[:4]) and abs(len(pal) - len(var)) <= 4):
                return True
            if len(pal) >= 5 and len(var) >= 5 and SequenceMatcher(None, pal, var).ratio() >= umbral_fuzzy:
                return True
    return False


def coincide_patron(texto_norm: str, patrones: tuple, umbral_fuzzy: float = 0.85) -> bool:
    """
    Evalúa si `texto_norm` coincide con alguno de los patrones dados:
    - str: coincidencia por subcadena exacta sobre `texto_norm`.
    - tuple/list de str: todos los conceptos/tokens del grupo deben coincidir (exacto, sinónimo o difuso).
    """
    palabras = texto_norm.split()
    for patron in patrones:
        if isinstance(patron, str):
            if patron in texto_norm:
                return True
        elif isinstance(patron, (tuple, list)):
            if all(_token_coincide(tok, palabras, umbral_fuzzy) for tok in patron):
                return True
    return False


def resolver_intencion_reglas(texto_norm: str, reglas: list[tuple[str, tuple]], umbral_fuzzy: float = 0.85) -> str | None:
    """Recorre una lista ordenada de (clave_intencion, patrones) y retorna la primera coincidencia."""
    limpio = limpiar_muletillas_inicio(texto_norm)
    for clave, patrones in reglas:
        if coincide_patron(texto_norm, patrones, umbral_fuzzy=umbral_fuzzy):
            return clave
        if limpio != texto_norm and coincide_patron(limpio, patrones, umbral_fuzzy=umbral_fuzzy):
            return clave
    return None
