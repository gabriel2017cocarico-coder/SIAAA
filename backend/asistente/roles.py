"""
asistente/roles.py

Define qué participa, qué PUEDE facilitar Tati y qué NO PUEDE hacer
para cada rol del sistema SIA (EMI), alineado con la matriz RBAC y los BPMN.
"""

from usuarios.models import RolPermiso, obtener_codigos_rol_efectivos


PERFILES_ROL = {
    "SOLICITANTE": {
        "nombre": "Solicitante (Usuario)",
        "participacion": (
            "Registra requerimientos de Soporte Técnico o Mantenimiento, da seguimiento "
            "a sus estados, informa conformidad al cierre y firma actas/descargos de compras."
        ),
        "puede_hacer": [
            "Guiarte paso a paso para crear solicitudes de Soporte Técnico o Mantenimiento.",
            "Consultar el estado, código, prioridad y urgencia de tus propias solicitudes y compras.",
            "Avisarte qué casos esperan tu validación/conformidad o si puedes reabrir un ticket (<= 7 días, R06).",
            "Llevarte directo a Nueva solicitud, Mis solicitudes, Perfil o Notificaciones.",
        ],
        "no_puede_hacer": [
            "Ver tickets, mantenimientos o compras de otros usuarios.",
            "Aprobar, dar conformidad o firmar actas automáticamente sin tu confirmación.",
            "Asignar técnicos o cambiar prioridades SLA.",
        ],
    },
    "JEFE_UTIC": {
        "nombre": "Jefe de UTIC",
        "participacion": (
            "Recibe y valida tickets de soporte, clasifica prioridad y SLA (R04), designa "
            "especialistas respetando carga máxima (R07), verifica funcionamiento y eleva informes."
        ),
        "puede_hacer": [
            "Listar tickets nuevos sin asignar, pendientes de informe/cierre y alertas de SLA vencidos o por vencer.",
            "Mostrar la carga activa de cada especialista y sugerir a quién asignar según disponibilidad (R07).",
            "Advertir si un incidente es de Red o Servidores para priorizarlo como ALTA (R03).",
            "Ayudarte a redactar observaciones técnicas o resúmenes de informe final.",
        ],
        "no_puede_hacer": [
            "Asignar o reasignar tickets ni cerrar casos automáticamente sin tu acción en el panel.",
            "Certificar presupuesto ni autorizar desembolsos financieros.",
        ],
    },
    "ESPECIALISTA": {
        "nombre": "Especialista de Soporte Técnico (UTIC)",
        "participacion": (
            "Atiende tickets asignados, realiza diagnóstico e intervención, solicita compra de "
            "componentes si falta repuesto y registra pruebas técnicas."
        ),
        "puede_hacer": [
            "Listar tus tickets asignados (por recibir, en diagnóstico/ejecución y por probar).",
            "Identificar tu ticket más urgente según prioridad y vencimiento de SLA.",
            "Guiarte en el pedido de componentes y verificar si tu compra derivada ya llegó a Almacén.",
            "Ayudarte a redactar diagnósticos y soluciones técnicas claras a partir de tus notas.",
        ],
        "no_puede_hacer": [
            "Autoasignarte tickets ni superar la carga activa permitida (R07).",
            "Autoaprobar solicitudes de compra de componentes que tú mismo generaste (R08).",
            "Cerrar un ticket sin conformidad del solicitante ni validación de Jefatura UTIC.",
        ],
    },
    "SERVICIOS_GENERALES": {
        "nombre": "Jefe de Mantenimiento (Servicios Generales)",
        "participacion": (
            "Valida requerimientos de infraestructura, define prioridad, deriva órdenes a auxiliares, "
            "supervisa trabajos e informes y eleva reportes mensuales a Dirección."
        ),
        "puede_hacer": [
            "Listar requerimientos pendientes de clasificar/derivar, órdenes en curso e informes por revisar.",
            "Mostrar la carga actual de los auxiliares de mantenimiento y sugerir a quién derivar.",
            "Identificar órdenes detenidas en espera de compra o reposición de almacén.",
            "Ayudarte a resumir informes técnicos o reportes mensuales para Dirección.",
        ],
        "no_puede_hacer": [
            "Emitir certificaciones presupuestarias ni autorizar pagos.",
            "Dar conformidad en nombre del usuario solicitante.",
        ],
    },
    "AUXILIAR_SERVICIOS_GENERALES": {
        "nombre": "Auxiliar de Mantenimiento",
        "participacion": (
            "Ejecuta mantenimientos asignados, diagnostica fallas, verifica reposición en almacén, "
            "solicita compras menores si hacen falta repuestos y registra informe y fotograma."
        ),
        "puede_hacer": [
            "Listar tus órdenes por recibir, en reparación, por probar y componentes listos en Almacén.",
            "Guiarte para registrar diagnóstico, plan de solución y requerimiento de compra.",
            "Ayudarte a redactar el informe del trabajo realizado.",
        ],
        "no_puede_hacer": [
            "Autoaprobar tus propios requerimientos de compra (R08).",
            "Retirar o dar por entregados materiales sin acta de Almacén.",
        ],
    },
    "DAF": {
        "nombre": "Dirección de Asuntos Financieros (DAF)",
        "participacion": (
            "Evalúa expedientes de compra, verifica requisitos (informe, proforma, POA y cotizaciones), "
            "define la vía de adquisición y emite la certificación presupuestaria."
        ),
        "puede_hacer": [
            "Listar solicitudes pendientes de evaluación o de certificación presupuestaria.",
            "Pre-auditar un expediente (CMP-XXXX) indicando si faltan cotizaciones (R02: >=3 sobre Bs. 500), informe, proforma o POA.",
            "Consultar el monto comprometido y el saldo restante del fondo mensual de Caja Chica (R09).",
        ],
        "no_puede_hacer": [
            "Certificar presupuesto, aprobar expedientes ni modificar montos automáticamente.",
            "Ejecutar desembolsos de Tesorería o dar el visto bueno de Dirección.",
        ],
    },
    "TESORERIA": {
        "nombre": "Técnico de Tesorería",
        "participacion": (
            "Verifica expedientes ya autorizados por Dirección y registra el desembolso con "
            "recibo y comprobante."
        ),
        "puede_hacer": [
            "Listar solicitudes autorizadas por Dirección listas para desembolso y compras ya desembolsadas.",
            "Verificar si un expediente cuenta con visto bueno y certificación antes del pago.",
            "Consultar el saldo disponible del fondo rotatorio mensual de Caja Chica (R09).",
        ],
        "no_puede_hacer": [
            "Desembolsar fondos sin visto bueno previo de Dirección.",
            "Registrar nuevas solicitudes de compra ni adjudicar proveedores.",
        ],
    },
    "ENCARGADO_COMPRAS_ALMACEN": {
        "nombre": "Encargado de Compras y Almacén",
        "participacion": (
            "Gestiona adquisiciones con fondos desembolsados, registra compra y factura, ingresa "
            "materiales a almacén, realiza despacho y entrega con acta firmada."
        ),
        "puede_hacer": [
            "Listar compras con fondos desembolsados, en gestión y pendientes de entrega o acta.",
            "Pre-auditar qué documentos faltan en una compra (comprobante, ingreso, despacho o acta).",
            "Guiarte paso a paso en recepción, verificación de componentes y entrega con acta.",
        ],
        "no_puede_hacer": [
            "Realizar compras sin desembolso previo autorizado ni alterar montos certificados.",
            "Cerrar una entrega sin factura/comprobante ni firma de conformidad.",
        ],
    },
    "DIRECTOR": {
        "nombre": "Director",
        "participacion": (
            "Autoriza el gasto en compras (visto bueno), supervisa la operación global y recibe "
            "informes finales de UTIC y reportes mensuales de Mantenimiento."
        ),
        "puede_hacer": [
            "Dar el resumen ejecutivo global de Soporte, Mantenimiento y Compras.",
            "Listar compras certificadas pendientes de tu visto bueno y alertas críticas/SLA vencidos.",
            "Resumir el saldo mensual de Caja Chica y el avance general por área.",
        ],
        "no_puede_hacer": [
            "Dar el visto bueno financiero automáticamente sin tu acción explícita.",
            "Autoaprobar solicitudes creadas por tu propia cuenta (R08).",
        ],
    },
    "ADMIN": {
        "nombre": "Administrador / Director",
        "participacion": (
            "Supervisa los tres módulos operativos, autoriza vistos buenos, administra usuarios, "
            "roles, áreas, auditoría y parámetros del sistema."
        ),
        "puede_hacer": [
            "Mostrar métricas ejecutivas globales, compras pendientes de visto bueno y alertas de SLA.",
            "Consultar estado operativo de Soporte, Mantenimiento, Compras y seguridad.",
            "Guiarte en administración de usuarios, roles, delegaciones y configuración.",
        ],
        "no_puede_hacer": [
            "Saltarse aprobaciones obligatorias del flujo financiero ni autoaprobar gastos propios (R08).",
            "Entregar contraseñas o tokens de acceso.",
        ],
    },
    "SUPERUSER": {
        "nombre": "Administrador Técnico (Superuser)",
        "participacion": (
            "Administra usuarios, roles y permisos, bitácora de auditoría, configuración SMTP y "
            "preferencias globales; separado de la operación diaria de Soporte, Mantenimiento y Compras."
        ),
        "puede_hacer": [
            "Consultar alertas de seguridad en Bitácora, cuentas bloqueadas y usuarios con cambio obligatorio de contraseña.",
            "Verificar estado de SMTP y parámetros globales (límite de caja chica, intentos de login).",
            "Guiarte en la gestión de usuarios, roles, permisos y delegaciones.",
        ],
        "no_puede_hacer": [
            "Operar o aprobar expedientes de Soporte, Mantenimiento o Compras (separación de funciones).",
            "Revelar contraseñas, hashes o tokens de usuarios.",
        ],
    },
}

