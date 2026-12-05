"""
asistente/consultas_roles.py

Handlers operativos detallados por cada uno de los 11 roles del SIA (EMI)
y catálogo estructurado de consultas sugeridas verificadas por rol.
"""

from datetime import timedelta
from decimal import Decimal

from django.db.models import Count, Q, Sum
from django.utils import timezone

from auditoria.models import Bitacora, ConfiguracionSMTP, PreferenciaSistema
from compras.models import ActaEntregaAlmacen, CotizacionCompra, ReciboTesoreria, SolicitudCompra
from mantenimiento.models import RequerimientoMantenimiento
from soporte.models import NotificacionSoporte, Ticket
from usuarios.models import (
    Area,
    BiometriaFacial,
    DelegacionAprobacion,
    InformeJefatura,
    Rol,
    RolPermiso,
    Usuario,
)

from .contexto import _resumen_caja_chica
from .diccionario import resolver_intencion_reglas
from .roles import es_solo_superuser_tecnico


def _fmt_bs(valor) -> str:
    try:
        return f"Bs. {Decimal(valor or 0):,.2f}"
    except Exception:
        return f"Bs. {valor or '0.00'}"


def _nombre_usuario(u) -> str:
    if not u:
        return "Sin asignar"
    return u.get_full_name() or getattr(u, "nombre_completo", "") or u.email


def _tarjetas(objetos, tipo: str, limite: int = 5) -> list[dict]:
    from .consultas import ConsultasConversacionales

    return [ConsultasConversacionales._item_resultado(tipo, obj) for obj in list(objetos[:limite])]


def _payload(texto: str, tickets=None, solicitudes=None) -> dict | str:
    if not tickets and not solicitudes:
        return texto
    res = {"respuesta": texto}
    if tickets:
        res["tickets"] = tickets
    if solicitudes:
        res["solicitudes"] = solicitudes
    return res


def _fmt_dt(dt, fmt: str = "%d/%m/%Y %H:%M") -> str:
    if not dt:
        return ""
    if timezone.is_aware(dt):
        dt = timezone.localtime(dt)
    return dt.strftime(fmt)


def _estado_biometria_usuario(usuario) -> str:
    bio = BiometriaFacial.objects.filter(usuario=usuario).first()
    if bio and bio.habilitado and bio.descriptor:
        fecha = _fmt_dt(bio.registrado_en) if bio.registrado_en else "fecha registrada"
        return (
            "🔐 **Tu reconocimiento facial (2FA) está ACTIVO.**\n\n"
            f"• **Registrado el:** {fecha}\n"
            "• Puedes usarlo al iniciar sesión o actualizar tu rostro desde **Mi perfil** (arriba a la derecha → *Reconocimiento facial y perfil completo*)."
        )
    return (
        "ℹ️ **Tu reconocimiento facial (2FA) está INACTIVO.**\n\n"
        "• Puedes registrar tu rostro ahora desde el encabezado superior derecho → **Reconocimiento facial y perfil completo**."
    )


def _resumen_delegaciones_usuario(usuario) -> str:
    ahora = timezone.now()
    otorgadas = DelegacionAprobacion.objects.filter(delegante=usuario, activo=True, vigencia_hasta__gte=ahora).select_related("delegado", "rol")
    recibidas = DelegacionAprobacion.objects.filter(delegado=usuario, activo=True, vigencia_hasta__gte=ahora).select_related("delegante", "rol")
    if not otorgadas.exists() and not recibidas.exists():
        return "📋 No tienes delegaciones de aprobación activas (ni otorgadas ni recibidas) en este momento."
    lineas = ["📋 **Delegaciones de aprobación vigentes:**"]
    for d in otorgadas[:5]:
        lineas.append(f"• Otorgada a **{_nombre_usuario(d.delegado)}** (`{d.rol.codigo}`) hasta {_fmt_dt(d.vigencia_hasta, '%d/%m/%Y')}")
    for d in recibidas[:5]:
        lineas.append(f"• Recibida de **{_nombre_usuario(d.delegante)}** (`{d.rol.codigo}`) hasta {_fmt_dt(d.vigencia_hasta, '%d/%m/%Y')}")
    return "\n".join(lineas)


# =====================================================================
# 1. SUPERUSER (Administrador Técnico)
# =====================================================================
def _responder_superuser(usuario, texto_norm: str, ahora):
    reglas = [
        ("bloqueados", ("bloquead", ("cuenta", "bloqueada"), ("usuario", "bloquead"))),
        ("cambio_password", ("cambio obligatorio", "deben cambiar", "temporal", ("password", "pendiente"), ("contrasena", "pendiente"))),
        ("inactivos", ("inactivo", "deshabilitad", ("usuario", "inactivo"))),
        ("smtp", ("smtp", "correo saliente", "servidor de correo", "configuracion de correo")),
        ("preferencias", ("preferencias", "parametros", "prefijos", "intentos de login", "tiempo de bloqueo")),
        ("bitacora_errores", ("eventos de seguridad", "errores en bitacora", "ultimos eventos", ("auditoria", "error"), ("bitacora", "seguridad"), "login fallido")),
        ("actividad_modulos", ("actividad por modulo", "estadisticas de bitacora", "movimiento en bitacora")),
        ("roles_areas", ("distribucion", "cuantos usuarios por rol", "cuantas areas", "roles y areas", "roles activos", "roles configurados", "cuantos roles", ("usuario", "rol"), ("rol", "activo"))),
        ("delegaciones", ("delegaciones", "suplencias", "encargaturas")),
        ("biometria", (("biometria", "cobertura"), "cuantos tienen biometria", "usuarios con biometria facial", ("biometria", "usuario"))),
        ("resumen", ("resumen", "auditoria", "seguridad", "sistema", "hoy", "alertas", ("estado", "sistema"))),
    ]
    clave = resolver_intencion_reglas(texto_norm, reglas)
    if not clave:
        return None

    if clave == "bloqueados":
        qs = Usuario.objects.filter(locked_until__gt=ahora).order_by("-locked_until")
        if not qs.exists():
            return "✅ **Seguridad:** No hay cuentas bloqueadas temporalmente en este momento."
        items = "\n".join(f"• `{u.email}` — bloqueado hasta {_fmt_dt(u.locked_until)}" for u in qs[:8])
        return f"🔒 **Cuentas bloqueadas ({qs.count()}):**\n\n{items}"

    if clave == "cambio_password":
        qs = Usuario.objects.filter(must_change_password=True, is_active=True)
        if not qs.exists():
            return "✅ No hay usuarios activos pendientes de cambio obligatorio de contraseña."
        items = "\n".join(f"• `{u.email}` (*{_nombre_usuario(u)}*)" for u in qs[:8])
        return f"🔑 **Pendientes de cambio obligatorio de contraseña ({qs.count()}):**\n\n{items}"

    if clave == "inactivos":
        qs = Usuario.objects.filter(is_active=False)
        if not qs.exists():
            return "✅ Todas las cuentas registradas se encuentran activas."
        items = "\n".join(f"• `{u.email}` (*{_nombre_usuario(u)}*)" for u in qs[:8])
        return f"⏸️ **Cuentas inactivas ({qs.count()}):**\n\n{items}"

    if clave == "smtp":
        cfg = ConfiguracionSMTP.objects.filter(activo=True).first()
        if not cfg:
            return "✉️ **SMTP:** No hay servidor SMTP activo configurado (el sistema opera con respaldo de consola en desarrollo)."
        return (
            "✉️ **Configuración SMTP activa:**\n\n"
            f"• **Perfil:** {cfg.nombre}\n"
            f"• **Host / Puerto:** `{cfg.host}:{cfg.puerto}` (TLS: {'Sí' if cfg.usar_tls else 'No'})\n"
            f"• **Remitente:** `{cfg.remitente or cfg.usuario}`"
        )

    if clave == "preferencias":
        pref = PreferenciaSistema.objects.first()
        if not pref:
            return "⚙️ No hay registro personalizado en `PreferenciaSistema`; rigen los valores base."
        return (
            "⚙️ **Parámetros globales del sistema (`PreferenciaSistema`):**\n\n"
            f"• **Institución / Unidad:** {pref.institucion} · {pref.unidad_academica}\n"
            f"• **Prefijos:** `{pref.prefijo_soporte}` (Soporte) | `{pref.prefijo_compras}` (Compras)\n"
            f"• **Umbral referencia Caja Chica:** {_fmt_bs(pref.limite_caja_chica)}\n"
            f"• **Seguridad Login:** máx. {pref.intentos_login} intentos / {pref.tiempo_bloqueo_minutos} min"
        )

    if clave == "bitacora_errores":
        evs = Bitacora.objects.filter(nivel__in=["SECURITY", "ERROR"]).order_by("-fecha")[:6]
        if not evs:
            return "✅ **Bitácora:** Sin eventos de nivel `SECURITY` o `ERROR` registrados."
        lineas = ["🚨 **Últimos eventos `SECURITY` / `ERROR` en Bitácora:**"]
        for e in evs:
            lineas.append(f"• [{e.nivel}] **{e.modulo}** (`{e.accion}`): {e.detalle[:100]}")
        return "\n".join(lineas)

    if clave == "actividad_modulos":
        desde = ahora - timedelta(days=7)
        top = Bitacora.objects.filter(fecha__gte=desde).values("modulo").annotate(n=Count("id")).order_by("-n")[:6]
        total_24 = Bitacora.objects.filter(fecha__gte=ahora - timedelta(hours=24)).count()
        lineas = [f"📊 **Actividad en Bitácora:** {total_24} evento(s) en las últimas 24 h."]
        for row in top:
            lineas.append(f"• **{row['modulo']}:** {row['n']} registros (últimos 7 días)")
        return "\n".join(lineas)

    if clave == "roles_areas":
        areas = Area.objects.filter(activo=True).count()
        roles = Rol.objects.filter(activo=True).annotate(total=Count("usuarios_asignados", filter=Q(usuarios_asignados__activo=True))).order_by("-total")
        lineas = [f"👥 **Estructura RBAC:** {areas} área(s) activas y {roles.count()} rol(es) configurados:"]
        for r in roles[:11]:
            lineas.append(f"• `{r.codigo}` ({r.nombre}): **{r.total}** usuario(s)")
        return "\n".join(lineas)

    if clave == "delegaciones":
        act = DelegacionAprobacion.objects.filter(activo=True, vigencia_hasta__gte=ahora).select_related("delegante", "delegado", "rol")
        if not act.exists():
            return "📋 No existen delegaciones de aprobación vigentes en el sistema."
        lineas = [f"📋 **Delegaciones vigentes ({act.count()}):**"]
        for d in act[:6]:
            lineas.append(f"• **{_nombre_usuario(d.delegante)}** → **{_nombre_usuario(d.delegado)}** (`{d.rol.codigo}`) hasta {_fmt_dt(d.vigencia_hasta, '%d/%m/%Y')}")
        return "\n".join(lineas)

    if clave == "biometria":
        tot_u = Usuario.objects.filter(is_active=True).count()
        hab = BiometriaFacial.objects.filter(habilitado=True).count()
        return f"🧬 **Cobertura de Biometría Facial:** **{hab}** de **{tot_u}** usuarios activos tienen rostro registrado y habilitado."

    # resumen por defecto para Superuser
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
        f"• **SMTP activo:** {'Sí' if smtp else 'No (consola desarrollo)'} | **Umbral Caja Chica:** {_fmt_bs(lim)}"
    )


