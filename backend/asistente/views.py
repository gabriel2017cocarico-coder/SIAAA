"""

asistente/views.py



Endpoint principal del asistente de IA del sistema SIGTA.



Ruta: POST /api/asistente/chat/

Autenticación: Token requerido (IsAuthenticated).

Body JSON: { "mensaje": "texto del usuario" }

Respuesta: { "respuesta": "texto del asistente" }



El endpoint es tolerante a fallos: si Ollama no está disponible,

devuelve un mensaje de contingencia con HTTP 200 para no

interrumpir la experiencia del usuario en el frontend.

"""



from rest_framework.views import APIView

from rest_framework.response import Response

from rest_framework.permissions import IsAuthenticated

from rest_framework import status

import json
import logging
import re
import unicodedata

from difflib import get_close_matches

from django.http import HttpResponse, StreamingHttpResponse

from . import voz
from .consultas import ConsultasConversacionales
from .consultas_roles import CATALOGO_SUGERENCIAS_POR_ROL
from .contexto import obtener_contexto

from .roles import (
    PERFILES_ROL,
    es_solo_superuser_tecnico,
    obtener_roles_efectivos_ordenados,
    resumen_capacidades_rol,
    usuario_tiene_permiso,
)

from .servicios import INSTRUCCION_IDENTIDAD, consultar_ollama, consultar_ollama_stream

from auditoria.utils import registrar_bitacora





# ==============================================================

# VISTA PRINCIPAL

# ==============================================================



MAX_PANTALLA = 1500

logger = logging.getLogger(__name__)


def _normalizar_busqueda(texto):
    sin_tildes = unicodedata.normalize("NFD", str(texto or "").casefold())
    return re.sub(r"\s+", " ", "".join(c for c in sin_tildes if not unicodedata.combining(c))).strip()


def _perfil_rol_mencionado(texto):
    consulta = _normalizar_busqueda(texto)
    for codigo, perfil in PERFILES_ROL.items():
        nombres = (
            perfil["nombre"].split(" (", 1)[0].strip(),
            codigo.replace("_", " "),
        )
        if any(
            re.search(rf"\b{re.escape(_normalizar_busqueda(nombre))}\b", consulta)
            for nombre in nombres
        ):
            return perfil
    return None


def _respuesta_capacidades_rol(perfil):
    capacidades = "\n".join(f"• {capacidad}" for capacidad in perfil["puede_hacer"])
    limites = "\n".join(f"• {limite}" for limite in perfil["no_puede_hacer"])
    return (
        f"Claro. Como Tati, puedo apoyar al rol de {perfil['nombre']} con:\n{capacidades}\n\n"
        f"Mis límites son:\n{limites}\n\n¿Quieres que te explique alguna de estas tareas?"
    )



INSTRUCCION_VOZ = (

    "=== FORMATO DE RESPUESTA (MODO VOZ) ===\n"

    "Tu respuesta se leerá en voz alta. Responde en máximo tres frases cortas y directas, "

    "sin emojis, sin listas, sin viñetas, sin asteriscos ni formato markdown. "

    "Di los números con claridad y no repitas la pregunta."

)