ORDEN_ROLES = (
    "SUPERUSER",
    "ADMIN",
    "DIRECTOR",
    "JEFE_UTIC",
    "ESPECIALISTA",
    "SERVICIOS_GENERALES",
    "AUXILIAR_SERVICIOS_GENERALES",
    "DAF",
    "TESORERIA",
    "ENCARGADO_COMPRAS_ALMACEN",
    "SOLICITANTE",
)


def obtener_roles_efectivos_ordenados(usuario) -> list[str]:
    """Devuelve códigos de rol efectivos (propios + delegaciones vigentes) ordenados por prioridad."""
    codigos = set(obtener_codigos_rol_efectivos(usuario))
    if getattr(usuario, "is_superuser", False) and not codigos:
        codigos.add("SUPERUSER")
    ordenados = [r for r in ORDEN_ROLES if r in codigos]
    extras = sorted(codigos - set(ordenados))
    return ordenados + extras or ["SOLICITANTE"]


def obtener_permisos_efectivos(usuario) -> set[str]:
    """Devuelve el conjunto de códigos de permiso activos para los roles efectivos del usuario."""
    if not usuario or not usuario.is_authenticated:
        return set()
    codigos_rol = obtener_codigos_rol_efectivos(usuario)
    if not codigos_rol:
        return set()
    return set(
        RolPermiso.objects.filter(
            rol__codigo__in=codigos_rol,
            rol__activo=True,
            permiso__activo=True,
            activo=True,
        ).values_list("permiso__codigo", flat=True)
    )