# =====================================================================
# 2. JEFE_UTIC
# =====================================================================
def _responder_jefe_utic(usuario, texto_norm: str, ahora):
    reglas = [
        ("sin_asignar", ("sin asignar", "nuevos", "pendientes de asign", "por validar", ("asignar", "pendiente"))),
        ("por_clasificar", ("clasificar", "sin prioridad", "pendientes de prioridad")),
        ("carga", ("carga", "especialistas", "sugerencia asignacion", ("carga", "tecnico"))),
        ("desglose_tecnicos", ("quien tiene que", "tickets por especialista", "asignados por tecnico")),
        ("sla", ("sla", "vencer", "vencido", ("tiempo", "vencido"))),
        ("red_servidores", ("red o servidores", "incidente de red", "tickets de red", "servidores", "prioridad alta")),
        ("compras_viabilidad", ("viabilidad", "requerimiento de componente", "aprobar componente", "solicitudes de repuestos")),
        ("espera_compra", ("espera de compra", "en compra", "componentes pendientes")),
        ("retrabajo", ("retrabajo", "no conformidad", "reabiertos", "reabierto")),
        ("pend_conformidad", ("esperando conformidad", "por confirmar", "conformidad del usuario")),
        ("validacion_cierre", ("validacion", "cierre", "pendientes de informe", "por cerrar", "informe final")),
        ("pend_director", ("recepcion de direccion", "enviados a direccion", "director sin recibir")),
        ("estadisticas_prioridad", ("por prioridad", "por categoria", "estadisticas", "cumplimiento sla", "resumen de soporte")),
        ("informes_jefatura", ("informes de jefatura", "mis informes")),
    ]
    clave = resolver_intencion_reglas(texto_norm, reglas)
    if not clave:
        return None

    activos = Ticket.objects.exclude(estado__codigo__in=["CERRADO", "CERRADO_SIN_COMPRA", "RECHAZADO", "ANULADO"]).select_related("estado", "categoria", "tecnico_asignado")

    if clave == "sin_asignar":
        qs = Ticket.objects.filter(estado__codigo__in=["NUEVO", "BORRADOR", "VALIDADO"]).select_related("estado", "tecnico_asignado").order_by("-creado_en")
        cnt = qs.count()
        if cnt == 0:
            return "📥 **Jefatura UTIC:** No tienes tickets nuevos sin asignar en este momento."
        ejemplos = "\n".join(f"• `{t.codigo}`: {t.titulo} (*{t.estado.nombre}*)" for t in qs[:5])
        return _payload(f"📥 **Jefatura UTIC:** Hay **{cnt} ticket(s)** nuevos o validados sin asignar:\n\n{ejemplos}", tickets=_tarjetas(qs, "Ticket"))

    if clave == "por_clasificar":
        qs = activos.filter(Q(prioridad__isnull=True) | Q(prioridad="")).order_by("-creado_en")
        if not qs.exists():
            return "✅ **Jefatura UTIC:** Todos los tickets activos ya tienen prioridad clasificada."
        lista = "\n".join(f"• `{t.codigo}`: {t.titulo}" for t in qs[:5])
        return _payload(f"🏷️ **Pendientes de clasificación ({qs.count()}):**\n\n{lista}", tickets=_tarjetas(qs, "Ticket"))

    if clave == "carga":
        from .consultas import ConsultasConversacionales
        return ConsultasConversacionales(usuario)._sugerir_especialista_utic()

    if clave == "desglose_tecnicos":
        por_tec = activos.filter(tecnico_asignado__isnull=False).values("tecnico_asignado__nombre_completo", "tecnico_asignado__email").annotate(n=Count("id")).order_by("-n")
        if not por_tec:
            return "📋 Ningún especialista tiene tickets activos asignados en este momento."
        lineas = ["👨‍💻 **Carga detallada por especialista UTIC:**"]
        for r in por_tec:
            nom = r["tecnico_asignado__nombre_completo"] or r["tecnico_asignado__email"]
            lineas.append(f"• **{nom}:** {r['n']} ticket(s) activo(s)")
        return "\n".join(lineas)

    if clave == "sla":
        venc = activos.filter(sla_fecha_limite__isnull=False, sla_fecha_limite__lt=ahora)
        prox = activos.filter(sla_fecha_limite__isnull=False, sla_fecha_limite__gte=ahora, sla_fecha_limite__lte=ahora + timedelta(hours=2))
        return _payload(
            "⏱️ **Alertas SLA - Jefatura UTIC (Regla R04):**\n\n"
            f"• 🔴 **SLA vencidos:** {venc.count()}\n"
            f"• 🟠 **Próximos a vencer (<= 2h):** {prox.count()}"
            + ("\n• **Vencidos:** " + ", ".join(f"`{c}`" for c in venc.values_list("codigo", flat=True)[:5]) if venc.exists() else ""),
            tickets=_tarjetas(venc if venc.exists() else prox, "Ticket"),
        )

    if clave == "red_servidores":
        qs = activos.filter(Q(categoria__codigo__in=["RED", "SERVIDORES"]) | Q(prioridad__in=["CRITICA", "ALTA", "URGENTE"])).order_by("-creado_en")
        if not qs.exists():
            return "✅ No hay incidentes activos de Red/Servidores o prioridad Alta."
        lista = "\n".join(f"• `{t.codigo}` ({t.prioridad or 'S/P'}): {t.titulo}" for t in qs[:5])
        return _payload(f"🚨 **Incidentes críticos / Red y Servidores ({qs.count()}):**\n\n{lista}", tickets=_tarjetas(qs, "Ticket"))

    if clave == "compras_viabilidad":
        qs = activos.filter(estado_compra_componente="SOLICITADA")
        if not qs.exists():
            return "✅ No hay requerimientos de componentes esperando validación de viabilidad."
        lista = "\n".join(f"• `{t.codigo}`: {t.componente_requerido or t.titulo} ({_fmt_bs(t.costo_estimado)})" for t in qs[:5])
        return _payload(f"🛒 **Pendientes de viabilidad de compra ({qs.count()}):**\n\n{lista}", tickets=_tarjetas(qs, "Ticket"))

    if clave == "espera_compra":
        qs = activos.filter(requiere_compra=True, estado_compra_componente__in=["SOLICITADA", "VIABLE", "PENDIENTE_RECEPCION_TECNICO"])
        if not qs.exists():
            return "✅ Ningún ticket está detenido esperando compra."
        lista = "\n".join(f"• `{t.codigo}` → `{t.codigo_compra_vinculada or 'sin expediente'}` ({t.estado_compra_componente})" for t in qs[:5])
        return _payload(f"⏳ **Tickets en espera de componente ({qs.count()}):**\n\n{lista}", tickets=_tarjetas(qs, "Ticket"))

    if clave == "retrabajo":
        qs = Ticket.objects.filter(rework_count__gt=0).select_related("estado", "tecnico_asignado").order_by("-actualizado_en")
        if not qs.exists():
            return "✅ No hay tickets con retrabajo o reapertura registrados."
        lista = "\n".join(f"• `{t.codigo}` ({t.rework_count}x): {t.titulo} — *{t.estado.nombre}*" for t in qs[:5])
        return _payload(f"🔁 **Tickets con retrabajo / reapertura ({qs.count()}):**\n\n{lista}", tickets=_tarjetas(qs, "Ticket"))

    if clave == "pend_conformidad":
        qs = Ticket.objects.filter(estado__codigo="PENDIENTE_CONFORMIDAD").select_related("estado", "tecnico_asignado")
        return _payload(f"📝 **Esperando conformidad del solicitante:** {qs.count()} ticket(s).", tickets=_tarjetas(qs, "Ticket"))

    if clave == "validacion_cierre":
        pend = Ticket.objects.filter(estado__codigo__in=["PENDIENTE_INFORME_FINAL", "PENDIENTE_CONFORMIDAD"]).select_related("estado", "tecnico_asignado")
        return _payload(f"📑 **Jefatura UTIC:** Hay **{pend.count()} ticket(s)** pendientes de validación de conformidad o informe final para cierre.", tickets=_tarjetas(pend, "Ticket"))

    if clave == "pend_director":
        qs = Ticket.objects.filter(estado__codigo="CERRADO", informe_elevado_en__isnull=False, informe_recibido_director_en__isnull=True)
        return f"🏛️ **Pendientes de recepción por Dirección:** {qs.count()} informe(s) de cierre elevados."

    if clave == "estadisticas_prioridad":
        por_prio = Ticket.objects.values("prioridad").annotate(n=Count("id")).order_by("-n")
        cumpl = Ticket.objects.filter(sla_cumplido=True).count()
        incumpl = Ticket.objects.filter(sla_cumplido=False).count()
        det = ", ".join(f"{r['prioridad'] or 'Sin definir'}: **{r['n']}**" for r in por_prio)
        return f"📊 **Métricas de Soporte UTIC:**\n\n• **Por prioridad:** {det or 'Sin datos'}\n• **SLA cumplido:** {cumpl} | **SLA incumplido:** {incumpl}"

    if clave == "informes_jefatura":
        qs = InformeJefatura.objects.filter(Q(jefe=usuario) | Q(jefatura__icontains="UTIC")).order_by("-creado_en")
        if not qs.exists():
            return "🗂️ No hay informes de jefatura UTIC registrados aún."
        lineas = [f"• **{i.titulo}** ({i.periodo or 's/p'}) — {'Enviado' if i.enviado_director else 'Borrador'}" for i in qs[:5]]
        return f"🗂️ **Informes de Jefatura UTIC ({qs.count()}):**\n\n" + "\n".join(lineas)

    return None