class ChatAsistenteView(APIView):

    """

    Recibe el mensaje del usuario, inyecta el contexto operativo

    real del sistema, consulta Ollama y retorna la respuesta.

    """



    permission_classes = [IsAuthenticated]



    def post(self, request):



        # ----------------------------------------------------------

        # 1. Validar entrada

        # ----------------------------------------------------------

        mensaje = request.data.get("mensaje", "").strip()



        if not mensaje:

            return Response(

                {"error": "El campo 'mensaje' es requerido y no puede estar vacío."},

                status=status.HTTP_400_BAD_REQUEST,

            )



        if len(mensaje) > 2000:

            return Response(

                {"error": "El mensaje no puede superar los 2000 caracteres."},

                status=status.HTTP_400_BAD_REQUEST,

            )



        historial_recibido = request.data.get("historial", [])

        historial = []

        if isinstance(historial_recibido, list):

            for item in historial_recibido[-8:]:

                if not isinstance(item, dict) or item.get("rol") not in ("usuario", "bot"):

                    continue

                texto_previo = str(item.get("texto", ""))[:500].strip()

                if texto_previo:

                    historial.append({"rol": item["rol"], "texto": texto_previo})



        texto = mensaje.casefold().translate(str.maketrans("áéíóú", "aeiou"))
        texto_pregunta = re.sub(r"^[\s¿¡]+", "", texto)
        texto_pregunta = re.sub(
            r"^(?:(?:oye|y|pero|entonces|disculpa|tati|por favor|porfa|dime|muestrame|listame|indica\w*)[,\s]+)+",
            "",
            texto_pregunta,
        )
        texto_pregunta = re.sub(r"^[\s¿¡]+", "", texto_pregunta)
        roles_usuario = obtener_roles_efectivos_ordenados(request.user)

        # ----------------------------------------------------------
        # Bloqueo explícito de acciones reservadas a firma/aprobación humana (R08/R10)
        # ----------------------------------------------------------
        es_pregunta_como = bool(re.match(
            r"^(?:como|cual(?:es)?|que|donde|cuando|por que|quien|explica\w*|tengo|hay|cuant[oa]s?|existen)\b",
            texto_pregunta,
        ))
        pide_accion_prohibida = not es_pregunta_como and bool(re.search(
            r"\b(?:aprueba\w*|aprobar|autoriz\w*|certific\w*|desembols\w*|pagar|paga\b|firm\w*|cierra|cerrar|rechaz\w*|anul\w*|dame visto bueno|dar visto bueno|autoaprob\w*)\b"
            r".{0,45}\b(?:compra|solicitud|expediente|ticket|orden|requerimiento|presupuesto|fondos|acta|cmp-|sop-|mto-|mnt-)\b",
            texto,
        ))
        if pide_accion_prohibida:
            registrar_bitacora(
                request=request,
                accion="ASISTENTE_IA_ACCION_BLOQUEADA",
                modulo="Asistente IA",
                detalle=f"Intento de acción reservada a confirmación humana vía chat: {mensaje[:150]}",
                nivel="SECURITY",
            )
            return Response({
                "respuesta": (
                    "🔒 Por trazabilidad institucional y reglas **R08 / R10**, no puedo aprobar, certificar, "
                    "desembolsar, firmar actas ni cerrar expedientes automáticamente desde el chat.\n\n"
                    "Lo que sí puedo hacer por ti es **pre-auditar el expediente** (indícame su código, ej. `CMP-2026-0001`), "
                    "verificar si faltan documentos o cotizaciones y llevarte directo a tu bandeja para que registres tu decisión."
                ),
                "origen": "rbac",
            }, status=status.HTTP_200_OK)

        perfil_mencionado = _perfil_rol_mencionado(texto_pregunta) if es_pregunta_como else None
        pregunta_sobre_capacidades = (
            (
                re.search(r"\b(?:puede|puedes|puedo|ayuda|ayudas|apoya|apoyas|funciones|alcance)\b", texto_pregunta)
                and re.search(r"\b(?:hacer|ayudar|apoyar|funciones|rol)\b", texto_pregunta)
            )
            or bool(re.search(r"\bque\s+(?:hace|funciones\s+tiene)\b", texto_pregunta))
        )
        if perfil_mencionado and pregunta_sobre_capacidades:
            return Response(
                {
                    "respuesta": _respuesta_capacidades_rol(perfil_mencionado),
                    "origen": "consulta_sia",
                },
                status=status.HTTP_200_OK,
            )

        es_creacion = not es_pregunta_como and (

            bool(re.search(

                r"\b(?:cre\w*|gener\w*|registr\w*|abr\w*|levant\w*|hazme|hagamos|pedir|pido|solicit\w*|report\w*)\b"

                r".{0,40}\b(?:ticket|solicitud|orden|requerimiento|soporte|mantenimiento|falla|averia|problema)\b",

                texto,

            ))

            or any(x in texto for x in (

                "reportar una falla", "solicitar mantenimiento", "solicitar soporte",

                "crear solicitud", "creame una solicitud", "registra una solicitud",

                "nueva solicitud", "nuevo ticket", "hacer una solicitud", "hacer solicitud",

            ))

        )

        if es_creacion:

            mantenimiento = any(x in texto for x in (

                "mantenimiento", "aire", "puerta", "luz", "infraestructura",

                "electricidad", "cerradura", "pintura", "pared", "grifo",

                "fuga", "techo", "agua", "mueble", "ventana",

            ))

            soporte = any(x in texto for x in (

                "soporte", "utic", "computadora", "internet", "wifi",

                "red", "impresora", "laptop", "proyector", "software",

            ))

            puede_soporte = usuario_tiene_permiso(request.user, "REGISTRAR_TICKET")
            puede_mant = usuario_tiene_permiso(request.user, "REGISTRAR_REQUERIMIENTO_MANTENIMIENTO")

            if es_solo_superuser_tecnico(roles_usuario) or (not puede_soporte and not puede_mant):
                registrar_bitacora(
                    request=request,
                    accion="ASISTENTE_IA_CREACION_DENEGADA",
                    modulo="Asistente IA",
                    detalle=f"Rol(es) {', '.join(roles_usuario)} sin permiso para crear solicitudes desde Tati.",
                    nivel="SECURITY",
                )
                return Response({
                    "respuesta": (
                        "🔒 Tu rol actual no tiene permiso operativo para registrar tickets de Soporte ni requerimientos de Mantenimiento.\n\n"
                        + resumen_capacidades_rol(request.user)
                    ),
                    "origen": "rbac",
                }, status=status.HTTP_200_OK)

            if mantenimiento and not puede_mant:
                return Response({
                    "respuesta": "🔒 Tu rol actual no tiene permiso (`REGISTRAR_REQUERIMIENTO_MANTENIMIENTO`) para crear solicitudes de Mantenimiento.",
                    "origen": "rbac",
                }, status=status.HTTP_200_OK)

            if soporte and not puede_soporte:
                return Response({
                    "respuesta": "🔒 Tu rol actual no tiene permiso (`REGISTRAR_TICKET`) para crear tickets de Soporte Técnico.",
                    "origen": "rbac",
                }, status=status.HTTP_200_OK)

            if mantenimiento:
                categoria = "MANTENIMIENTO"
            elif soporte:
                categoria = "SOPORTE"
            elif puede_soporte and not puede_mant:
                categoria = "SOPORTE"
            elif puede_mant and not puede_soporte:
                categoria = "MANTENIMIENTO"
            else:
                categoria = "ELEGIR_TIPO"

            registrar_bitacora(
                request=request,
                accion="ASISTENTE_IA_CREACION_INICIADA",
                modulo="Asistente IA",
                detalle=f"Inicio guiado de solicitud ({categoria}) desde Tati.",
                nivel="INFO",
            )

            return Response({

                "respuesta": "Claro, lo armamos juntos. Te pediré los datos necesarios y te mostraré un resumen para confirmar antes de registrarlo.",

                "accion": {"tipo": "CREAR_SOLICITUD", "categoria": categoria},

                "origen": "asistente_sia",

            }, status=status.HTTP_200_OK)

        # ----------------------------------------------------------
        # Consultas operativas directas (conteo, urgencia, estados)
        # ----------------------------------------------------------
        try:
            consulta = ConsultasConversacionales(request.user).buscar(mensaje, historial)
        except Exception:
            logger.exception("No se pudo resolver la consulta conversacional del usuario %s", request.user.pk)
            consulta = None
        if consulta:
            if isinstance(consulta, dict):
                payload = {"origen": "consulta_sia", **consulta}
            else:
                payload = {"respuesta": consulta, "origen": "consulta_sia"}
            # Si el usuario además pidió que lo lleven a la solicitud o al ticket, disparamos navegación a sus solicitudes
            if re.search(r"\b(?:llev\w*|ir\s+a|entra\w*|abre\w*)\b", texto) and "SOLICITANTE" in roles_usuario:
                payload["accion"] = {"tipo": "NAVEGACION", "ruta": "/usuario/mis-solicitudes"}
            return Response(payload, status=status.HTTP_200_OK)

        es_consulta_general = bool(re.match(r"^(?:como\b(?!\s+llego)|que|cual(?:es)?|por que|explica\w*|cuant[oa]s?|tengo|hay|existen)\b", texto_pregunta))

        intencion_navegar = not es_consulta_general and (

            bool(re.search(

                r"\b(?:llev\w*|navega\w*|ir\s+a|entra\w*|abr\w*|accede\w*|dirige\w*|manda\w*|pasa\w*)\b",

                texto,

            ))

            or any(x in texto for x in (

                "quiero ir", "quiero entrar", "puedes llevar",

                "donde veo", "donde encuentro", "como llego", "mi inicio", "mi panel",

            ))

        )

        if intencion_navegar:

            roles = set(roles_usuario)

            rol_principal = roles_usuario[0] if roles_usuario else "SOLICITANTE"

            ruta_inicio = {

                "ADMIN": "/admin/dashboard", "SUPERUSER": "/superuser/dashboard",

                "DIRECTOR": "/admin/dashboard",

                "JEFE_UTIC": "/jefe-utic/dashboard", "ESPECIALISTA": "/especialista/dashboard",

                "SERVICIOS_GENERALES": "/servicios-generales/dashboard",

                "AUXILIAR_SERVICIOS_GENERALES": "/auxiliar-servicios-generales/dashboard",

                "DAF": "/daf/dashboard", "TESORERIA": "/tesoreria/dashboard",

                "ENCARGADO_COMPRAS_ALMACEN": "/almacen/dashboard", "SOLICITANTE": "/usuario/dashboard",

            }.get(rol_principal, "/usuario/dashboard")



            destino = None

            respuesta_navegacion = "Abriendo esa sección."

            if any(x in texto for x in ("dashboard", "mi inicio", "mi panel", "panel principal")):

                destino, respuesta_navegacion = ruta_inicio, "Abriendo tu panel principal."

            elif any(x in texto for x in ("usuarios", "gestion de usuarios")) and rol_principal in ("ADMIN", "SUPERUSER"):

                destino = "/superuser/usuarios"
                respuesta_navegacion = "Abriendo la gestión de usuarios."

            elif any(x in texto for x in ("auditoria", "bitacora")) and rol_principal in ("ADMIN", "SUPERUSER"):

                destino = "/superuser/auditoria"
                respuesta_navegacion = "Abriendo la bitácora de auditoría."

            elif any(x in texto for x in ("roles y permisos", "roles", "permisos")) and rol_principal == "SUPERUSER":

                destino = "/superuser/roles-permisos"
                respuesta_navegacion = "Abriendo roles y permisos."

            elif any(x in texto for x in ("smtp", "correo saliente")) and rol_principal == "SUPERUSER":

                destino = "/superuser/smtp"
                respuesta_navegacion = "Abriendo la configuración SMTP."

            elif any(x in texto for x in ("preferencias", "parametros globales")) and rol_principal == "SUPERUSER":

                destino = "/superuser/preferencias"
                respuesta_navegacion = "Abriendo las preferencias del sistema."

            elif any(x in texto for x in ("actividades", "informes de actividades")) and rol_principal in ("ADMIN", "DIRECTOR"):

                destino = "/admin/actividades"
                respuesta_navegacion = "Abriendo informes y actividades."

            elif any(x in texto for x in ("emitir certificacion", "emitir")) and rol_principal in ("DAF", "JEFE_DAF"):

                destino = "/daf/emitir"
                respuesta_navegacion = "Abriendo la emisión de certificación DAF."

            elif any(x in texto for x in ("requerimientos de almacen", "stock almacen")) and rol_principal == "ENCARGADO_COMPRAS_ALMACEN":

                destino = "/almacen/requerimientos"
                respuesta_navegacion = "Abriendo requerimientos en almacén."

            elif any(x in texto for x in ("mis solicitudes", "mi solicitudes", "mis tickets", "mi tickets", "mis requerimientos", "mi requerimientos", "historial", "seguimiento")):

                destino = "/usuario/mis-solicitudes" if "SOLICITANTE" in roles else ruta_inicio

                respuesta_navegacion = "Abriendo el seguimiento de tus solicitudes."

            elif any(x in texto for x in ("perfil", "mis datos", "mi cuenta")):

                destino = "/usuario/perfil"

                respuesta_navegacion = "Abriendo tu perfil."

            elif any(x in texto for x in ("notificaciones", "notificacion", "avisos", "aviso")):

                destino = "/usuario/notificaciones" if "SOLICITANTE" in roles else ruta_inicio

                respuesta_navegacion = "Abriendo tus notificaciones."

            elif any(x in texto for x in ("compras", "compra", "almacen", "repuestos")):

                destino = {

                    "DAF": "/daf/dashboard", "TESORERIA": "/tesoreria/dashboard",

                    "ENCARGADO_COMPRAS_ALMACEN": "/almacen/dashboard",

                    "ADMIN": "/admin/compras", "DIRECTOR": "/admin/compras",

                    "SOLICITANTE": "/usuario/compras",

                }.get(rol_principal, ruta_inicio)

                respuesta_navegacion = "Abriendo el módulo de compras."

            elif any(x in texto for x in ("soporte", "soporte tecnico", "tickets", "ticket", "utic")):

                destino = {

                    "JEFE_UTIC": "/jefe-utic/dashboard", "ESPECIALISTA": "/especialista/dashboard",

                    "ADMIN": "/admin/soporte", "DIRECTOR": "/admin/soporte",

                    "SOLICITANTE": "/usuario/soporte",

                }.get(rol_principal, ruta_inicio)

                respuesta_navegacion = "Abriendo soporte técnico."

            elif any(x in texto for x in ("mantenimiento", "infraestructura")):

                destino = {

                    "SERVICIOS_GENERALES": "/servicios-generales/dashboard",

                    "AUXILIAR_SERVICIOS_GENERALES": "/auxiliar-servicios-generales/dashboard",

                    "ADMIN": "/admin/mantenimiento", "DIRECTOR": "/admin/mantenimiento",

                    "SOLICITANTE": "/usuario/mantenimiento",

                }.get(rol_principal, ruta_inicio)

                respuesta_navegacion = "Abriendo mantenimiento."

            if destino:

                return Response({

                    "respuesta": respuesta_navegacion,

                    "accion": {"tipo": "NAVEGACION", "ruta": destino},

                }, status=status.HTTP_200_OK)







        # ----------------------------------------------------------

        # 2. Obtener contexto del sistema para el usuario actual

        # ----------------------------------------------------------

        try:

            contexto = obtener_contexto(request.user)

        except Exception:

            # Si falla la consulta de contexto, continúa sin él

            contexto = "Contexto del sistema no disponible en este momento."

        if perfil_mencionado:
            contexto += (
                "\n\n=== PERFIL OFICIAL DEL ROL MENCIONADO ===\n"
                f"Nombre: {perfil_mencionado['nombre']}\n"
                f"Participación: {perfil_mencionado['participacion']}\n"
                "Tati puede apoyar con:\n- "
                + "\n- ".join(perfil_mencionado["puede_hacer"])
                + "\nLímites:\n- "
                + "\n- ".join(perfil_mencionado["no_puede_hacer"])
            )



        # ----------------------------------------------------------

        # 3. Construir el prompt completo

        # ----------------------------------------------------------

        es_voz = str(request.data.get("modo", "")).strip().lower() == "voz"

        pantalla = str(request.data.get("pantalla", "") or "").strip()[:MAX_PANTALLA]



        bloque_pregunta = (

            f"=== PREGUNTA DEL USUARIO ===\n"

            f"{mensaje}\n"

            f"=== FIN DE PREGUNTA ==="

        )

        # Prompt original: lo usa el motor de respaldo (búsqueda por palabras clave),

        # sin instrucciones extra que puedan desviar la detección del tema.

        prompt = f"{contexto}\n\n{bloque_pregunta}"



        # Prompt para la IA: identidad de SIA-AI, pantalla actual y estilo hablado.

        # Orden pensado para la caché de Ollama: lo que casi no cambia va primero

        # (identidad, estilo, contexto); lo que cambia en cada pregunta, al final.

        partes = [INSTRUCCION_IDENTIDAD]

        if es_voz:

            partes.append(INSTRUCCION_VOZ)

        partes.append(contexto)

        if pantalla:

            partes.append(

                "=== PANTALLA QUE EL USUARIO ESTÁ VIENDO ===\n"

                f"{pantalla}\n"

                "=== FIN PANTALLA ==="

            )

        if historial:

            lineas_hist = [

                f"{'Usuario' if h['rol'] == 'usuario' else 'Tati'}: {h['texto'][:300]}"

                for h in historial[-4:]

            ]

            partes.append(

                "=== CONVERSACIÓN RECIENTE ===\n"

                + "\n".join(lineas_hist)

                + "\n=== FIN CONVERSACIÓN ==="

            )

        partes.append(bloque_pregunta)

        prompt_ia = "\n\n".join(partes)



        # ----------------------------------------------------------

        # 4. Consultar Ollama

        # ----------------------------------------------------------

        if request.data.get("stream"):

            return self._responder_por_partes(prompt_ia, prompt, es_voz)



        respuesta = consultar_ollama(prompt_ia, prompt_respaldo=prompt, voz=es_voz)



        # ----------------------------------------------------------

        # 5. Retornar respuesta

        # ----------------------------------------------------------

        return Response(

            {"respuesta": respuesta, "origen": "ollama"},

            status=status.HTTP_200_OK,

        )



    @staticmethod

    def _responder_por_partes(prompt_ia, prompt_respaldo, es_voz):

        """

        Respuesta en NDJSON (una línea JSON por trozo):

            {"delta": "texto parcial"} ... {"fin": true, "respuesta": "texto completo"}

        """

        def generar():

            partes = []

            for trozo in consultar_ollama_stream(prompt_ia, prompt_respaldo=prompt_respaldo, voz=es_voz):

                partes.append(trozo)

                yield json.dumps({"delta": trozo}, ensure_ascii=False) + "\n"

            yield json.dumps({"fin": True, "respuesta": "".join(partes).strip()}, ensure_ascii=False) + "\n"



        respuesta = StreamingHttpResponse(generar(), content_type="application/x-ndjson; charset=utf-8")

        respuesta["Cache-Control"] = "no-cache"

        respuesta["X-Accel-Buffering"] = "no"  # nginx: enviar cada trozo sin acumular

        return respuesta