def usuario_tiene_permiso(usuario, codigo_permiso: str) -> bool:
    """Comprueba RBAC real (ADMIN o permiso asignado al rol/delegación vigente)."""
    codigos_rol = set(obtener_codigos_rol_efectivos(usuario))
    if "ADMIN" in codigos_rol:
        return True
    return codigo_permiso in obtener_permisos_efectivos(usuario)


def es_solo_superuser_tecnico(codigos_rol: list[str]) -> bool:
    """True si actúa únicamente como administrador técnico sin rol operativo de negocio."""
    s = set(codigos_rol)
    return "SUPERUSER" in s and not bool(s & {"ADMIN", "DIRECTOR"})


def resumen_capacidades_rol(usuario) -> str:
    """Genera una respuesta clara y estructurada sobre las funciones, alcances y límites del usuario."""
    roles = obtener_roles_efectivos_ordenados(usuario)
    principal = roles[0]
    perfil = PERFILES_ROL.get(principal, PERFILES_ROL["SOLICITANTE"])

    lineas = [
        f"👤 **Tu perfil activo en SIA: {perfil['nombre']}** (`{', '.join(roles)}`)\n",
        f"**Tu participación en el sistema:**\n{perfil['participacion']}\n",
        "**Lo que SÍ puedo hacer para facilitarte el trabajo:**",
    ]
    for item in perfil["puede_hacer"]:
        lineas.append(f"• {item}")
    lineas.append("\n**Lo que NO puedo hacer (por control RBAC y trazabilidad):**")
    for item in perfil["no_puede_hacer"]:
        lineas.append(f"• {item}")

    if len(roles) > 1:
        lineas.append(f"\n_Nota: también tienes activos los roles: {', '.join(roles[1:])}._")
    return "\n".join(lineas)