# =====================================================================
# 3. ESPECIALISTA (Soporte UTIC)
# =====================================================================
def _responder_especialista(usuario, texto_norm: str, ahora):
    reglas = [
        ("por_recibir", ("por recibir", "asignados por recibir", "nuevos asignados")),
        ("diagnostico", (("diagnostico", "pendiente"), "por diagnosticar", "en diagnostico")),
        ("ejecucion", ("ejecucion", "en curso", "reparacion", "por intervenir")),
        ("pruebas", ("probar", "informe final", "pruebas", "por probar")),
        ("retrabajo", ("retrabajo", "no conformidad", "falla reportada", "devueltos")),
        ("componentes_listos", ("componentes listos", "llego a almacen", "recoger componente", "entregado por almacen", ("componente", "almacen"))),
        ("requerimientos_compra", ("requerimientos de compra", "estado de compra", "mis compras de repuestos", ("compra", "componente"))),
        ("sla_vencidos", ("sla vencido", "por vencer", "atrasados")),
        ("sla", ("sla", "tiempos de atencion", "plazos")),
        ("apoyo", ("apoyo", "especialista de apoyo", "colaborando")),
        ("historial", ("cerrados", "finalizados", "historial", "atendidos este mes")),
    ]
    clave = resolver_intencion_reglas(texto_norm, reglas)
    if not clave:
        return None

    mis = Ticket.objects.filter(tecnico_asignado=usuario).select_related("estado", "categoria").order_by("-creado_en")

    if clave == "por_recibir":
        rec = mis.filter(estado__codigo="ASIGNADO")
        if not rec.exists():
            return "💻 **Especialista UTIC:** No tienes tickets nuevos por recibir."
        return _payload(f"💻 **Tickets por recibir ({rec.count()}):**\n\n" + "\n".join(f"• `{t.codigo}`: {t.titulo}" for t in rec[:5]), tickets=_tarjetas(rec, "Ticket"))

    if clave == "diagnostico":
        qs = mis.filter(estado__codigo__in=["EN_ANALISIS", "EN_DIAGNOSTICO"])
        if not qs.exists():
            return "🔍 **Especialista UTIC:** No tienes tickets en etapa de diagnóstico."
        return _payload(f"🔍 **Tickets en diagnóstico ({qs.count()}):**\n\n" + "\n".join(f"• `{t.codigo}`: {t.titulo}" for t in qs[:5]), tickets=_tarjetas(qs, "Ticket"))

    if clave == "ejecucion":
        cur = mis.filter(estado__codigo__in=["EN_ANALISIS", "EN_DIAGNOSTICO", "EN_EJECUCION"])
        if not cur.exists():
            return "⚙️ **Especialista UTIC:** No tienes tickets en ejecución o diagnóstico activo."
        return _payload(f"⚙️ **Tickets en ejecución ({cur.count()}):**\n\n" + "\n".join(f"• `{t.codigo}`: {t.titulo} (*{t.estado.nombre}*)" for t in cur[:5]), tickets=_tarjetas(cur, "Ticket"))

    if clave == "pruebas":
        prob = mis.filter(estado__codigo__in=["EN_VERIFICACION", "PENDIENTE_CONFORMIDAD", "PENDIENTE_INFORME_FINAL"])
        if not prob.exists():
            return "📑 **Especialista UTIC:** No tienes tickets pendientes de pruebas o informe final."
        return _payload(f"📑 **Tickets por probar / informe ({prob.count()}):**\n\n" + "\n".join(f"• `{t.codigo}`: {t.titulo}" for t in prob[:5]), tickets=_tarjetas(prob, "Ticket"))

    if clave == "retrabajo":
        qs = mis.filter(rework_count__gt=0).exclude(estado__codigo__in=["CERRADO", "CERRADO_SIN_COMPRA"])
        if not qs.exists():
            return "✅ No tienes tickets devueltos por no conformidad del usuario."
        return _payload(f"🔁 **Tickets con retrabajo ({qs.count()}):**\n\n" + "\n".join(f"• `{t.codigo}` ({t.rework_count}x): {t.observaciones_usuario or t.titulo}" for t in qs[:5]), tickets=_tarjetas(qs, "Ticket"))

    if clave == "componentes_listos":
        qs = mis.filter(estado_compra_componente__in=["ENTREGADA", "PENDIENTE_RECEPCION_TECNICO"])
        if not qs.exists():
            return "📦 No tienes componentes pendientes de recoger o recién entregados por Almacén."
        return _payload(f"📦 **Componentes listos / entregados ({qs.count()}):**\n\n" + "\n".join(f"• `{t.codigo}`: **{t.componente_requerido}** (`{t.codigo_compra_vinculada}`)" for t in qs[:5]), tickets=_tarjetas(qs, "Ticket"))

    if clave == "requerimientos_compra":
        qs = mis.filter(requiere_compra=True).exclude(estado__codigo__in=["CERRADO", "CERRADO_SIN_COMPRA"])
        if not qs.exists():
            return "🛒 No tienes requerimientos de compra activos en tus tickets."
        return _payload(f"🛒 **Requerimientos de compra de tus tickets ({qs.count()}):**\n\n" + "\n".join(f"• `{t.codigo}`: {t.componente_requerido} — *{t.estado_compra_componente or 'pendiente'}* (`{t.codigo_compra_vinculada or 'sin exp.'}`)" for t in qs[:5]), tickets=_tarjetas(qs, "Ticket"))

    if clave == "sla_vencidos":
        act = mis.exclude(estado__codigo__in=["CERRADO", "CERRADO_SIN_COMPRA", "RECHAZADO", "ANULADO"])
        venc = act.filter(sla_fecha_limite__isnull=False, sla_fecha_limite__lt=ahora)
        prox = act.filter(sla_fecha_limite__isnull=False, sla_fecha_limite__gte=ahora, sla_fecha_limite__lte=ahora + timedelta(hours=2))
        return f"⏱️ **Alertas SLA personales:** {venc.count()} vencido(s) y {prox.count()} próximo(s) a vencer (<= 2h)."

    if clave == "sla":
        con_sla = mis.exclude(estado__codigo__in=["CERRADO", "CERRADO_SIN_COMPRA", "RECHAZADO", "ANULADO"]).filter(sla_horas__isnull=False)
        if not con_sla.exists():
            return "⏱️ Ninguno de tus tickets asignados activos tiene SLA asignado todavía."
        return "⏱️ **SLAs de tus tickets asignados:**\n\n" + "\n".join(f"• `{t.codigo}` ({t.prioridad or 'S/P'}): **{t.sla_horas}h**" for t in con_sla[:5])

    if clave == "apoyo":
        qs = Ticket.objects.filter(especialistas_apoyo=usuario).select_related("estado")
        return _payload(f"🤝 Figuras como **especialista de apoyo** en **{qs.count()} ticket(s)**.", tickets=_tarjetas(qs, "Ticket"))

    if clave == "historial":
        qs = mis.filter(estado__codigo__in=["CERRADO", "CERRADO_SIN_COMPRA"])
        return f"📚 **Historial técnico:** Has completado **{qs.count()} ticket(s)** cerrados en total."

    return None


