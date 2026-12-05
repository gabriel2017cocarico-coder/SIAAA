import re
from datetime import timedelta
from decimal import Decimal
from difflib import SequenceMatcher

from django.db.models import Count, Q, Sum
from django.utils import timezone

from compras.models import SolicitudCompra
from mantenimiento.models import RequerimientoMantenimiento
from soporte.models import Ticket
from usuarios.models import Usuario

from .contexto import _resumen_caja_chica
from .roles import (
    es_solo_superuser_tecnico,
    obtener_roles_efectivos_ordenados,
    resumen_capacidades_rol,
)


PALABRAS_VACIAS = {
    "a", "al", "algun", "alguna", "algunas", "algunos", "anda", "cada", "como",
    "con", "cual", "cuando", "cuanto", "cuantos", "cuantas", "dame", "dar", "de",
    "del", "desde", "detalle", "detalles", "dia", "dias", "el", "ella", "en",
    "es", "esta", "este", "fue", "hace", "hay", "informacion", "la", "las", "lo",
    "los", "mas", "me", "mi", "mis", "no", "para", "por", "porque", "favor",
    "que", "resumen", "resumir", "rato", "se", "si", "sobre", "tengo", "un",
    "una", "unas", "unos", "va", "yo",
}

PALABRAS_TIPO = {
    "ticket", "tickets", "soporte", "utic", "incidencia", "incidencias",
    "mantenimiento", "orden", "ordenes", "solicitud", "solicitudes",
    "requerimiento", "requerimientos", "pedido", "pedidos", "reporte", "reportes",
    "caso", "casos", "problema", "problemas", "condicion", "estado", "actual",
    "actualmente", "situacion", "funciona", "funcionar", "sirve", "falla", "fallo",
    "da", "mal", "mala", "malo",
}

ESTADOS_TICKET_EN_PROCESO = (
    "EN_PROCESO", "ASIGNADO", "EN_ANALISIS", "EN_EJECUCION",
    "EN_DIAGNOSTICO", "EN_VERIFICACION",
)

ESTADOS_MANTENIMIENTO_EN_PROCESO = (
    "DERIVADO", "EN_MANTENIMIENTO", "REVISION_ALMACEN", "EN_ESPERA_COMPRA",
)


def _normalizar(texto):
    texto = str(texto or "").casefold()
    texto = texto.translate(str.maketrans({
        "á": "a", "é": "e", "í": "i", "ó": "o", "ú": "u",
        "ü": "u", "ñ": "n",
    }))
    return re.sub(r"\s+", " ", texto).strip()