# ==============================================================

# VOZ DE TATI (texto -> audio MP3, voz colombiana)

# ==============================================================



class VozTatiView(APIView):

    """

    POST /api/asistente/voz/

    Body JSON: { "texto": "frase a leer" }

    Respuesta: audio/mpeg  ·  503 si el servicio de voz no esta disponible

    (el frontend usa entonces la voz del navegador).

    """



    permission_classes = [IsAuthenticated]



    def post(self, request):

        texto = str(request.data.get("texto", "")).strip()

        if not texto:

            return Response({"error": "El campo 'texto' es requerido."}, status=status.HTTP_400_BAD_REQUEST)

        if len(texto) > voz.MAX_CARACTERES:

            return Response(

                {"error": f"El texto no puede superar los {voz.MAX_CARACTERES} caracteres."},

                status=status.HTTP_400_BAD_REQUEST,

            )

        try:

            audio = voz.sintetizar(texto)

        except voz.VozNoDisponible:

            return Response(

                {"error": "La voz de Tati no esta disponible en este momento."},

                status=status.HTTP_503_SERVICE_UNAVAILABLE,

            )

        respuesta = HttpResponse(audio, content_type="audio/mpeg")

        respuesta["Cache-Control"] = "private, max-age=86400"

        return respuesta


class SugerenciasAsistenteView(APIView):
    """Retorna el catálogo oficial de consultas verificadas para el rol activo."""

    permission_classes = [IsAuthenticated]

    def get(self, request):
        roles = obtener_roles_efectivos_ordenados(request.user)
        rol_principal = roles[0] if roles else "SOLICITANTE"
        categorias = CATALOGO_SUGERENCIAS_POR_ROL.get(
            rol_principal,
            CATALOGO_SUGERENCIAS_POR_ROL["SOLICITANTE"],
        )
        return Response(
            {
                "rol": rol_principal,
                "roles": roles,
                "categorias": categorias,
            },
            status=status.HTTP_200_OK,
        )