# =====================================================================
# 4. SERVICIOS_GENERALES (Jefe de Mantenimiento)
# =====================================================================
def _responder_servicios_generales(usuario, texto_norm: str, ahora):
    reglas = [
        ("clasificar", ("clasificar", "derivar", "por validar", "nuevos")),
        ("carga_auxiliares", ("carga", "auxiliares", "disponibilidad", "sugerencia asignacion", "a quien derivo")),
        ("derivados_sin_iniciar", ("derivados", "sin iniciar", "no han iniciado")),
        ("en_curso", ("en curso", "infraestructura", "en reparacion")),
        ("espera_compra", ("compra", "caja chica", "almacen", "espera de compra", "no viable")),
        ("viabilidad", ("viabilidad", "validar compra", "pendientes de viabilidad")),
        ("esperando_conformidad", ("conformidad del solicitante", "esperando conformidad", "informe registrado")),
        ("listos_informe_final", ("elaborar informe final", "conformidad informada", "informe final pendiente")),
        ("informe_revision", ("informe", "revision")),
        ("retrabajo", ("retrabajo", "no conformidad", "devueltos")),
        ("pend_director", ("recepcion de direccion", "enviados a direccion", "reporte mensual")),
        ("estadisticas", ("por prioridad", "por area", "estadisticas", "resumen de mantenimiento")),
        ("informes_jefatura", ("informes de jefatura", "mis informes")),
    ]
    clave = resolver_intencion_reglas(texto_norm, reglas)
    if not clave:
        return None

    if clave == "clasificar":
        qs = RequerimientoMantenimiento.objects.filter(estado__codigo__in=["RECIBIDO", "VALIDADO"]).select_related("estado")
        return _payload(f"📋 **Jefatura Mantenimiento:** Hay **{qs.count()} requerimiento(s)** pendientes de validar, clasificar o derivar.", solicitudes=_tarjetas(qs, "Requerimiento"))

    if clave == "carga_auxiliares":
        auxs = Usuario.objects.filter(is_active=True, roles_asignados__rol__codigo="AUXILIAR_SERVICIOS_GENERALES", roles_asignados__activo=True).distinct()
        if not auxs.exists():
            return "No hay auxiliares de mantenimiento activos registrados."
        lineas = ["👷 **Carga actual de Auxiliares de Mantenimiento:**"]
        for a in auxs:
            cnt = RequerimientoMantenimiento.objects.filter(auxiliar_asignado=a, estado__codigo__in=["DERIVADO", "EN_MANTENIMIENTO", "REVISION_ALMACEN", "EN_ESPERA_COMPRA"]).count()
            lineas.append(f"• **{_nombre_usuario(a)}** (`{a.email}`): {cnt} orden(es) activa(s)")
        return "\n".join(lineas)

    if clave == "derivados_sin_iniciar":
        qs = RequerimientoMantenimiento.objects.filter(estado__codigo="DERIVADO").select_related("estado", "auxiliar_asignado")
        return _payload(f"🕒 **Órdenes derivadas pendientes de atención ({qs.count()}).**", solicitudes=_tarjetas(qs, "Requerimiento"))

    if clave == "en_curso":
        qs = RequerimientoMantenimiento.objects.filter(estado__codigo__in=["DERIVADO", "EN_MANTENIMIENTO", "REVISION_ALMACEN", "EN_ESPERA_COMPRA"]).select_related("estado", "auxiliar_asignado")
        return _payload(f"🏗️ **Jefatura Mantenimiento:** Hay **{qs.count()} orden(es)** de mantenimiento en curso.", solicitudes=_tarjetas(qs, "Requerimiento"))

    if clave == "viabilidad":
        qs = RequerimientoMantenimiento.objects.filter(estado_compra_componente="SOLICITADA").select_related("estado", "auxiliar_asignado")
        return _payload(f"🛒 **Requieren validación de viabilidad:** {qs.count()} requerimiento(s).", solicitudes=_tarjetas(qs, "Requerimiento"))

    if clave == "espera_compra":
        qs = RequerimientoMantenimiento.objects.filter(estado__codigo__in=["REVISION_ALMACEN", "EN_ESPERA_COMPRA"]).select_related("estado", "auxiliar_asignado")
        return _payload(f"🛒 **Jefatura Mantenimiento:** Hay **{qs.count()} requerimiento(s)** en revisión de almacén o espera de compra.", solicitudes=_tarjetas(qs, "Requerimiento"))

    if clave == "esperando_conformidad":
        qs = RequerimientoMantenimiento.objects.filter(estado__codigo="INFORME_REGISTRADO").select_related("estado", "auxiliar_asignado")
        return _payload(f"📝 **Esperando conformidad del solicitante:** {qs.count()} orden(es) con informe técnico registrado.", solicitudes=_tarjetas(qs, "Requerimiento"))

    if clave == "listos_informe_final":
        qs = RequerimientoMantenimiento.objects.filter(estado__codigo="CONFORMIDAD_INFORMADA", informe_elevado_en__isnull=True).select_related("estado", "auxiliar_asignado")
        return _payload(f"📄 **Listos para tu informe final:** {qs.count()} orden(es) ya cuentan con conformidad del solicitante.", solicitudes=_tarjetas(qs, "Requerimiento"))

    if clave == "informe_revision":
        qs = RequerimientoMantenimiento.objects.filter(estado__codigo__in=["INFORME_REGISTRADO", "CONFORMIDAD_INFORMADA"]).select_related("estado", "auxiliar_asignado")
        return _payload(f"📑 **Jefatura Mantenimiento:** Hay **{qs.count()} orden(es)** con informe técnico esperando revisión.", solicitudes=_tarjetas(qs, "Requerimiento"))

    if clave == "retrabajo":
        qs = RequerimientoMantenimiento.objects.filter(rework_count__gt=0).select_related("estado", "auxiliar_asignado")
        return _payload(f"🔁 **Órdenes con retrabajo por no conformidad:** {qs.count()}.", solicitudes=_tarjetas(qs, "Requerimiento"))

    if clave == "pend_director":
        qs = RequerimientoMantenimiento.objects.filter(estado__codigo="CONFORMIDAD_INFORMADA", informe_elevado_en__isnull=False, informe_recibido_director_en__isnull=True)
        return f"🏛️ **Informes de Mantenimiento esperando recepción de Dirección:** {qs.count()}."

    if clave == "estadisticas":
        tot = RequerimientoMantenimiento.objects.count()
        fin = RequerimientoMantenimiento.objects.filter(estado__codigo__in=["FINALIZADO", "CERRADO_SIN_COMPRA"]).count()
        por_prio = RequerimientoMantenimiento.objects.values("prioridad_jefatura").annotate(n=Count("id")).order_by("-n")
        det = ", ".join(f"{r['prioridad_jefatura'] or 'Sin definir'}: **{r['n']}**" for r in por_prio)
        return f"📊 **Resumen Mantenimiento:** Total **{tot}** requerimientos (**{fin}** finalizados).\n• **Por prioridad:** {det}"

    if clave == "informes_jefatura":
        qs = InformeJefatura.objects.filter(Q(jefe=usuario) | Q(jefatura__icontains="MANTENIMIENTO") | Q(jefatura__icontains="SERVICIOS")).order_by("-creado_en")
        if not qs.exists():
            return "🗂️ No hay informes mensuales de mantenimiento registrados todavía."
        return "🗂️ **Informes de Mantenimiento:**\n\n" + "\n".join(f"• **{i.titulo}** ({i.periodo or 's/p'})" for i in qs[:5])

    return None


# =====================================================================
# 5. AUXILIAR_SERVICIOS_GENERALES (Técnico de Mantenimiento)
# =====================================================================
def _responder_auxiliar(usuario, texto_norm: str, ahora):
    reglas = [
        ("por_recibir", ("por recibir", "recibir orden", "derivad")),
        ("componentes", ("componente", "almacen", "repuesto")),
        ("espera_compra", ("en espera de compra", "revision de almacen", "pendiente de compra")),
        ("retrabajo", ("retrabajo", "no conformidad", "observaciones del solicitante")),
        ("reparacion", ("reparacion", "en reparacion", "en curso")),
        ("probar", ("probar", "informe", "pruebas")),
        ("esperando_conformidad", ("esperando conformidad", "informe registrado", "por confirmar")),
        ("historial", ("finalizados", "cerrados", "completados", "historial")),
    ]
    clave = resolver_intencion_reglas(texto_norm, reglas)
    if not clave:
        return None

    mis_m = RequerimientoMantenimiento.objects.filter(auxiliar_asignado=usuario).select_related("estado").order_by("-creado_en")

    if clave == "por_recibir":
        qs = mis_m.filter(estado__codigo="DERIVADO")
        return _payload(f"🔧 **Auxiliar Mantenimiento:** Tienes **{qs.count()} orden(es)** pendientes por recibir.", solicitudes=_tarjetas(qs, "Requerimiento"))

    if clave == "componentes":
        qs = mis_m.filter(estado_compra_componente="PENDIENTE_RECEPCION_TECNICO")
        return _payload(f"📦 **Auxiliar Mantenimiento:** Tienes **{qs.count()} componente(s)** listos en Almacén para recepción.", solicitudes=_tarjetas(qs, "Requerimiento"))

    if clave == "espera_compra":
        qs = mis_m.filter(estado__codigo__in=["REVISION_ALMACEN", "EN_ESPERA_COMPRA"])
        return _payload(f"⏳ **En revisión de Almacén / compra:** Tienes **{qs.count()} orden(es)**.", solicitudes=_tarjetas(qs, "Requerimiento"))

    if clave == "retrabajo":
        qs = mis_m.filter(rework_count__gt=0).exclude(estado__codigo__in=["FINALIZADO", "CERRADO_SIN_COMPRA"])
        if not qs.exists():
            return "✅ No tienes órdenes devueltas por no conformidad."
        return _payload(f"🔁 **Órdenes con retrabajo ({qs.count()}):**\n\n" + "\n".join(f"• `{m.codigo}`: {m.observaciones_conformidad or m.titulo}" for m in qs[:5]), solicitudes=_tarjetas(qs, "Requerimiento"))

    if clave == "reparacion":
        qs = mis_m.filter(estado__codigo="EN_MANTENIMIENTO", trabajo_realizado="")
        return _payload(f"🛠️ **Auxiliar Mantenimiento:** Tienes **{qs.count()} orden(es)** en reparación activa.", solicitudes=_tarjetas(qs, "Requerimiento"))

    if clave == "probar":
        qs = mis_m.filter(estado__codigo="EN_MANTENIMIENTO").exclude(trabajo_realizado="")
        return _payload(f"✅ **Auxiliar Mantenimiento:** Tienes **{qs.count()} orden(es)** listas para pruebas o informe final.", solicitudes=_tarjetas(qs, "Requerimiento"))

    if clave == "esperando_conformidad":
        qs = mis_m.filter(estado__codigo="INFORME_REGISTRADO")
        return _payload(f"📝 **Esperando conformidad del solicitante:** {qs.count()} orden(es).", solicitudes=_tarjetas(qs, "Requerimiento"))

    if clave == "historial":
        qs = mis_m.filter(estado__codigo__in=["FINALIZADO", "CERRADO_SIN_COMPRA"])
        return f"📚 **Historial Técnico:** Has finalizado **{qs.count()} orden(es)** de mantenimiento."

    return None