class ConsultasConversacionales:
    def __init__(self, usuario):
        self.usuario = usuario
        self.roles = obtener_roles_efectivos_ordenados(usuario)
        self.rol_principal = self.roles[0] if self.roles else "SOLICITANTE"
        self.roles_set = set(self.roles)

    def _tickets(self):
        return Ticket.objects.filter(solicitante=self.usuario).select_related("estado", "categoria").order_by("-creado_en")

    def _mantenimientos(self):
        return RequerimientoMantenimiento.objects.filter(solicitante=self.usuario).select_related("estado").order_by("-creado_en")

    def _compras_visibles(self):
        if self.roles_set & {"DAF", "JEFE_DAF", "TESORERIA", "ENCARGADO_COMPRAS_ALMACEN", "DIRECTOR", "ADMIN"}:
            return SolicitudCompra.objects.all().order_by("-creado_en")
        return SolicitudCompra.objects.filter(solicitante=self.usuario).order_by("-creado_en")

    def _tickets_visibles(self):
        if self.roles_set & {"JEFE_UTIC", "ADMIN", "DIRECTOR"}:
            return Ticket.objects.all().select_related("estado", "categoria", "tecnico_asignado").order_by("-creado_en")
        if "ESPECIALISTA" in self.roles_set:
            return Ticket.objects.filter(Q(tecnico_asignado=self.usuario) | Q(solicitante=self.usuario)).select_related("estado", "categoria", "tecnico_asignado").order_by("-creado_en")
        return self._tickets()

    def _mantenimientos_visibles(self):
        # Alineado con mantenimiento.views.get_queryset (QA):
        # jefe SG/admin/director ven bandeja amplia; auxiliar solo asignados;
        # almacén solo casos con compra / en espera de compra.
        if self.roles_set & {"SERVICIOS_GENERALES", "ADMIN", "DIRECTOR"}:
            return RequerimientoMantenimiento.objects.all().select_related("estado", "auxiliar_asignado").order_by("-creado_en")
        if "ENCARGADO_COMPRAS_ALMACEN" in self.roles_set:
            return (
                RequerimientoMantenimiento.objects.filter(
                    Q(derivado_compra=True)
                    | (Q(codigo_compra_vinculada__isnull=False) & ~Q(codigo_compra_vinculada=""))
                    | Q(estado__codigo="EN_ESPERA_COMPRA")
                    | Q(estado_compra_componente__in=["SOLICITADA", "VIABLE"])
                )
                .select_related("estado", "auxiliar_asignado")
                .order_by("-creado_en")
            )
        if "AUXILIAR_SERVICIOS_GENERALES" in self.roles_set:
            return RequerimientoMantenimiento.objects.filter(
                Q(auxiliar_asignado=self.usuario) | Q(solicitante=self.usuario)
            ).select_related("estado", "auxiliar_asignado").order_by("-creado_en")
        return self._mantenimientos()

    @staticmethod
    def _identificador(mensaje):
        codigo = re.search(r"\b[A-Z]{2,}-\d{4}-\d+\b", mensaje, re.IGNORECASE)
        if codigo:
            return "codigo", codigo.group().upper()
        numero = re.search(
            r"\b(?:solicitud|ticket|orden|requerimiento|mantenimiento|soporte|compra|caso)"
            r"\s+(?:n(?:ro|umero)?\.?\s*)?(\d+)\b",
            _normalizar(mensaje),
        )
        if numero:
            return "numero", numero.group(1)
        numero = re.search(r"\b0\d{2,}\b", mensaje)
        return ("numero", numero.group()) if numero else None

    @staticmethod
    def _item_resultado(tipo, objeto):
        codigo = getattr(objeto, "codigo", None) or f"{tipo}-{getattr(objeto, 'id', 'desconocido')}"
        estado_obj = getattr(objeto, "estado", None)
        if hasattr(objeto, "get_estado_display"):
            estado = objeto.get_estado_display()
        else:
            estado = str(getattr(estado_obj, "nombre", "") or estado_obj or "").strip()
        fecha = getattr(objeto, "creado_en", None)
        return {
            "id": getattr(objeto, "id", None),
            "codigo": codigo,
            "identificador": codigo,
            "descripcion": str(getattr(objeto, "titulo", "") or "").strip(),
            "estado": estado,
            "fecha": fecha.isoformat() if fecha else None,
            "responsable": str(
                getattr(getattr(objeto, "tecnico_asignado", None), "nombre_completo", "")
                or getattr(getattr(objeto, "auxiliar_asignado", None), "nombre_completo", "")
                or ""
            ).strip() or None,
        }

    @classmethod
    def _empaquetar(cls, texto, objeto=None, tipo=None):
        """Respuesta de chat + colecciones opcionales para AsistenteResultados."""
        payload = {"respuesta": texto}
        if objeto is None or tipo is None:
            return payload
        item = cls._item_resultado(tipo, objeto)
        if tipo == "Ticket":
            payload["tickets"] = [item]
        else:
            # Requerimiento y Compra se muestran como tarjetas de solicitud.
            payload["solicitudes"] = [item]
        return payload

    @staticmethod
    def _respuesta_detalle(tipo, objeto):
        if tipo == "Compra":
            return ConsultasConversacionales._empaquetar(
                ConsultasConversacionales._preauditoria_compra(objeto),
                objeto,
                tipo,
            )

        codigo = getattr(objeto, "codigo", None) or f"{tipo}-{getattr(objeto, 'id', 'desconocido')}"
        titulo = str(getattr(objeto, "titulo", "") or "").strip()
        descripcion = str(getattr(objeto, "descripcion", "") or "").strip()
        estado = str(getattr(getattr(objeto, "estado", None), "nombre", "") or "").strip()
        ubicacion = str(getattr(objeto, "ubicacion", "") or "").strip()
        etiqueta = "soporte técnico" if tipo == "Ticket" else "mantenimiento"

        partes = [f"Solicitud de {etiqueta} {codigo}"]
        if titulo:
            partes[0] += f": {titulo}"
        partes[0] += "."
        if descripcion:
            resumen = descripcion if len(descripcion) <= 500 else descripcion[:497].rsplit(" ", 1)[0] + "..."
            partes.append(f"Resumen: {resumen}")
        partes.append(f"Estado actual: {estado or 'No disponible'}.")
        if ubicacion:
            partes.append(f"Ubicación: {ubicacion}.")
        return ConsultasConversacionales._empaquetar(" ".join(partes), objeto, tipo)

    @staticmethod
    def _preauditoria_compra(compra: SolicitudCompra) -> str:
        """Detalle + pre-auditoría de documentos y reglas R01/R02 para un expediente de compra."""
        faltantes = []
        if not compra.informe:
            faltantes.append("Informe técnico")
        if not compra.proforma:
            faltantes.append("Proforma")
        if not compra.poa:
            faltantes.append("POA")

        monto = compra.monto_estimado or Decimal("0.00")
        cotizaciones_cnt = compra.cotizaciones.count()
        if monto > Decimal("500.00") and cotizaciones_cnt < 3:
            faltantes.append(f"Cotizaciones (tiene {cotizaciones_cnt}/3 obligatorias por superar Bs. 500 - R02)")

        if compra.estado in ("EVALUADO_PENDIENTE_CERTIFICACION", "VERIFICADO_PENDIENTE_AUTORIZACION", "APROBADO_PARA_DESEMBOLSO") and not compra.certificacion_presupuestaria:
            faltantes.append("Certificación presupuestaria DAF")
        if compra.estado in ("FONDOS_DESEMBOLSADOS", "COMPRA_REGISTRADA", "COMPRADO_Y_ENTREGADO") and not compra.comprobante_desembolso:
            faltantes.append("Comprobante de desembolso")
        if compra.estado in ("COMPRA_REGISTRADA", "COMPRADO_Y_ENTREGADO", "DESCARGO_PENDIENTE_LIQUIDACION") and not (compra.comprobante_compra or compra.factura):
            faltantes.append("Factura / comprobante de compra")
        if compra.estado in ("COMPRADO_Y_ENTREGADO", "DESCARGO_PENDIENTE_LIQUIDACION") and not compra.acta_conformidad:
            faltantes.append("Acta de conformidad")

        lineas = [
            f"🛒 **Expediente {compra.codigo}** — {compra.titulo}",
            f"• **Estado:** {compra.get_estado_display()}",
            f"• **Vía:** {compra.get_via_adquisicion_display()} | **Monto estimado:** Bs. {monto}",
        ]
        if faltantes:
            lineas.append("• **Pendientes / Pre-auditoría:** " + ", ".join(faltantes) + ".")
        else:
            lineas.append("• **Pre-auditoría:** Documentación completa para la etapa actual.")
        return "\n".join(lineas)

    def _buscar_por_identificador(self, identificador, busca_ticket, busca_mantenimiento, busca_compra=False):
        tipo_id, valor = identificador
        if busca_compra or (tipo_id == "codigo" and valor.startswith("CMP-")):
            qs_cmp = self._compras_visibles()
            obj = qs_cmp.filter(codigo__iexact=valor).first() if tipo_id == "codigo" else qs_cmp.filter(codigo__endswith=f"-{valor.zfill(4)}").first()
            if obj:
                return "Compra", obj
            if busca_compra:
                return None

        tipos = []
        if busca_ticket and not busca_mantenimiento:
            tipos = [("Ticket", self._tickets_visibles())]
        elif busca_mantenimiento and not busca_ticket:
            tipos = [("Requerimiento", self._mantenimientos_visibles())]
        else:
            tipos = [("Ticket", self._tickets_visibles()), ("Requerimiento", self._mantenimientos_visibles())]

        for tipo, registros in tipos:
            if tipo_id == "codigo":
                objeto = registros.filter(codigo__iexact=valor).first()
            else:
                objeto = registros.filter(codigo__endswith=f"-{valor}").first()
                if objeto is None and len(valor) < 4:
                    objeto = registros.filter(codigo__endswith=f"-{valor.zfill(4)}").first()
            if objeto:
                return tipo, objeto
        return None

    @staticmethod
    def _es_conteo(texto):
        if re.search(r"\b(?:en cuant[oa]s dias|cuant[oa]s dias|cuantas cotizaciones|puede tener|un especialista|asignad[oa]s? un especialista)\b", texto):
            return False
        return bool(re.search(r"\b(?:cuant[oa]s?|cantidad|total|numero de|que casos|que tickets|que ordenes|que solicitudes|cuales)\b", texto))

    @staticmethod
    def _es_en_proceso(texto):
        return bool(re.search(
            r"\b(?:en (?:el )?(?:proceso|curso|ejecucion|atencion|marcha|reparacion)|"
            r"trabajando|atendiendose|diagnostico)\b",
            texto,
        ))

    @staticmethod
    def _es_reciente(texto):
        return bool(re.search(
            r"\b(?:ultim[oa]s?|recientes?|mas nuevo[as]?|mas recientes?|"
            r"que (?:registre|cree|hice|pedi|reporte))\b",
            texto,
        ))

    @staticmethod
    def _es_finalizado(texto):
        return bool(re.search(
            r"\b(?:finalizad[oa]s?|cerrad[oa]s?|concluid[oa]s?|terminad[oa]s?|resuelt[oa]s?)\b",
            texto,
        ))

    @staticmethod
    def _es_urgente(texto):
        return bool(re.search(
            r"\b(?:urgentes?|mas urgentes?|prioritari[oa]s?|mas prioritari[oa]s?|criticos?|criticas?|mas critic[oa]s?|mayor prioridad)\b",
            texto,
        ))

    @staticmethod
    def _puntaje(texto, registro):
        texto_registro = _normalizar(registro)
        palabras = {
            palabra for palabra in texto.split()
            if len(palabra) >= 3 and palabra not in PALABRAS_VACIAS and palabra not in PALABRAS_TIPO
        }
        if not palabras:
            return 0
        coincidencias = sum(1 for palabra in palabras if re.search(rf"\b{re.escape(palabra)}\b", texto_registro))
        cobertura = coincidencias / len(palabras)
        secuencia = SequenceMatcher(None, texto, texto_registro).ratio()
        return max(secuencia, cobertura * (0.9 if len(palabras) > 1 else 0.65))

    def _sugerir_especialista_utic(self) -> str:
        """Sugiere el especialista disponible respetando Regla R07 (máximo 1 ticket en atención)."""
        especialistas = Usuario.objects.filter(
            is_active=True,
            roles_asignados__rol__codigo="ESPECIALISTA",
            roles_asignados__activo=True,
        ).distinct()
        if not especialistas.exists():
            return "No hay especialistas UTIC activos registrados para sugerir asignación."

        estados_activos = ("ASIGNADO", "EN_ANALISIS", "EN_DIAGNOSTICO", "EN_EJECUCION", "EN_VERIFICACION")
        libres, ocupados = [], []
        for esp in especialistas:
            cnt = Ticket.objects.filter(tecnico_asignado=esp, estado__codigo__in=estados_activos).count()
            nombre = esp.get_full_name() or getattr(esp, "nombre_completo", "") or esp.email
            if cnt == 0:
                libres.append(f"{nombre} ({esp.email}) — 0 activos")
            else:
                ocupados.append(f"{nombre} — {cnt} activo(s)")

        lineas = ["📊 **Carga de Especialistas UTIC (Regla R07: máx. 1 ticket activo por técnico):**"]
        if libres:
            lineas.append("• **Disponibles recomendados para asignar:**")
            for x in libres[:6]:
                lineas.append(f"  - {x}")
        else:
            lineas.append("• Todos los especialistas tienen al menos 1 ticket activo en este momento.")
        if ocupados:
            lineas.append("• **Con carga actual:** " + "; ".join(ocupados[:6]))
        return "\n".join(lineas)

    def _responder_por_rol_operativo(self, texto: str):
        """Responde consultas operativas reales según el rol efectivo del usuario."""
        ahora = timezone.now()

        # 0. Preguntas sobre funciones, participación y límites del rol actual
        if any(k in texto for k in (
            "que puedo hacer", "cuales son mis funciones", "mis funciones",
            "cual es mi rol", "que rol tengo", "que participacion",
            "que puedes hacer por mi", "que no puedes hacer", "mis permisos",
            "funciones de mi rol", "alcance de mi rol",
        )):
            return resumen_capacidades_rol(self.usuario)

        # 0.1 Saldo mensual de Caja Chica (R09)
        if any(k in texto for k in ("saldo de caja", "saldo restante", "fondo mensual", "cuanto queda en caja", "presupuesto comprometido")):
            if self.roles_set & {"DAF", "JEFE_DAF", "TESORERIA", "DIRECTOR", "ADMIN", "ENCARGADO_COMPRAS_ALMACEN"}:
                c = _resumen_caja_chica()
                return (
                    "💰 **Fondo Mensual de Caja Chica (Regla R09):**\n\n"
                    f"• **Fondo rotatorio mensual:** Bs. {c['fondo_mensual']}\n"
                    f"• **Consumido este mes:** Bs. {c['consumido_mes']}\n"
                    f"• **Saldo disponible:** Bs. {c['saldo_mes']}\n"
                    f"• **Umbral configurado para vía Caja Chica:** <= Bs. {c['limite_via']}"
                )
            return (
                "🔒 Por control RBAC, la consulta del saldo financiero mensual de Caja Chica "
                "está habilitada solo para **DAF, Tesorería, Almacén y Dirección**."
            )

        # 1. SUPERUSER técnico (auditoría / usuarios / configuración)
        if es_solo_superuser_tecnico(self.roles):
            from auditoria.models import Bitacora, ConfiguracionSMTP, PreferenciaSistema
            if any(k in texto for k in ("resumen", "auditoria", "seguridad", "bloqueado", "usuarios", "smtp", "sistema", "hoy", "alertas")):
                bloqueados = Usuario.objects.filter(locked_until__gt=ahora).count()
                pend_pw = Usuario.objects.filter(must_change_password=True, is_active=True).count()
                activos = Usuario.objects.filter(is_active=True).count()
                seg_ev = Bitacora.objects.filter(nivel__in=["SECURITY", "ERROR"]).count()
                smtp = ConfiguracionSMTP.objects.filter(activo=True).exists()
                pref = PreferenciaSistema.objects.first()
                lim = pref.limite_caja_chica if pref else Decimal("1500.00")
                return (
                    "🛡️ **Resumen Técnico del Sistema (Superuser):**\n\n"
                    f"• **Usuarios activos:** {activos} | **Bloqueados:** {bloqueados}\n"
                    f"• **Pendientes cambio obligatorio de contraseña:** {pend_pw}\n"
                    f"• **Eventos SECURITY/ERROR en Bitácora:** {seg_ev}\n"
                    f"• **SMTP activo:** {'Sí' if smtp else 'No (consola desarrollo)'} | **Límite Caja Chica:** Bs. {lim}"
                )
            return None

        # 2. JEFE_UTIC
        if "JEFE_UTIC" in self.roles_set:
            if any(k in texto for k in ("sin asignar", "nuevos", "pendientes de asign")):
                qs = Ticket.objects.filter(estado__codigo__in=["NUEVO", "BORRADOR"]).order_by("-creado_en")
                cnt = qs.count()
                if cnt == 0:
                    return "📥 **Jefatura UTIC:** No tienes tickets nuevos sin asignar en este momento."
                ejemplos = [f"• **{t.codigo}**: {t.titulo}" for t in qs[:5]]
                return f"📥 **Jefatura UTIC:** Hay **{cnt} ticket(s)** nuevos sin asignar:\n\n" + "\n".join(ejemplos)

            if any(k in texto for k in ("carga", "especialistas", "a quien asigno", "disponible")):
                return self._sugerir_especialista_utic()

            if "sla" in texto or "vencer" in texto or "vencido" in texto:
                activos = Ticket.objects.exclude(estado__codigo__in=["CERRADO", "CERRADO_SIN_COMPRA", "RECHAZADO", "ANULADO"])
                venc = activos.filter(sla_fecha_limite__isnull=False, sla_fecha_limite__lt=ahora)
                prox = activos.filter(sla_fecha_limite__isnull=False, sla_fecha_limite__gte=ahora, sla_fecha_limite__lte=ahora + timedelta(hours=2))
                return (
                    "⏱️ **Alertas SLA - Jefatura UTIC (Regla R04):**\n\n"
                    f"• 🔴 **SLA vencidos:** {venc.count()}\n"
                    f"• 🟠 **Próximos a vencer (<= 2h):** {prox.count()}"
                    + ("\n• **Vencidos:** " + ", ".join(venc.values_list("codigo", flat=True)[:5]) if venc.exists() else "")
                )

            if any(k in texto for k in ("validacion", "cierre", "pendientes de informe", "por cerrar")):
                pend = Ticket.objects.filter(estado__codigo__in=["PENDIENTE_INFORME_FINAL", "PENDIENTE_CONFORMIDAD"])
                return f"📑 **Jefatura UTIC:** Hay **{pend.count()} ticket(s)** pendientes de validación de conformidad o informe final para cierre."

        # 3. ESPECIALISTA (Soporte UTIC)
        if "ESPECIALISTA" in self.roles_set:
            mis = Ticket.objects.filter(tecnico_asignado=self.usuario).select_related("estado").order_by("-creado_en")
            if any(k in texto for k in ("por recibir", "asignados por recibir")):
                rec = mis.filter(estado__codigo="ASIGNADO")
                if not rec.exists():
                    return "💻 **Especialista UTIC:** No tienes tickets nuevos por recibir."
                return f"💻 **Tickets por recibir ({rec.count()}):**\n\n" + "\n".join(f"• **{t.codigo}**: {t.titulo}" for t in rec[:5])

            if any(k in texto for k in ("ejecucion", "diagnostico", "en curso")):
                cur = mis.filter(estado__codigo__in=["EN_ANALISIS", "EN_DIAGNOSTICO", "EN_EJECUCION"])
                if not cur.exists():
                    return "⚙️ **Especialista UTIC:** No tienes tickets en ejecución o diagnóstico activo."
                return f"⚙️ **Tickets en ejecución ({cur.count()}):**\n\n" + "\n".join(f"• **{t.codigo}**: {t.titulo} ({t.estado.nombre})" for t in cur[:5])

            if any(k in texto for k in ("probar", "informe final", "pruebas")):
                prob = mis.filter(estado__codigo__in=["EN_VERIFICACION", "PENDIENTE_CONFORMIDAD", "PENDIENTE_INFORME_FINAL"])
                if not prob.exists():
                    return "📑 **Especialista UTIC:** No tienes tickets pendientes de pruebas o informe final."
                return f"📑 **Tickets por probar / informe ({prob.count()}):**\n\n" + "\n".join(f"• **{t.codigo}**: {t.titulo}" for t in prob[:5])

            if any(k in texto for k in ("sla", "tiempos de atencion asignados")):
                con_sla = mis.exclude(estado__codigo__in=["CERRADO", "CERRADO_SIN_COMPRA", "RECHAZADO", "ANULADO"]).filter(sla_horas__isnull=False)
                if not con_sla.exists():
                    return "⏱️ Ninguno de tus tickets asignados activos tiene SLA asignado todavía."
                return "⏱️ **SLAs de tus tickets asignados:**\n\n" + "\n".join(
                    f"• **{t.codigo}** ({t.prioridad or 'S/P'}): {t.sla_horas}h" for t in con_sla[:5]
                )

        # 4. SERVICIOS_GENERALES (Jefe Mantenimiento)
        if "SERVICIOS_GENERALES" in self.roles_set:
            if any(k in texto for k in ("clasificar", "derivar")):
                qs = RequerimientoMantenimiento.objects.filter(estado__codigo__in=["RECIBIDO", "VALIDADO"])
                return f"📋 **Jefatura Mantenimiento:** Hay **{qs.count()} requerimiento(s)** pendientes de clasificar o derivar."
            if any(k in texto for k in ("en curso", "infraestructura")):
                qs = RequerimientoMantenimiento.objects.filter(estado__codigo__in=["DERIVADO", "EN_MANTENIMIENTO", "REVISION_ALMACEN", "EN_ESPERA_COMPRA"])
                return f"🏗️ **Jefatura Mantenimiento:** Hay **{qs.count()} orden(es)** de mantenimiento en curso."
            if any(k in texto for k in ("informe", "revision", "revisión")):
                qs = RequerimientoMantenimiento.objects.filter(estado__codigo__in=["INFORME_REGISTRADO", "CONFORMIDAD_INFORMADA"])
                return f"📑 **Jefatura Mantenimiento:** Hay **{qs.count()} orden(es)** con informe técnico esperando revisión."
            if any(k in texto for k in ("compra", "caja chica")):
                qs = RequerimientoMantenimiento.objects.filter(estado__codigo__in=["REVISION_ALMACEN", "EN_ESPERA_COMPRA"])
                return f"🛒 **Jefatura Mantenimiento:** Hay **{qs.count()} requerimiento(s)** en revisión de almacén o espera de compra."

        # 5. AUXILIAR_SERVICIOS_GENERALES (Técnico Mantenimiento)
        if "AUXILIAR_SERVICIOS_GENERALES" in self.roles_set:
            mis_m = RequerimientoMantenimiento.objects.filter(auxiliar_asignado=self.usuario).select_related("estado")
            if any(k in texto for k in ("por recibir", "recibir orden")):
                qs = mis_m.filter(estado__codigo="DERIVADO")
                return f"🔧 **Auxiliar Mantenimiento:** Tienes **{qs.count()} orden(es)** pendientes por recibir."
            if any(k in texto for k in ("reparacion", "en reparacion", "en curso")):
                qs = mis_m.filter(estado__codigo="EN_MANTENIMIENTO", trabajo_realizado="")
                return f"🛠️ **Auxiliar Mantenimiento:** Tienes **{qs.count()} orden(es)** en reparación activa."
            if any(k in texto for k in ("probar", "informe", "pruebas")):
                qs = mis_m.filter(estado__codigo="EN_MANTENIMIENTO").exclude(trabajo_realizado="")
                return f"✅ **Auxiliar Mantenimiento:** Tienes **{qs.count()} orden(es)** listas para pruebas o informe final."
            if any(k in texto for k in ("componente", "almacen", "repuesto")):
                qs = mis_m.filter(estado_compra_componente="PENDIENTE_RECEPCION_TECNICO")
                return f"📦 **Auxiliar Mantenimiento:** Tienes **{qs.count()} componente(s)** listos en Almacén para recepción."

        # 6. DAF
        if self.roles_set & {"DAF", "JEFE_DAF"}:
            if any(k in texto for k in ("certificacion", "evaluacion", "requieren certificacion")):
                pend_eval = SolicitudCompra.objects.filter(estado="CREADO_PENDIENTE_DAF").count()
                pend_cert = SolicitudCompra.objects.filter(estado="EVALUADO_PENDIENTE_CERTIFICACION").count()
                return (
                    "💰 **Bandeja DAF:**\n\n"
                    f"• **Por evaluar inicialmente:** {pend_eval}\n"
                    f"• **Pendientes de certificación presupuestaria:** {pend_cert}"
                )
            if any(k in texto for k in ("autorizacion", "preventiva")):
                pend_aut = SolicitudCompra.objects.filter(estado="VERIFICADO_PENDIENTE_AUTORIZACION").count()
                return f"✍️ **Bandeja DAF:** Hay **{pend_aut} compra(s)** certificadas esperando autorización de Dirección."
            if any(k in texto for k in ("superan", "limite de caja")):
                c = _resumen_caja_chica()
                mayores = SolicitudCompra.objects.filter(monto_estimado__gt=c["limite_via"]).exclude(estado__in=["CERRADO_ARCHIVADO", "RECHAZADO", "ANULADO"])
                return f"📊 Hay **{mayores.count()} solicitud(es) activa(s)** que superan el límite configurado de Caja Chica (Bs. {c['limite_via']})."

        # 7. TESORERIA
        if "TESORERIA" in self.roles_set:
            if any(k in texto for k in ("pendientes de pago", "por desembolsar", "desembolso", "pagar")):
                qs = SolicitudCompra.objects.filter(estado="APROBADO_PARA_DESEMBOLSO")
                return f"🏦 **Tesorería:** Tienes **{qs.count()} solicitud(es)** autorizadas por Dirección pendientes de desembolso."
            if any(k in texto for k in ("desembolsadas", "recientemente")):
                qs = SolicitudCompra.objects.filter(estado="FONDOS_DESEMBOLSADOS")
                return f"💳 **Tesorería:** Hay **{qs.count()} compra(s)** actualmente con fondos desembolsados en curso."

        # 8. ENCARGADO_COMPRAS_ALMACEN
        if "ENCARGADO_COMPRAS_ALMACEN" in self.roles_set:
            if any(k in texto for k in ("gestion de adquisicion", "adquisicion", "en gestion")):
                cnt = SolicitudCompra.objects.filter(estado="FONDOS_DESEMBOLSADOS").count()
                return f"🛒 **Almacén y Compras:** Hay **{cnt} pedido(s)** con fondos desembolsados en gestión de compra."
            if any(k in texto for k in ("ingresar", "por ingresar")):
                cnt = SolicitudCompra.objects.filter(estado="COMPRA_REGISTRADA").count()
                return f"📥 **Almacén y Compras:** Hay **{cnt} compra(s)** registradas pendientes de ingreso/despacho."
            if any(k in texto for k in ("entrega", "listos para entrega", "entregar")):
                cnt = SolicitudCompra.objects.filter(estado__in=["COMPRA_REGISTRADA", "COMPRADO_Y_ENTREGADO"]).count()
                return f"📦 **Almacén y Compras:** Hay **{cnt} compra(s)** en etapa de entrega o firma de acta."

        # 9. DIRECTOR / ADMIN
        if self.roles_set & {"DIRECTOR", "ADMIN"}:
            if any(k in texto for k in ("resumen ejecutivo", "hoy", "estado global", "activos hay")):
                sop_tot = Ticket.objects.count()
                sop_act = Ticket.objects.exclude(estado__codigo__in=["CERRADO", "CANCELADO", "RECHAZADO", "CERRADO_SIN_COMPRA"]).count()
                mnt_tot = RequerimientoMantenimiento.objects.count()
                mnt_act = RequerimientoMantenimiento.objects.exclude(estado__codigo__in=["FINALIZADO", "CERRADO_SIN_COMPRA", "RECHAZADO", "ANULADO"]).count()
                cmp_tot = SolicitudCompra.objects.count()
                pend_vb = SolicitudCompra.objects.filter(estado="VERIFICADO_PENDIENTE_AUTORIZACION").count()
                return (
                    "🏛️ **Resumen Ejecutivo del Sistema SIA:**\n\n"
                    f"• **Soporte UTIC:** {sop_tot} tickets ({sop_act} activos)\n"
                    f"• **Mantenimiento:** {mnt_tot} requerimientos ({mnt_act} activos)\n"
                    f"• **Compras:** {cmp_tot} expedientes ({pend_vb} esperando V°B° de Dirección)"
                )
            if any(k in texto for k in ("alertas", "sla", "criticas")):
                act = Ticket.objects.exclude(estado__codigo__in=["CERRADO", "CANCELADO", "RECHAZADO", "CERRADO_SIN_COMPRA"])
                venc = act.filter(sla_fecha_limite__isnull=False, sla_fecha_limite__lt=ahora).count()
                crit = act.filter(prioridad__in=["CRITICA", "URGENTE", "ALTA"]).count()
                return f"🚨 **Alertas Operativas:** {venc} ticket(s) con SLA vencido y {crit} ticket(s) activos de prioridad Alta/Crítica."

        return None

    def _obtener_mas_urgente(self, busca_ticket=True, busca_mantenimiento=True):
        candidatos = []
        peso_prioridad = {"CRITICA": 4, "URGENTE": 4, "ALTA": 3, "MEDIA": 2, "BAJA": 1}

        if busca_ticket or not busca_mantenimiento:
            activos_ticket = self._tickets_visibles().exclude(
                estado__codigo__in=("CERRADO", "RECHAZADO", "ANULADO", "CERRADO_SIN_COMPRA")
            )
            for t in activos_ticket:
                prio_str = (t.prioridad or "").upper()
                candidatos.append({
                    "tipo": "ticket de soporte",
                    "codigo": t.codigo,
                    "titulo": t.titulo,
                    "prioridad": prio_str,
                    "peso": peso_prioridad.get(prio_str, 0),
                    "estado": t.estado.nombre if t.estado else "Activo",
                    "creado_en": t.creado_en,
                    "sla": f"{t.sla_horas}h" if t.sla_horas else None,
                })

        if busca_mantenimiento or not busca_ticket:
            activos_mantenimiento = self._mantenimientos_visibles().exclude(
                estado__codigo__in=("FINALIZADO", "RECHAZADO", "ANULADO", "CERRADO_SIN_COMPRA")
            )
            for m in activos_mantenimiento:
                prio_str = (m.prioridad_jefatura or "").upper()
                candidatos.append({
                    "tipo": "requerimiento de mantenimiento",
                    "codigo": m.codigo,
                    "titulo": m.titulo,
                    "prioridad": prio_str,
                    "peso": peso_prioridad.get(prio_str, 0),
                    "estado": m.estado.nombre if m.estado else "Activo",
                    "creado_en": m.creado_en,
                    "sla": None,
                })

        if not candidatos:
            return None

        candidatos.sort(
            key=lambda c: (c["peso"], -(c["creado_en"].timestamp() if c.get("creado_en") else 0)),
            reverse=True,
        )
        top = candidatos[0]
        if top["peso"] > 0:
            sla_txt = f" con SLA de {top['sla']}" if top["sla"] else ""
            return (
                f"El {top['tipo']} más urgente es el {top['codigo']} "
                f"(«{top['titulo']}»), clasificado con prioridad {top['prioridad']}{sla_txt} "
                f"y actualmente en estado «{top['estado']}»."
            )
        return (
            f"El {top['tipo']} activo más relevante es el {top['codigo']} "
            f"(«{top['titulo']}»), actualmente en estado «{top['estado']}» "
            "(pendiente de clasificación de prioridad por jefatura)."
        )

    def buscar(self, mensaje, historial=None):
        texto = _normalizar(mensaje)
        if not texto:
            return None

        resp_rol = self._responder_por_rol_operativo(texto)
        if resp_rol:
            return resp_rol

        busca_compra = any(x in texto for x in ("compra", "compras", "caja chica", "expediente", "cmp-"))
        busca_ticket = any(x in texto for x in (
            "ticket", "soporte", "utic", "incidencia", "reporte", "computadora",
            "impresora", "internet", "wifi", "red", "laptop", "proyector",
        ))
        busca_mantenimiento = any(x in texto for x in (
            "mantenimiento", "orden", "aire", "puerta", "electricidad", "fuga",
            "infraestructura", "reparacion", "arreglo", "grifo", "techo",
        ))
        busca_solicitud_generica = any(x in texto for x in (
            "solicitud", "requerimiento", "pedido", "caso", "problema",
        )) or (
            self._es_reciente(texto)
            and any(x in texto for x in ("mi ", "mis ", "hice", "registre", "cree", "pedi", "solicite", "reporte"))
        )

        identificador = self._identificador(mensaje)
        if identificador:
            encontrado = self._buscar_por_identificador(
                identificador, busca_ticket, busca_mantenimiento, busca_compra,
            )
            if encontrado:
                return self._respuesta_detalle(*encontrado)
            _, valor = identificador
            return f"No encontré un registro autorizado para tu rol con el código o número {valor}."

        if es_solo_superuser_tecnico(self.roles):
            return None

        if self._es_urgente(texto):
            urgente = self._obtener_mas_urgente(busca_ticket, busca_mantenimiento)
            if urgente:
                return urgente
            if busca_ticket and not busca_mantenimiento:
                return "No hay tickets de soporte activos visibles para tu rol en este momento."
            if busca_mantenimiento and not busca_ticket:
                return "No hay requerimientos de mantenimiento activos visibles para tu rol en este momento."
            return "No hay solicitudes activas visibles para tu rol en este momento."

        if self._es_conteo(texto):
            if busca_compra and not busca_ticket and not busca_mantenimiento:
                qs_c = self._compras_visibles().exclude(estado__in=("CERRADO_ARCHIVADO", "RECHAZADO", "ANULADO"))
                return f"Hay {qs_c.count()} solicitud(es) de compra activa(s) visibles para tu rol."

            if self._es_finalizado(texto):
                conteo_ticket = 0
                conteo_mantenimiento = 0
                if busca_ticket or not busca_mantenimiento:
                    conteo_ticket = self._tickets_visibles().filter(
                        estado__codigo__in=("CERRADO", "RESUELTO", "CERRADO_SIN_COMPRA")
                    ).count()
                if busca_mantenimiento or not busca_ticket:
                    conteo_mantenimiento = self._mantenimientos_visibles().filter(
                        estado__codigo__in=("FINALIZADO", "CERRADO_SIN_COMPRA")
                    ).count()
                if busca_ticket and not busca_mantenimiento:
                    return f"Hay {conteo_ticket} ticket(s) de soporte finalizado(s)."
                if busca_mantenimiento and not busca_ticket:
                    return f"Hay {conteo_mantenimiento} requerimiento(s) de mantenimiento finalizado(s)."
                total = conteo_ticket + conteo_mantenimiento
                return (
                    f"Hay {total} solicitud(es) finalizada(s) en total: "
                    f"{conteo_ticket} de soporte y {conteo_mantenimiento} de mantenimiento."
                )

            if self._es_en_proceso(texto):
                conteo_ticket = 0
                conteo_mantenimiento = 0
                if busca_ticket or not busca_mantenimiento:
                    conteo_ticket = self._tickets_visibles().filter(estado__codigo__in=ESTADOS_TICKET_EN_PROCESO).count()
                if busca_mantenimiento or not busca_ticket:
                    conteo_mantenimiento = self._mantenimientos_visibles().filter(estado__codigo__in=ESTADOS_MANTENIMIENTO_EN_PROCESO).count()
                if busca_ticket and not busca_mantenimiento:
                    return f"Hay {conteo_ticket} ticket(s) de soporte en proceso."
                if busca_mantenimiento and not busca_ticket:
                    return f"Hay {conteo_mantenimiento} requerimiento(s) de mantenimiento en proceso."
                total = conteo_ticket + conteo_mantenimiento
                return (
                    f"Hay {total} solicitud(es) en proceso: "
                    f"{conteo_ticket} de soporte y {conteo_mantenimiento} de mantenimiento."
                )

            if busca_ticket:
                activos = self._tickets_visibles().exclude(estado__codigo__in=("CERRADO", "CERRADO_SIN_COMPRA", "CANCELADO"))
                return f"Tienes {activos.count()} ticket(s) de soporte activo(s) en tu bandeja."

            if busca_mantenimiento:
                activos = self._mantenimientos_visibles().exclude(estado__codigo__in=("FINALIZADO", "CERRADO_SIN_COMPRA", "RECHAZADO", "ANULADO"))
                return f"Tienes {activos.count()} requerimiento(s) de mantenimiento activo(s) en tu bandeja."

            if busca_solicitud_generica:
                tickets = self._tickets_visibles().exclude(estado__codigo__in=("CERRADO", "CERRADO_SIN_COMPRA", "CANCELADO"))
                mantenimientos = self._mantenimientos_visibles().exclude(estado__codigo__in=("FINALIZADO", "CERRADO_SIN_COMPRA", "RECHAZADO", "ANULADO"))
                total = tickets.count() + mantenimientos.count()
                return f"Tienes {total} solicitud(es) activa(s) entre soporte y mantenimiento en tu bandeja."

        if self._es_reciente(texto):
            objeto, tipo = None, None
            if busca_mantenimiento:
                objeto, tipo = self._mantenimientos_visibles().first(), "Requerimiento"
            elif busca_ticket:
                objeto, tipo = self._tickets_visibles().first(), "Ticket"
            elif busca_solicitud_generica:
                ticket = self._tickets_visibles().first()
                mantenimiento = self._mantenimientos_visibles().first()
                if ticket and mantenimiento:
                    objeto, tipo = (
                        (ticket, "Ticket") if ticket.creado_en >= mantenimiento.creado_en
                        else (mantenimiento, "Requerimiento")
                    )
                elif ticket:
                    objeto, tipo = ticket, "Ticket"
                elif mantenimiento:
                    objeto, tipo = mantenimiento, "Requerimiento"
            if objeto:
                codigo = getattr(objeto, "codigo", f"{tipo}-{objeto.id}")
                estado = getattr(getattr(objeto, "estado", None), "nombre", "Sin estado")
                titulo = getattr(objeto, "titulo", "Sin título")
                return self._empaquetar(
                    f"El {tipo.lower()} más reciente es {codigo}: {titulo}. Estado: {estado}.",
                    objeto,
                    tipo,
                )

        candidatos = []
        if busca_ticket or not busca_mantenimiento:
            for obj in self._tickets_visibles()[:30]:
                registro = " ".join((getattr(obj, "codigo", ""), getattr(obj, "titulo", ""), getattr(obj, "descripcion", "")))
                candidatos.append((self._puntaje(texto, registro), "Ticket", obj))
        if busca_mantenimiento or not busca_ticket:
            for obj in self._mantenimientos_visibles()[:30]:
                registro = " ".join((getattr(obj, "codigo", ""), getattr(obj, "titulo", ""), getattr(obj, "descripcion", "")))
                candidatos.append((self._puntaje(texto, registro), "Requerimiento", obj))

        candidatos.sort(key=lambda item: item[0], reverse=True)
        if candidatos and candidatos[0][0] >= 0.42:
            _, tipo, obj = candidatos[0]
            return self._respuesta_detalle(tipo, obj)
        return None