# =====================================================================
# 6. DAF
# =====================================================================
def _responder_daf(usuario, texto_norm: str, ahora):
    reglas = [
        ("certificacion", ("certificacion", "evaluacion", "requieren certificacion", ("pendiente", "certificacion"), ("pendiente", "evaluacion"))),
        ("autorizacion", ("autorizacion", "preventiva", "esperando visto bueno", "visto bueno de direccion")),
        ("superan", ("superan", "limite de caja", "mayores a")),
        ("documentos_faltantes", ("documentacion faltante", "faltan documentos", "expedientes incompletos", "sin poa", "sin proforma")),
        ("cotizaciones", ("cotizaciones", "comparativo", "proveedores")),
        ("por_via", ("por via", "caja chica vs finanzas", "por modulo", "desglose de compras")),
        ("monto_comprometido", ("monto comprometido", "presupuesto comprometido", "monto ejecutado", "gastado este mes")),
        ("rechazados", ("rechazad", "expedientes rechazados")),
        ("delegaciones", ("delegaciones", "mis delegaciones")),
    ]
    clave = resolver_intencion_reglas(texto_norm, reglas)
    if not clave:
        return None

    if clave == "certificacion":
        pe = SolicitudCompra.objects.filter(estado="CREADO_PENDIENTE_DAF")
        pc = SolicitudCompra.objects.filter(estado="EVALUADO_PENDIENTE_CERTIFICACION")
        return _payload(
            "💰 **Bandeja DAF:**\n\n"
            f"• **Por evaluar inicialmente:** {pe.count()}\n"
            f"• **Pendientes de certificación presupuestaria:** {pc.count()}",
            solicitudes=_tarjetas(pe if pe.exists() else pc, "Compra"),
        )

    if clave == "autorizacion":
        qs = SolicitudCompra.objects.filter(estado="VERIFICADO_PENDIENTE_AUTORIZACION")
        return _payload(f"✍️ **Bandeja DAF:** Hay **{qs.count()} compra(s)** certificadas esperando autorización de Dirección.", solicitudes=_tarjetas(qs, "Compra"))

    if clave == "superan":
        c = _resumen_caja_chica()
        qs = SolicitudCompra.objects.filter(monto_estimado__gt=c["limite_via"]).exclude(estado__in=["CERRADO_ARCHIVADO", "RECHAZADO", "ANULADO"])
        return _payload(f"📊 Hay **{qs.count()} solicitud(es) activa(s)** que superan el límite configurado de Caja Chica ({_fmt_bs(c['limite_via'])}).", solicitudes=_tarjetas(qs, "Compra"))

    if clave == "documentos_faltantes":
        from compras.expediente import documentos_faltantes
        pend = SolicitudCompra.objects.filter(estado__in=["CREADO_PENDIENTE_DAF", "EVALUADO_PENDIENTE_CERTIFICACION"])
        incompletos = [(s, documentos_faltantes(s)) for s in pend[:30]]
        incompletos = [(s, f) for s, f in incompletos if f]
        if not incompletos:
            return "✅ Todos los expedientes pendientes de evaluación/certificación tienen su documentación completa."
        lineas = [f"• `{s.codigo}`: falta {', '.join(f)}" for s, f in incompletos[:6]]
        return _payload(f"⚠️ **Expedientes con documentación pendiente ({len(incompletos)}):**\n\n" + "\n".join(lineas), solicitudes=_tarjetas([s for s, _ in incompletos], "Compra"))

    if clave == "cotizaciones":
        con_cot = SolicitudCompra.objects.annotate(ncot=Count("cotizaciones")).filter(ncot__gt=0)
        sel = CotizacionCompra.objects.filter(seleccionada=True).count()
        return f"🧾 **Cotizaciones en compras:** {con_cot.count()} expediente(s) tienen cotizaciones comparables cargadas ({sel} con proveedor seleccionado)."

    if clave == "por_via":
        act = SolicitudCompra.objects.exclude(estado__in=["CERRADO_ARCHIVADO", "RECHAZADO", "ANULADO"])
        cc = act.filter(via_adquisicion="CAJA_CHICA").count()
        fin = act.filter(via_adquisicion="FINANZAS").count()
        sop = act.filter(origen_modulo="SOPORTE").count()
        mnt = act.filter(origen_modulo="MANTENIMIENTO").count()
        dir_c = act.filter(origen_modulo="COMPRAS").count()
        return (
            f"📊 **Compras activas ({act.count()}):**\n\n"
            f"• **Por vía:** Caja Chica **{cc}** | Finanzas **{fin}**\n"
            f"• **Por origen:** Soporte **{sop}** | Mantenimiento **{mnt}** | Compra directa **{dir_c}**"
        )

    if clave == "monto_comprometido":
        comp = SolicitudCompra.objects.filter(estado__in=["EVALUADO_PENDIENTE_CERTIFICACION", "VERIFICADO_PENDIENTE_AUTORIZACION", "APROBADO_PARA_DESEMBOLSO"]).aggregate(t=Sum("monto_estimado"))["t"] or Decimal("0.00")
        eje = SolicitudCompra.objects.filter(monto_real__isnull=False, creado_en__month=ahora.month, creado_en__year=ahora.year).aggregate(t=Sum("monto_real"))["t"] or Decimal("0.00")
        return f"💵 **Ejecución financiera:**\n\n• **Comprometido en curso:** {_fmt_bs(comp)}\n• **Ejecutado real del mes:** {_fmt_bs(eje)}"

    if clave == "rechazados":
        qs = SolicitudCompra.objects.filter(estado="RECHAZADO").order_by("-actualizado_en")
        return _payload(f"⛔ **Expedientes rechazados:** {qs.count()} registro(s).", solicitudes=_tarjetas(qs, "Compra"))

    if clave == "delegaciones":
        return _resumen_delegaciones_usuario(usuario)

    return None


# =====================================================================
# 7. TESORERIA
# =====================================================================
def _responder_tesoreria(usuario, texto_norm: str, ahora):
    reglas = [
        ("pend_pago", ("pendientes de pago", "por desembolsar", "desembolso", "pagar", ("autorizadas", "desembolso"))),
        ("recibos_pend", ("recibos pendientes", "pendientes de firma", "subir recibo", "recibos emitidos")),
        ("desembolsadas", ("desembolsadas", "recientemente", "en ejecucion")),
        ("descargo", ("descargo", "liquidacion", "por liquidar")),
        ("monto_mes", ("monto total", "cuanto se desembolso", "total desembolsado", "desembolsado este mes")),
        ("cerradas", ("cerradas", "liquidadas", "archivadas")),
    ]
    clave = resolver_intencion_reglas(texto_norm, reglas)
    if not clave:
        return None

    if clave == "pend_pago":
        qs = SolicitudCompra.objects.filter(estado="APROBADO_PARA_DESEMBOLSO")
        tot = qs.aggregate(t=Sum("monto_estimado"))["t"] or Decimal("0.00")
        return _payload(f"🏦 **Tesorería:** Tienes **{qs.count()} solicitud(es)** autorizadas por Dirección pendientes de desembolso (estimado: **{_fmt_bs(tot)}**).", solicitudes=_tarjetas(qs, "Compra"))

    if clave == "recibos_pend":
        qs = ReciboTesoreria.objects.filter(firmado="")
        return f"🧾 **Recibos de Tesorería:** Hay **{qs.count()} recibo(s)** emitidos pendientes de confirmar firma PDF."

    if clave == "desembolsadas":
        qs = SolicitudCompra.objects.filter(estado="FONDOS_DESEMBOLSADOS")
        return _payload(f"💳 **Tesorería:** Hay **{qs.count()} compra(s)** actualmente con fondos desembolsados en curso.", solicitudes=_tarjetas(qs, "Compra"))

    if clave == "descargo":
        qs = SolicitudCompra.objects.filter(estado="DESCARGO_PENDIENTE_LIQUIDACION")
        return _payload(f"📑 **En descargo / liquidación:** {qs.count()} compra(s).", solicitudes=_tarjetas(qs, "Compra"))

    if clave == "monto_mes":
        tot = SolicitudCompra.objects.filter(monto_desembolsado__isnull=False, creado_en__month=ahora.month, creado_en__year=ahora.year).aggregate(t=Sum("monto_desembolsado"))["t"] or Decimal("0.00")
        real = SolicitudCompra.objects.filter(monto_real__isnull=False, creado_en__month=ahora.month, creado_en__year=ahora.year).aggregate(t=Sum("monto_real"))["t"] or Decimal("0.00")
        return f"💰 **Resumen financiero Tesorería (mes actual):**\n\n• **Total desembolsado:** {_fmt_bs(tot)}\n• **Total real rendido:** {_fmt_bs(real)}"

    if clave == "cerradas":
        qs = SolicitudCompra.objects.filter(estado="CERRADO_ARCHIVADO")
        return f"✅ **Compras cerradas y liquidadas:** {qs.count()} expediente(s)."

    return None


# =====================================================================
# 8. ENCARGADO_COMPRAS_ALMACEN
# =====================================================================
def _responder_almacen(usuario, texto_norm: str, ahora):
    reglas = [
        ("confirmar_fondos", ("confirmar fondos", "recepcion de fondos", "fondos por recibir")),
        ("gestion", ("gestion de adquisicion", "adquisicion", "en gestion", "por comprar")),
        ("ingresar", ("ingresar", "por ingresar")),
        ("despacho", ("por despachar", "pendientes de despacho", "sin despacho")),
        ("entrega", ("entrega", "listos para entrega", "entregar", "acta")),
        ("revision_mant", ("revision de almacen", "revision en almacen", "mantenimiento en almacen", "solicitudes de mantenimiento", ("mantenimiento", "almacen"), ("revision", "almacen"))),
        ("proveedores", ("proveedor", "monto real", "montos reales", "compras del mes", "ultimas compras")),
        ("observaciones", ("no verificado", "observaciones", "incidencias en entrega")),
        ("cerradas", ("cerradas", "archivadas", "historial de entregas")),
    ]
    clave = resolver_intencion_reglas(texto_norm, reglas)
    if not clave:
        return None

    if clave == "confirmar_fondos":
        qs = SolicitudCompra.objects.filter(estado="FONDOS_DESEMBOLSADOS", fondos_recibidos_en__isnull=True)
        return _payload(f"💵 **Por confirmar recepción de fondos:** {qs.count()} compra(s).", solicitudes=_tarjetas(qs, "Compra"))

    if clave == "gestion":
        qs = SolicitudCompra.objects.filter(estado="FONDOS_DESEMBOLSADOS")
        return _payload(f"🛒 **Almacén y Compras:** Hay **{qs.count()} pedido(s)** con fondos desembolsados en gestión de compra.", solicitudes=_tarjetas(qs, "Compra"))

    if clave == "ingresar":
        qs = SolicitudCompra.objects.filter(estado="COMPRA_REGISTRADA", fecha_ingreso_almacen__isnull=True)
        return _payload(f"📥 **Almacén y Compras:** Hay **{qs.count()} compra(s)** registradas pendientes de ingreso a almacén.", solicitudes=_tarjetas(qs, "Compra"))

    if clave == "despacho":
        qs = SolicitudCompra.objects.filter(estado="COMPRA_REGISTRADA", fecha_ingreso_almacen__isnull=False, fecha_despacho_almacen__isnull=True)
        return _payload(f"📤 **Pendientes de despacho:** {qs.count()} compra(s) ya ingresadas esperan salida.", solicitudes=_tarjetas(qs, "Compra"))

    if clave == "entrega":
        qs = SolicitudCompra.objects.filter(estado__in=["COMPRA_REGISTRADA", "COMPRADO_Y_ENTREGADO"])
        actas_pend = ActaEntregaAlmacen.objects.filter(firmado="").count()
        return _payload(f"📦 **Almacén y Compras:** Hay **{qs.count()} compra(s)** en etapa de entrega o firma de acta ({actas_pend} acta(s) sin PDF firmado).", solicitudes=_tarjetas(qs, "Compra"))

    if clave == "revision_mant":
        qs = RequerimientoMantenimiento.objects.filter(estado__codigo="REVISION_ALMACEN").select_related("estado")
        return _payload(f"🔧 **Revisión de stock (Mantenimiento):** {qs.count()} requerimiento(s) esperan verificación en almacén.", solicitudes=_tarjetas(qs, "Requerimiento"))

    if clave == "proveedores":
        qs = SolicitudCompra.objects.exclude(proveedor="").order_by("-fecha_compra")[:6]
        if not qs:
            return "🏷️ Todavía no hay compras con proveedor registrado."
        lineas = [f"• `{s.codigo}` — **{s.proveedor}** ({_fmt_bs(s.monto_real)})" for s in qs]
        return "🏷️ **Últimas compras por proveedor:**\n\n" + "\n".join(lineas)

    if clave == "observaciones":
        qs = SolicitudCompra.objects.filter(Q(componente_verificado=False) & ~Q(observacion_verificacion=""))
        return f"⚠️ **Compras con observación o pendiente de verificación:** {qs.count()}."

    if clave == "cerradas":
        qs = SolicitudCompra.objects.filter(estado="CERRADO_ARCHIVADO")
        return f"✅ **Entregas cerradas y archivadas:** {qs.count()} expediente(s)."

    return None


# =====================================================================
# 9 y 10. DIRECTOR / ADMIN
# =====================================================================
def _responder_director_admin(usuario, texto_norm: str, ahora, es_admin_rol: bool):
    reglas = [
        ("visto_bueno", ("visto bueno", "esperando autorizacion", "pendientes de aprobar", "por autorizar")),
        ("informes_soporte", ("informes de soporte", "soporte por recibir", "cierres utic")),
        ("informes_mant", ("informes de mantenimiento", "mantenimiento por recibir", "cierres de mantenimiento")),
        ("informes_jefatura", ("informes de jefatura", "reportes mensuales", "enviados a direccion", "informes elevados", ("informe", "elevado"), ("informe", "tecnico"))),
        ("alertas", ("alertas", "sla", "criticas")),
        ("retrabajo", ("retrabajo", "no conformidad", "reabiertos")),
        ("estancados", ("estancado", "mas antiguos", "sin movimiento")),
        ("por_areas", ("por area", "areas que mas reportan", "resumen por areas")),
        ("desglose_compras", ("etapa de compras", "desglose de compras", "compras por estado")),
        ("rechazos", ("rechazad", "motivos de rechazo")),
        ("delegaciones", ("delegaciones", "suplencias")),
        ("usuarios_seguridad", ("usuarios bloqueados", "seguridad", "bitacora", "cuentas", "biometria")),
        ("resumen", ("resumen ejecutivo", "hoy", "estado global", "activos hay", "resumen")),
    ]
    clave = resolver_intencion_reglas(texto_norm, reglas)
    if not clave:
        return None

    if clave == "visto_bueno":
        qs = SolicitudCompra.objects.filter(estado="VERIFICADO_PENDIENTE_AUTORIZACION")
        if not qs.exists():
            return "✅ **Dirección:** No tienes compras certificadas pendientes de Visto Bueno."
        lista = "\n".join(f"• `{c.codigo}`: {c.titulo} (**{_fmt_bs(c.monto_estimado)}**)" for c in qs[:6])
        return _payload(f"✍️ **Compras esperando tu Visto Bueno ({qs.count()}):**\n\n{lista}", solicitudes=_tarjetas(qs, "Compra"))

    if clave == "informes_soporte":
        qs = Ticket.objects.filter(estado__codigo="CERRADO", informe_elevado_en__isnull=False, informe_recibido_director_en__isnull=True).select_related("estado")
        return _payload(f"📑 **Informes de Soporte UTIC pendientes de recepción ({qs.count()}).**", tickets=_tarjetas(qs, "Ticket"))

    if clave == "informes_mant":
        qs = RequerimientoMantenimiento.objects.filter(estado__codigo="CONFORMIDAD_INFORMADA", informe_elevado_en__isnull=False, informe_recibido_director_en__isnull=True).select_related("estado")
        return _payload(f"📑 **Informes de Mantenimiento pendientes de recepción ({qs.count()}).**", solicitudes=_tarjetas(qs, "Requerimiento"))

    if clave == "informes_jefatura":
        qs = InformeJefatura.objects.filter(enviado_director=True).order_by("-creado_en")
        sop_pend = Ticket.objects.filter(estado__codigo="CERRADO", informe_elevado_en__isnull=False, informe_recibido_director_en__isnull=True).count()
        mnt_pend = RequerimientoMantenimiento.objects.filter(estado__codigo="CONFORMIDAD_INFORMADA", informe_elevado_en__isnull=False, informe_recibido_director_en__isnull=True).count()
        if not qs.exists() and sop_pend == 0 and mnt_pend == 0:
            return "🗂️ No hay informes de jefatura ni informes técnicos elevados pendientes en Dirección."
        lineas = [
            f"🗂️ **Informes elevados a Dirección:** {qs.count()} de Jefatura · {sop_pend} de Soporte UTIC · {mnt_pend} de Mantenimiento pendientes de recepción."
        ]
        for i in qs[:5]:
            lineas.append(f"• **{i.jefatura}**: {i.titulo} ({i.periodo or 's/p'})")
        return "\n".join(lineas)

    if clave == "alertas":
        act = Ticket.objects.exclude(estado__codigo__in=["CERRADO", "CANCELADO", "RECHAZADO", "CERRADO_SIN_COMPRA"])
        venc = act.filter(sla_fecha_limite__isnull=False, sla_fecha_limite__lt=ahora)
        crit = act.filter(prioridad__in=["CRITICA", "URGENTE", "ALTA"]).count()
        return _payload(f"🚨 **Alertas Operativas:** {venc.count()} ticket(s) con SLA vencido y {crit} ticket(s) activos de prioridad Alta/Crítica.", tickets=_tarjetas(venc, "Ticket"))

    if clave == "retrabajo":
        s_ret = Ticket.objects.filter(rework_count__gt=0).count()
        m_ret = RequerimientoMantenimiento.objects.filter(rework_count__gt=0).count()
        return f"🔁 **Incidencias con retrabajo:** {s_ret} en Soporte Técnico y {m_ret} en Mantenimiento."

    if clave == "estancados":
        hace_3d = ahora - timedelta(days=3)
        t_ant = Ticket.objects.exclude(estado__codigo__in=["CERRADO", "CERRADO_SIN_COMPRA", "RECHAZADO", "ANULADO"]).filter(actualizado_en__lt=hace_3d).order_by("actualizado_en")[:3]
        m_ant = RequerimientoMantenimiento.objects.exclude(estado__codigo__in=["FINALIZADO", "CERRADO_SIN_COMPRA", "RECHAZADO", "ANULADO"]).filter(actualizado_en__lt=hace_3d).order_by("actualizado_en")[:3]
        lineas = ["⏳ **Expedientes con más de 3 días sin actualización:**"]
        for t in t_ant:
            lineas.append(f"• Soporte `{t.codigo}` ({t.estado.nombre})")
        for m in m_ant:
            lineas.append(f"• Mantenimiento `{m.codigo}` ({m.estado.nombre})")
        if len(lineas) == 1:
            return "✅ No hay casos activos con más de 3 días sin movimiento."
        return "\n".join(lineas)

    if clave == "por_areas":
        top = Ticket.objects.values("area__nombre").annotate(n=Count("id")).order_by("-n")[:5]
        lineas = ["🏢 **Áreas con mayor volumen en Soporte:**"]
        for r in top:
            lineas.append(f"• **{r['area__nombre'] or 'Sin área'}:** {r['n']} ticket(s)")
        return "\n".join(lineas)

    if clave == "desglose_compras":
        grupos = SolicitudCompra.objects.values("estado").annotate(n=Count("id")).order_by("-n")
        lineas = ["🛒 **Desglose global de Compras por estado:**"]
        for g in grupos:
            lineas.append(f"• `{g['estado']}`: **{g['n']}**")
        return "\n".join(lineas)

    if clave == "rechazos":
        c_rec = SolicitudCompra.objects.filter(estado="RECHAZADO").count()
        m_rec = RequerimientoMantenimiento.objects.filter(estado__codigo="RECHAZADO").count()
        t_rec = Ticket.objects.filter(estado__codigo="RECHAZADO").count()
        return f"⛔ **Rechazos acumulados:** {t_rec} en Soporte, {m_rec} en Mantenimiento y {c_rec} en Compras."

    if clave == "delegaciones":
        return _resumen_delegaciones_usuario(usuario)

    if clave == "usuarios_seguridad":
        bloq = Usuario.objects.filter(locked_until__gt=ahora).count()
        act = Usuario.objects.filter(is_active=True).count()
        bio = BiometriaFacial.objects.filter(habilitado=True).count()
        seg = Bitacora.objects.filter(nivel__in=["SECURITY", "ERROR"]).count()
        return (
            "🛡️ **Control de Usuarios y Seguridad:**\n\n"
            f"• **Usuarios activos:** {act} | **Bloqueados:** {bloq}\n"
            f"• **Con biometría facial 2FA:** {bio}\n"
            f"• **Eventos SECURITY/ERROR en Bitácora:** {seg}"
        )

    # resumen ejecutivo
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


# =====================================================================
# 11. SOLICITANTE (consultas operativas propias)
# =====================================================================
def _responder_solicitante(usuario, texto_norm: str, ahora):
    reglas = [
        ("por_validar", (("esperan", "conformidad"), "pendiente de conformidad", "por validar", "por confirmar", "verificar funcionamiento")),
        ("actas_compras", ("actas por firmar", "firmar acta", "recibir compra", "entregas pendientes")),
        ("notificaciones", ("notificaciones", "sin leer", "mis avisos")),
        ("rechazados", ("rechazad", "anulad", "motivo de rechazo")),
        ("biometria_propia", ("biometria facial", "mi rostro", "tengo rostro")),
        ("resumen_mio", ("resumen de mis solicitudes", "todo lo mio", "estado de mis solicitudes", "mis pendientes")),
    ]
    clave = resolver_intencion_reglas(texto_norm, reglas)
    if not clave:
        return None

    if clave == "por_validar":
        sops = Ticket.objects.filter(solicitante=usuario, estado__codigo="PENDIENTE_CONFORMIDAD").select_related("estado", "tecnico_asignado")
        mants = RequerimientoMantenimiento.objects.filter(solicitante=usuario, estado__codigo="INFORME_REGISTRADO").select_related("estado", "auxiliar_asignado")
        tot = sops.count() + mants.count()
        if tot == 0:
            return "✅ No tienes solicitudes esperando tu conformidad en este momento."
        lineas = [f"📝 **Pendientes de tu conformidad ({tot}):**"]
        for t in sops[:5]:
            lineas.append(f"• Soporte `{t.codigo}`: {t.titulo}")
        for m in mants[:5]:
            lineas.append(f"• Mantenimiento `{m.codigo}`: {m.titulo}")
        return _payload("\n".join(lineas), tickets=_tarjetas(sops, "Ticket"), solicitudes=_tarjetas(mants, "Requerimiento"))

    if clave == "actas_compras":
        qs = SolicitudCompra.objects.filter(solicitante=usuario, estado__in=["COMPRADO_Y_ENTREGADO", "DESCARGO_PENDIENTE_LIQUIDACION"])
        if not qs.exists():
            return "✅ No tienes actas o recepciones de compra pendientes de firma."
        return _payload(f"✍️ **Compras esperando tu firma o recepción ({qs.count()}):**\n\n" + "\n".join(f"• `{c.codigo}`: {c.titulo} (`{c.estado}`)" for c in qs[:5]), solicitudes=_tarjetas(qs, "Compra"))

    if clave == "notificaciones":
        qs = NotificacionSoporte.objects.filter(destinatario=usuario, leida=False).order_by("-creada_en")
        if not qs.exists():
            return "🔔 No tienes notificaciones sin leer en Soporte."
        return f"🔔 **Tienes {qs.count()} notificación(es) sin leer:**\n\n" + "\n".join(f"• **{n.titulo}**: {n.mensaje[:90]}" for n in qs[:5])

    if clave == "rechazados":
        t_rec = Ticket.objects.filter(solicitante=usuario, estado__codigo="RECHAZADO").count()
        m_rec = RequerimientoMantenimiento.objects.filter(solicitante=usuario, estado__codigo="RECHAZADO")
        c_rec = SolicitudCompra.objects.filter(solicitante=usuario, estado="RECHAZADO")
        tot = t_rec + m_rec.count() + c_rec.count()
        if tot == 0:
            return "✅ No tienes solicitudes rechazadas."
        lineas = [f"⛔ **Solicitudes rechazadas ({tot}):** {t_rec} de Soporte, {m_rec.count()} de Mantenimiento, {c_rec.count()} de Compras."]
        for m in m_rec[:3]:
            if m.motivo_rechazo:
                lineas.append(f"• `{m.codigo}`: {m.motivo_rechazo}")
        for c in c_rec[:3]:
            if c.motivo_rechazo:
                lineas.append(f"• `{c.codigo}`: {c.motivo_rechazo}")
        return "\n".join(lineas)

    if clave == "biometria_propia":
        return _estado_biometria_usuario(usuario)

    if clave == "resumen_mio":
        t_act = Ticket.objects.filter(solicitante=usuario).exclude(estado__codigo__in=["CERRADO", "CERRADO_SIN_COMPRA", "RECHAZADO", "ANULADO"]).count()
        m_act = RequerimientoMantenimiento.objects.filter(solicitante=usuario).exclude(estado__codigo__in=["FINALIZADO", "CERRADO_SIN_COMPRA", "RECHAZADO", "ANULADO"]).count()
        c_act = SolicitudCompra.objects.filter(solicitante=usuario).exclude(estado__in=["CERRADO_ARCHIVADO", "RECHAZADO", "ANULADO"]).count()
        val = Ticket.objects.filter(solicitante=usuario, estado__codigo="PENDIENTE_CONFORMIDAD").count() + RequerimientoMantenimiento.objects.filter(solicitante=usuario, estado__codigo="INFORME_REGISTRADO").count()
        return (
            "📊 **Resumen de tus solicitudes en SIA:**\n\n"
            f"• **Soporte activos:** {t_act}\n"
            f"• **Mantenimiento activos:** {m_act}\n"
            f"• **Compras activas:** {c_act}\n"
            f"• **Esperando tu conformidad:** {val}"
        )

    return None


def despachar_consulta_por_rol(usuario, roles: list[str], roles_set: set[str], texto_norm: str):
    """Despacha la consulta al handler del rol activo o transversal correspondiente."""
    ahora = timezone.now()

    if "biometria" in texto_norm and not es_solo_superuser_tecnico(roles) and "usuarios con biometria" not in texto_norm:
        if any(k in texto_norm for k in ("mi biometria", "mi rostro", "tengo rostro", "biometria facial")):
            return _estado_biometria_usuario(usuario)

    if es_solo_superuser_tecnico(roles):
        return _responder_superuser(usuario, texto_norm, ahora)

    if "ADMIN" in roles_set or "DIRECTOR" in roles_set:
        res = _responder_director_admin(usuario, texto_norm, ahora, es_admin_rol="ADMIN" in roles_set)
        if res:
            return res

    if "JEFE_UTIC" in roles_set:
        res = _responder_jefe_utic(usuario, texto_norm, ahora)
        if res:
            return res

    if "ESPECIALISTA" in roles_set:
        res = _responder_especialista(usuario, texto_norm, ahora)
        if res:
            return res

    if "SERVICIOS_GENERALES" in roles_set:
        res = _responder_servicios_generales(usuario, texto_norm, ahora)
        if res:
            return res

    if "AUXILIAR_SERVICIOS_GENERALES" in roles_set:
        res = _responder_auxiliar(usuario, texto_norm, ahora)
        if res:
            return res

    if roles_set & {"DAF", "JEFE_DAF"}:
        res = _responder_daf(usuario, texto_norm, ahora)
        if res:
            return res

    if "TESORERIA" in roles_set:
        res = _responder_tesoreria(usuario, texto_norm, ahora)
        if res:
            return res

    if "ENCARGADO_COMPRAS_ALMACEN" in roles_set:
        res = _responder_almacen(usuario, texto_norm, ahora)
        if res:
            return res

    return _responder_solicitante(usuario, texto_norm, ahora)


# =====================================================================
# CATÁLOGO OFICIAL DE CONSULTAS VERIFICADAS POR ROL (UI + API + TESTS)
# =====================================================================
CATALOGO_SUGERENCIAS_POR_ROL = {
    "SOLICITANTE": [
        {"categoria": "Mi rol y ayuda", "preguntas": [
            "¿Qué puedo hacer con mi rol en SIA?",
            "Y qué puede hacer un jefe de mantenimiento?",
            "¿Cómo está mi reconocimiento facial 2FA?",
        ]},
        {"categoria": "Mis solicitudes y conformidad", "preguntas": [
            "Dame un resumen de mis solicitudes",
            "¿Qué solicitudes esperan mi conformidad?",
            "¿Tengo actas por firmar o entregas pendientes?",
            "¿Cuántos tickets de soporte tengo activos?",
            "¿Cuántos requerimientos de mantenimiento tengo activos?",
            "¿Cuántas compras activas tengo?",
            "¿Cuál es mi solicitud más reciente?",
            "¿Cuál es mi solicitud más urgente?",
            "¿Cuántos tickets finalizados tengo?",
            "¿Tengo notificaciones sin leer?",
            "¿Tengo solicitudes rechazadas?",
        ]},
        {"categoria": "Acciones y navegación", "preguntas": [
            "Quiero crear una solicitud",
            "Llévame a mis solicitudes",
            "Llévame a soporte",
            "Llévame a mantenimiento",
            "Llévame a compras",
            "Llévame a mi perfil",
        ]},
    ],
    "JEFE_UTIC": [
        {"categoria": "Bandeja y asignación", "preguntas": [
            "¿Qué puedo hacer con mi rol en SIA?",
            "¿Qué tickets nuevos hay sin asignar?",
            "¿Qué tickets faltan por clasificar prioridad?",
            "¿Cuál es la carga actual de los especialistas?",
            "Muéstrame qué tickets tiene cada especialista",
            "¿Hay incidentes de Red o Servidores?",
        ]},
        {"categoria": "SLA, compras y cierres", "preguntas": [
            "Muéstrame las alertas SLA",
            "¿Qué requerimientos de componentes esperan viabilidad?",
            "¿Qué tickets están en espera de compra?",
            "¿Qué tickets tienen retrabajo o no conformidad?",
            "¿Qué tickets esperan conformidad del usuario?",
            "¿Qué tickets están pendientes de informe o cierre?",
            "¿Cuántos informes faltan por recepción de Dirección?",
            "Dame estadísticas y cumplimiento SLA de soporte",
            "Muéstrame los informes de jefatura UTIC",
        ]},
        {"categoria": "Navegación", "preguntas": [
            "Llévame a soporte",
            "Llévame a mi perfil",
        ]},
    ],
    "ESPECIALISTA": [
        {"categoria": "Mi bandeja técnica", "preguntas": [
            "¿Cuáles son mis funciones?",
            "Tickets asignados por recibir",
            "Tickets en diagnóstico",
            "Tickets en ejecución",
            "Tickets pendientes de pruebas o informe",
            "¿Tengo tickets con retrabajo o no conformidad?",
            "¿Cuál es mi ticket más urgente?",
        ]},
        {"categoria": "SLA, repuestos e historial", "preguntas": [
            "¿Cuáles son los SLAs asignados a mis tickets?",
            "¿Tengo tickets con SLA vencido o por vencer?",
            "¿Qué componentes ya llegaron a Almacén?",
            "Estado de mis requerimientos de compra",
            "Tickets donde soy especialista de apoyo",
            "¿Cuántos tickets cerrados tengo en mi historial?",
        ]},
        {"categoria": "Navegación", "preguntas": [
            "Llévame a soporte",
            "Llévame a mi perfil",
        ]},
    ],
    "SERVICIOS_GENERALES": [
        {"categoria": "Gestión y derivación", "preguntas": [
            "¿Cuáles son mis funciones?",
            "Requerimientos pendientes de clasificar o derivar",
            "¿Cuál es la carga actual de los auxiliares?",
            "Órdenes derivadas sin iniciar",
            "Órdenes de mantenimiento en curso",
        ]},
        {"categoria": "Compras, conformidad e informes", "preguntas": [
            "Requerimientos esperando validación de viabilidad",
            "Requerimientos en espera de compra o caja chica",
            "Órdenes esperando conformidad del solicitante",
            "Órdenes listas para elaborar informe final",
            "Órdenes con informe técnico para revisión",
            "Órdenes con retrabajo por no conformidad",
            "Informes pendientes de recepción de Dirección",
            "Dame el resumen y estadísticas de mantenimiento",
            "Muéstrame los informes de jefatura de mantenimiento",
        ]},
        {"categoria": "Navegación", "preguntas": [
            "Llévame a mantenimiento",
            "Llévame a mi perfil",
        ]},
    ],
    "AUXILIAR_SERVICIOS_GENERALES": [
        {"categoria": "Mis órdenes de trabajo", "preguntas": [
            "¿Cuáles son mis funciones?",
            "Órdenes pendientes por recibir",
            "Órdenes en reparación",
            "Órdenes listas para probar o informe",
            "Órdenes con retrabajo o no conformidad",
            "¿Cuál es mi orden más urgente?",
        ]},
        {"categoria": "Almacén y seguimiento", "preguntas": [
            "Componentes listos en almacén para recepción",
            "Órdenes en espera de compra o almacén",
            "Órdenes esperando conformidad del solicitante",
            "¿Cuántas órdenes finalizadas tengo en mi historial?",
        ]},
        {"categoria": "Navegación", "preguntas": [
            "Llévame a mantenimiento",
            "Llévame a mi perfil",
        ]},
    ],
    "DAF": [
        {"categoria": "Evaluación y certificación", "preguntas": [
            "¿Cuáles son mis funciones?",
            "Solicitudes pendientes de evaluación o certificación",
            "Compras esperando autorización preventiva",
            "¿Qué expedientes tienen documentación faltante?",
            "¿Cómo van las cotizaciones registradas?",
            "Desglose de compras por vía y origen",
            "Solicitudes que superan el límite de caja chica",
        ]},
        {"categoria": "Finanzas y control", "preguntas": [
            "¿Cuál es el saldo de caja chica?",
            "¿Cuál es el monto comprometido y ejecutado este mes?",
            "Muéstrame los expedientes rechazados",
            "¿Tengo delegaciones vigentes?",
        ]},
        {"categoria": "Navegación", "preguntas": [
            "Llévame a compras",
            "Llévame a emitir certificación",
            "Llévame a mi perfil",
        ]},
    ],
    "TESORERIA": [
        {"categoria": "Desembolsos y recibos", "preguntas": [
            "¿Cuáles son mis funciones?",
            "Solicitudes pendientes de pago o por desembolsar",
            "¿Hay recibos pendientes de firma?",
            "Compras desembolsadas recientemente",
            "Compras en etapa de descargo o liquidación",
            "¿Cuántas compras cerradas y liquidadas hay?",
        ]},
        {"categoria": "Control financiero", "preguntas": [
            "¿Cuál es el saldo restante de caja chica?",
            "¿Cuál es el monto total desembolsado este mes?",
        ]},
        {"categoria": "Navegación", "preguntas": [
            "Llévame a compras",
            "Llévame a mi perfil",
        ]},
    ],
    "ENCARGADO_COMPRAS_ALMACEN": [
        {"categoria": "Gestión de adquisiciones y stock", "preguntas": [
            "¿Cuáles son mis funciones?",
            "Compras por confirmar recepción de fondos",
            "Pedidos en gestión de adquisición",
            "Compras registradas por ingresar a almacén",
            "Compras ingresadas pendientes de despacho",
            "Compras listas para entrega o acta",
            "Requerimientos de mantenimiento en revisión de almacén",
        ]},
        {"categoria": "Proveedores y saldos", "preguntas": [
            "Últimas compras por proveedor y monto real",
            "Compras con observaciones o no verificadas",
            "¿Cuál es el saldo de caja chica?",
            "¿Cuántas entregas cerradas hay?",
        ]},
        {"categoria": "Navegación", "preguntas": [
            "Llévame a compras",
            "Llévame a requerimientos de almacén",
            "Llévame a mi perfil",
        ]},
    ],
    "DIRECTOR": [
        {"categoria": "Aprobaciones e informes", "preguntas": [
            "¿Cuáles son mis funciones?",
            "¿Qué compras esperan mi visto bueno?",
            "Informes de soporte pendientes de recepción",
            "Informes de mantenimiento pendientes de recepción",
            "Informes de jefatura enviados a Dirección",
        ]},
        {"categoria": "Visión ejecutiva", "preguntas": [
            "Dame el resumen ejecutivo global de hoy",
            "Muéstrame las alertas críticas y SLA",
            "¿Cuántos casos tienen retrabajo?",
            "¿Hay expedientes estancados sin movimiento?",
            "Resumen de soporte por áreas",
            "Desglose de compras por estado",
            "Resumen de rechazos acumulados",
            "¿Cuál es el saldo de caja chica?",
            "¿Tengo delegaciones vigentes?",
        ]},
        {"categoria": "Navegación", "preguntas": [
            "Llévame a mi panel principal",
            "Llévame a compras",
            "Llévame a soporte",
            "Llévame a mantenimiento",
        ]},
    ],
    "ADMIN": [
        {"categoria": "Gestión ejecutiva y aprobaciones", "preguntas": [
            "¿Cuáles son mis funciones?",
            "Dame el resumen ejecutivo de hoy",
            "¿Qué compras esperan visto bueno?",
            "Informes de soporte pendientes de recepción",
            "Informes de mantenimiento pendientes de recepción",
            "Informes de jefatura enviados a Dirección",
            "Muéstrame las alertas críticas y SLA",
            "¿Hay expedientes estancados sin movimiento?",
        ]},
        {"categoria": "Control financiero y seguridad", "preguntas": [
            "¿Cuál es el saldo de caja chica?",
            "Desglose de compras por estado",
            "Resumen de soporte por áreas",
            "¿Cuántos usuarios bloqueados o con biometría hay?",
            "¿Cuántos casos tienen retrabajo?",
            "Resumen de rechazos acumulados",
        ]},
        {"categoria": "Navegación", "preguntas": [
            "Llévame a mi panel principal",
            "Llévame a compras",
            "Llévame a soporte",
            "Llévame a mantenimiento",
            "Llévame a actividades",
        ]},
    ],
    "SUPERUSER": [
        {"categoria": "Seguridad y usuarios", "preguntas": [
            "¿Cuáles son mis funciones?",
            "¿Cuál es el resumen técnico y de seguridad hoy?",
            "¿Qué usuarios están bloqueados actualmente?",
            "¿Qué usuarios tienen cambio obligatorio de contraseña?",
            "¿Hay cuentas inactivas?",
            "¿Cuál es la cobertura de biometría facial?",
            "¿Cuál es la distribución de usuarios por rol y área?",
        ]},
        {"categoria": "Auditoría y configuración", "preguntas": [
            "Muéstrame los últimos eventos de seguridad o error en bitácora",
            "Estadística de actividad por módulo en bitácora",
            "¿Cómo está configurado el servidor SMTP?",
            "Muéstrame las preferencias globales del sistema",
            "¿Qué delegaciones de aprobación están vigentes?",
        ]},
        {"categoria": "Navegación", "preguntas": [
            "Llévame a mi panel principal",
            "Llévame a usuarios",
            "Llévame a auditoría",
            "Llévame a roles y permisos",
            "Llévame a configuración SMTP",
            "Llévame a preferencias",
        ]},
    ],
}
