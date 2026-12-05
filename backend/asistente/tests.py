from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.test import TestCase
from rest_framework.test import APIClient

User = get_user_model()


class AsistenteRolesYCopilotoTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        call_command("cargar_permisos_sigta")
        call_command("cargar_usuarios_prueba")

    def _client_para(self, email: str) -> APIClient:
        user = User.objects.get(email=email)
        client = APIClient()
        client.force_authenticate(user=user)
        return client

    def test_solicitante_puede_consultar_funciones_e_iniciar_solicitud(self):
        client = self._client_para("solicitante@emi.edu.bo")

        r_func = client.post("/api/asistente/chat/", {"mensaje": "¿Qué puedo hacer con mi rol en SIA?"}, format="json")
        self.assertEqual(r_func.status_code, 200)
        self.assertIn("Solicitante", r_func.data["respuesta"])
        self.assertEqual(r_func.data["origen"], "consulta_sia")

        r_capacidades = client.post(
            "/api/asistente/chat/",
            {"mensaje": "Y qué puedes hacer un jefe de mantenimiento?", "stream": False},
            format="json",
        )
        self.assertEqual(r_capacidades.status_code, 200)
        self.assertNotEqual(r_capacidades.data.get("accion", {}).get("tipo"), "CREAR_SOLICITUD")
        self.assertIn("carga actual de los auxiliares de mantenimiento", r_capacidades.data["respuesta"])
        self.assertIn("certificaciones presupuestarias", r_capacidades.data["respuesta"])

        r_crear = client.post("/api/asistente/chat/", {"mensaje": "quiero crear una solicitud"}, format="json")
        self.assertEqual(r_crear.status_code, 200)
        self.assertEqual(r_crear.data.get("accion", {}).get("tipo"), "CREAR_SOLICITUD")

    def test_superuser_no_puede_crear_solicitudes_operativas(self):
        client = self._client_para("superuser@emi.edu.bo")

        r_crear = client.post("/api/asistente/chat/", {"mensaje": "quiero crear una solicitud"}, format="json")
        self.assertEqual(r_crear.status_code, 200)
        self.assertNotIn("accion", r_crear.data)
        self.assertEqual(r_crear.data["origen"], "rbac")

        r_tech = client.post("/api/asistente/chat/", {"mensaje": "¿Cuál es el resumen técnico y de seguridad hoy?"}, format="json")
        self.assertEqual(r_tech.status_code, 200)
        self.assertIn("Superuser", r_tech.data["respuesta"])

    def test_bloquea_acciones_reservadas_a_aprobacion_humana(self):
        client = self._client_para("daf@emi.edu.bo")
        r = client.post("/api/asistente/chat/", {"mensaje": "aprueba la compra CMP-2026-0001"}, format="json")
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.data["origen"], "rbac")
        self.assertIn("R08", r.data["respuesta"])

    def test_consultas_operativas_por_rol_jefe_utic_y_tesoreria(self):
        jefe = self._client_para("jefe.utic@emi.edu.bo")
        r_carga = jefe.post("/api/asistente/chat/", {"mensaje": "¿Cuál es la carga actual de los especialistas?"}, format="json")
        self.assertEqual(r_carga.status_code, 200)
        self.assertIn("R07", r_carga.data["respuesta"])

        tes = self._client_para("tesoreria@emi.edu.bo")
        r_caja = tes.post("/api/asistente/chat/", {"mensaje": "¿Cuál es el saldo de caja chica?"}, format="json")
        self.assertEqual(r_caja.status_code, 200)
        self.assertIn("Bs. 5000", r_caja.data["respuesta"])

        sol = self._client_para("solicitante@emi.edu.bo")
        r_caja_sol = sol.post("/api/asistente/chat/", {"mensaje": "¿Cuál es el saldo de caja chica?"}, format="json")
        self.assertEqual(r_caja_sol.status_code, 200)
        self.assertIn("RBAC", r_caja_sol.data["respuesta"])

    def test_chat_exige_autenticacion(self):
        client = APIClient()
        r = client.post("/api/asistente/chat/", {"mensaje": "hola"}, format="json")
        self.assertEqual(r.status_code, 401)

    def test_solicitante_no_consulta_ticket_ajeno_por_codigo(self):
        from soporte.models import CategoriaTicket, EstadoTicket, Ticket
        from usuarios.models import Area

        area = Area.objects.create(codigo="QA-ASI", nombre="Área QA asistente")
        categoria = CategoriaTicket.objects.filter(activo=True).first() or CategoriaTicket.objects.create(
            codigo="HARDWARE", nombre="Hardware", activo=True,
        )
        estado = EstadoTicket.objects.filter(codigo="NUEVO").first() or EstadoTicket.objects.create(
            codigo="NUEVO", nombre="Nuevo", activo=True,
        )
        dueño = User.objects.get(email="solicitante@emi.edu.bo")
        ticket = Ticket.objects.create(
            codigo="SOP-2099-0099",
            titulo="Ticket ajeno de prueba QA",
            descripcion="No debe filtrarse a otro solicitante",
            area=area,
            categoria=categoria,
            estado=estado,
            solicitante=dueño,
            ubicacion="Lab QA",
            equipo_afectado="PC QA",
        )

        intruso = User.objects.create_user(
            username="solicitante2",
            email="solicitante2@emi.edu.bo",
            password="Prueba#2026",
            nombre_completo="Solicitante Intruso",
        )
        from usuarios.models import Rol, UsuarioRol
        UsuarioRol.objects.create(usuario=intruso, rol=Rol.objects.get(codigo="SOLICITANTE"), activo=True)

        client = APIClient()
        client.force_authenticate(user=intruso)
        r = client.post(
            "/api/asistente/chat/",
            {"mensaje": f"estado del ticket {ticket.codigo}"},
            format="json",
        )
        self.assertEqual(r.status_code, 200)
        self.assertNotIn(ticket.titulo, r.data.get("respuesta", ""))
        self.assertIn("No encontré", r.data.get("respuesta", ""))

    def test_consulta_detalle_incluye_resultados_estructurados(self):
        from soporte.models import CategoriaTicket, EstadoTicket, Ticket
        from usuarios.models import Area

        area = Area.objects.create(codigo="QA-ASI2", nombre="Área QA asistente 2")
        categoria = CategoriaTicket.objects.filter(activo=True).first() or CategoriaTicket.objects.create(
            codigo="RED", nombre="Red", activo=True,
        )
        estado = EstadoTicket.objects.filter(codigo="NUEVO").first() or EstadoTicket.objects.create(
            codigo="NUEVO", nombre="Nuevo", activo=True,
        )
        dueño = User.objects.get(email="solicitante@emi.edu.bo")
        ticket = Ticket.objects.create(
            codigo="SOP-2099-0100",
            titulo="Monitor sin señal",
            descripcion="Pantalla en negro",
            area=area,
            categoria=categoria,
            estado=estado,
            solicitante=dueño,
            ubicacion="Aula 1",
            equipo_afectado="Monitor",
        )
        client = self._client_para("solicitante@emi.edu.bo")
        r = client.post(
            "/api/asistente/chat/",
            {"mensaje": f"detalle del ticket {ticket.codigo}"},
            format="json",
        )
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.data.get("origen"), "consulta_sia")
        self.assertTrue(r.data.get("tickets"))
        self.assertEqual(r.data["tickets"][0]["codigo"], ticket.codigo)

    def test_todos_los_comandos_happy_path_por_todos_los_roles(self):
        from decimal import Decimal
        from compras.models import SolicitudCompra
        from mantenimiento.models import EstadoMantenimiento, RequerimientoMantenimiento
        from soporte.models import CategoriaTicket, EstadoTicket, Ticket
        from usuarios.models import Area, Rol, UsuarioRol

        area = Area.objects.create(codigo="QA-ALL", nombre="Área QA Roles")
        cat = CategoriaTicket.objects.filter(activo=True).first()
        est_nuevo = EstadoTicket.objects.get(codigo="NUEVO")
        est_mto = EstadoMantenimiento.objects.get(codigo="RECIBIDO")
        sol_user = User.objects.get(email="solicitante@emi.edu.bo")
        esp_user = User.objects.get(email="especialista@emi.edu.bo")
        aux_user = User.objects.get(email="auxiliar.sg@emi.edu.bo")

        director = User.objects.create_user(
            username="director_qa",
            email="director@emi.edu.bo",
            password="Prueba#2026",
            nombre_completo="Director QA",
        )
        UsuarioRol.objects.create(usuario=director, rol=Rol.objects.get(codigo="DIRECTOR"), activo=True)

        ticket = Ticket.objects.create(
            codigo="SOP-2099-0501",
            titulo="Falla monitor laboratorio",
            descripcion="Sin video en PC",
            area=area,
            categoria=cat,
            estado=est_nuevo,
            solicitante=sol_user,
            tecnico_asignado=esp_user,
            ubicacion="Lab 1",
            equipo_afectado="PC-501",
        )
        RequerimientoMantenimiento.objects.create(
            codigo="MTO-2099-0501",
            titulo="Fuga en grifo baño 1",
            descripcion="Gotea constantemente",
            area=area,
            solicitante=sol_user,
            auxiliar_asignado=aux_user,
            estado=est_mto,
            ubicacion="Piso 1",
        )
        SolicitudCompra.objects.create(
            codigo="CMP-2099-0501",
            titulo="Compra prueba preauditoria",
            descripcion="Repuesto switch",
            solicitante=sol_user,
            area=area,
            tipo="BIEN",
            cantidad=1,
            monto_estimado=Decimal("80.00"),
            estado="CREADO_PENDIENTE_DAF",
        )

        casos = [
            # SOLICITANTE
            ("solicitante@emi.edu.bo", "¿Qué puedo hacer con mi rol en SIA?", "Solicitante", None),
            ("solicitante@emi.edu.bo", "cuantos tickets de soporte tengo activos", "ticket(s) de soporte activo", None),
            ("solicitante@emi.edu.bo", "cuantos requerimientos de mantenimiento tengo activos", "requerimiento(s) de mantenimiento activo", None),
            ("solicitante@emi.edu.bo", "cual es mi solicitud mas reciente", "más reciente", None),
            ("solicitante@emi.edu.bo", f"estado del ticket {ticket.codigo}", ticket.codigo, None),
            ("solicitante@emi.edu.bo", "quiero hacer una solicitud", "armamos juntos", "CREAR_SOLICITUD"),
            ("solicitante@emi.edu.bo", "llevame a mis solicitudes", "seguimiento", "NAVEGACION"),
            ("solicitante@emi.edu.bo", "Y qué puedes hacer un jefe de mantenimiento?", "Jefe de Mantenimiento", None),
            # JEFE_UTIC
            ("jefe.utic@emi.edu.bo", "¿Cuál es mi rol y mis funciones?", "Jefe de UTIC", None),
            ("jefe.utic@emi.edu.bo", "¿Qué tickets nuevos hay sin asignar?", "Jefatura UTIC", None),
            ("jefe.utic@emi.edu.bo", "¿Cuál es la carga actual de los especialistas?", "R07", None),
            ("jefe.utic@emi.edu.bo", "muéstrame las alertas SLA", "Alertas SLA", None),
            ("jefe.utic@emi.edu.bo", "¿Qué tickets están pendientes de informe o cierre?", "pendientes de validación", None),
            ("jefe.utic@emi.edu.bo", "llévame a soporte", "soporte", "NAVEGACION"),
            # ESPECIALISTA
            ("especialista@emi.edu.bo", "¿Cuáles son mis funciones?", "Especialista de Soporte Técnico", None),
            ("especialista@emi.edu.bo", "tickets asignados por recibir", "Especialista UTIC", None),
            ("especialista@emi.edu.bo", "tickets en ejecucion", "Especialista UTIC", None),
            ("especialista@emi.edu.bo", "tickets pendientes de pruebas", "Especialista UTIC", None),
            ("especialista@emi.edu.bo", "tiempos de atencion asignados sla", "SLA", None),
            ("especialista@emi.edu.bo", "llévame a soporte", "soporte", "NAVEGACION"),
            # SERVICIOS_GENERALES
            ("servicios.generales@emi.edu.bo", "¿Cuáles son mis funciones?", "Jefe de Mantenimiento", None),
            ("servicios.generales@emi.edu.bo", "requerimientos pendientes de clasificar o derivar", "Jefatura Mantenimiento", None),
            ("servicios.generales@emi.edu.bo", "órdenes de mantenimiento en curso", "Jefatura Mantenimiento", None),
            ("servicios.generales@emi.edu.bo", "órdenes con informe técnico para revisión", "Jefatura Mantenimiento", None),
            ("servicios.generales@emi.edu.bo", "requerimientos en espera de compra o caja chica", "Jefatura Mantenimiento", None),
            ("servicios.generales@emi.edu.bo", "llévame a mantenimiento", "mantenimiento", "NAVEGACION"),
            # AUXILIAR_SERVICIOS_GENERALES
            ("auxiliar.sg@emi.edu.bo", "¿Cuáles son mis funciones?", "Auxiliar de Mantenimiento", None),
            ("auxiliar.sg@emi.edu.bo", "órdenes pendientes por recibir", "Auxiliar Mantenimiento", None),
            ("auxiliar.sg@emi.edu.bo", "órdenes en reparacion", "Auxiliar Mantenimiento", None),
            ("auxiliar.sg@emi.edu.bo", "órdenes listas para probar o informe", "Auxiliar Mantenimiento", None),
            ("auxiliar.sg@emi.edu.bo", "componentes listos en almacen", "Auxiliar Mantenimiento", None),
            ("auxiliar.sg@emi.edu.bo", "llévame a mantenimiento", "mantenimiento", "NAVEGACION"),
            # DAF
            ("daf@emi.edu.bo", "¿Cuáles son mis funciones?", "Dirección de Asuntos Financieros", None),
            ("daf@emi.edu.bo", "solicitudes pendientes de evaluacion o certificacion", "Bandeja DAF", None),
            ("daf@emi.edu.bo", "compras esperando autorizacion preventiva", "Bandeja DAF", None),
            ("daf@emi.edu.bo", "solicitudes que superan el limite de caja chica", "límite configurado de Caja Chica", None),
            ("daf@emi.edu.bo", "¿Cuál es el saldo de caja chica?", "Fondo Mensual de Caja Chica", None),
            ("daf@emi.edu.bo", "detalle de la compra CMP-2099-0501", "CMP-2099-0501", None),
            ("daf@emi.edu.bo", "llévame a compras", "compras", "NAVEGACION"),
            # TESORERIA
            ("tesoreria@emi.edu.bo", "¿Cuáles son mis funciones?", "Tesorería", None),
            ("tesoreria@emi.edu.bo", "solicitudes pendientes de pago o por desembolsar", "Tesorería", None),
            ("tesoreria@emi.edu.bo", "compras desembolsadas recientemente", "Tesorería", None),
            ("tesoreria@emi.edu.bo", "¿Cuál es el saldo restante de caja chica?", "Fondo Mensual de Caja Chica", None),
            ("tesoreria@emi.edu.bo", "llévame a compras", "compras", "NAVEGACION"),
            # ENCARGADO_COMPRAS_ALMACEN
            ("almacen@emi.edu.bo", "¿Cuáles son mis funciones?", "Encargado de Compras y Almacén", None),
            ("almacen@emi.edu.bo", "pedidos en gestion de adquisicion", "Almacén y Compras", None),
            ("almacen@emi.edu.bo", "compras registradas por ingresar a almacen", "Almacén y Compras", None),
            ("almacen@emi.edu.bo", "compras listas para entrega o acta", "Almacén y Compras", None),
            ("almacen@emi.edu.bo", "¿Cuál es el saldo de caja chica?", "Fondo Mensual de Caja Chica", None),
            ("almacen@emi.edu.bo", "llévame a compras", "compras", "NAVEGACION"),
            # DIRECTOR
            ("director@emi.edu.bo", "¿Cuáles son mis funciones?", "Director", None),
            ("director@emi.edu.bo", "dame el resumen ejecutivo global de hoy", "Resumen Ejecutivo", None),
            ("director@emi.edu.bo", "muestrame las alertas criticas y sla", "Alertas Operativas", None),
            ("director@emi.edu.bo", "¿Cuál es el saldo de caja chica?", "Fondo Mensual de Caja Chica", None),
            ("director@emi.edu.bo", "llévame a mi panel principal", "panel principal", "NAVEGACION"),
            # ADMIN
            ("admin@emi.edu.bo", "¿Cuáles son mis funciones?", "Administrador", None),
            ("admin@emi.edu.bo", "dame el resumen ejecutivo de hoy", "Resumen Ejecutivo", None),
            ("admin@emi.edu.bo", "llévame a mi panel principal", "panel principal", "NAVEGACION"),
            # SUPERUSER
            ("superuser@emi.edu.bo", "¿Cuáles son mis funciones?", "Superuser", None),
            ("superuser@emi.edu.bo", "¿Cuál es el resumen técnico y de seguridad hoy?", "Resumen Técnico del Sistema", None),
            ("superuser@emi.edu.bo", "quiero crear una solicitud", "Superuser", None),
            ("superuser@emi.edu.bo", "llévame a mi panel principal", "panel principal", "NAVEGACION"),
        ]

        for email, mensaje, texto_esperado, tipo_accion in casos:
            client = self._client_para(email)
            r = client.post("/api/asistente/chat/", {"mensaje": mensaje, "stream": False}, format="json")
            self.assertEqual(r.status_code, 200, f"[{email}] {mensaje} -> {r.status_code} {r.data}")
            self.assertIn(texto_esperado.lower(), r.data.get("respuesta", "").lower(), f"[{email}] {mensaje} => {r.data}")
            if tipo_accion:
                self.assertEqual(r.data.get("accion", {}).get("tipo"), tipo_accion, f"[{email}] {mensaje} accion={r.data.get('accion')}")
            else:
                self.assertNotIn("accion", r.data, f"[{email}] {mensaje} accion inesperada={r.data.get('accion')}")

    def test_catalogo_completo_sugerencias_y_variantes_multiformato(self):
        from usuarios.models import Rol, UsuarioRol

        # Asegurar cuenta DIRECTOR en el test
        if not User.objects.filter(email="director@emi.edu.bo").exists():
            director = User.objects.create_user(
                username="director_cat",
                email="director@emi.edu.bo",
                password="Prueba#2026",
                nombre_completo="Director Catálogo",
            )
            UsuarioRol.objects.create(usuario=director, rol=Rol.objects.get(codigo="DIRECTOR"), activo=True)

        cuentas = {
            "SOLICITANTE": "solicitante@emi.edu.bo",
            "JEFE_UTIC": "jefe.utic@emi.edu.bo",
            "ESPECIALISTA": "especialista@emi.edu.bo",
            "SERVICIOS_GENERALES": "servicios.generales@emi.edu.bo",
            "AUXILIAR_SERVICIOS_GENERALES": "auxiliar.sg@emi.edu.bo",
            "DAF": "daf@emi.edu.bo",
            "TESORERIA": "tesoreria@emi.edu.bo",
            "ENCARGADO_COMPRAS_ALMACEN": "almacen@emi.edu.bo",
            "DIRECTOR": "director@emi.edu.bo",
            "ADMIN": "admin@emi.edu.bo",
            "SUPERUSER": "superuser@emi.edu.bo",
        }

        total_preguntas = 0
        for rol, email in cuentas.items():
            c = self._client_para(email)
            r_sug = c.get("/api/asistente/sugerencias/")
            self.assertEqual(r_sug.status_code, 200, f"sugerencias {rol}: {r_sug.data}")
            self.assertEqual(r_sug.data["rol"], rol)
            categorias = r_sug.data["categorias"]
            self.assertTrue(len(categorias) >= 2, f"{rol} sin categorias")

            for cat in categorias:
                for pregunta in cat["preguntas"]:
                    total_preguntas += 1
                    r = c.post("/api/asistente/chat/", {"mensaje": pregunta, "stream": False}, format="json")
                    self.assertEqual(r.status_code, 200, f"[{rol}] {pregunta} -> {r.status_code}")
                    origen = r.data.get("origen")
                    accion = r.data.get("accion", {}).get("tipo")
                    self.assertTrue(
                        origen in ("consulta_sia", "asistente_sia") or accion in ("CREAR_SOLICITUD", "NAVEGACION"),
                        f"[{rol}] '{pregunta}' cayó fuera de ruta determinística: origen={origen}, resp={r.data}",
                    )
                    self.assertTrue(bool(r.data.get("respuesta", "").strip()), f"[{rol}] '{pregunta}' respuesta vacía")

        self.assertGreaterEqual(total_preguntas, 140)

        # Variantes coloquiales / jerga / errores de dictado / prefijos conversacionales
        variantes = [
            ("solicitante@emi.edu.bo", "oye tati por favor dime si tengo notis sin leer"),
            ("solicitante@emi.edu.bo", "tengo casos rechazados en manto?"),
            ("jefe.utic@emi.edu.bo", "porfa dime quien esta libre para asignar tics"),
            ("jefe.utic@emi.edu.bo", "hay tics vencidos o fuera de tiempo?"),
            ("especialista@emi.edu.bo", "dime que repuestos ya llegaron a bodega"),
            ("servicios.generales@emi.edu.bo", "dime como esta la carga de los auxiliares en manto"),
            ("auxiliar.sg@emi.edu.bo", "tengo repuestos listos en bodega?"),
            ("daf@emi.edu.bo", "listame los expedientes con certificacion faltante o evaluasion inicial"),
            ("tesoreria@emi.edu.bo", "cuanto queda en la chica este mes"),
            ("tesoreria@emi.edu.bo", "cual es el saldo actual de la caja chika?"),
            ("almacen@emi.edu.bo", "hay pedidos de manto en revision de stock?"),
            ("director@emi.edu.bo", "dime que compas esperan mi vb"),
            ("director@emi.edu.bo", "infomes tecnicos elevados"),
            ("superuser@emi.edu.bo", "muestrame los ultimos eventos de seguridad en auditoria"),
            ("superuser@emi.edu.bo", "cuantos roles activos hay ahorita"),
        ]
        for email, msg in variantes:
            c = self._client_para(email)
            r = c.post("/api/asistente/chat/", {"mensaje": msg, "stream": False}, format="json")
            self.assertEqual(r.status_code, 200, f"variante '{msg}': {r.data}")
            self.assertEqual(r.data.get("origen"), "consulta_sia", f"variante '{msg}' no resolvió en diccionario: {r.data}")

    def test_fecha_biometria_en_hora_local_bolivia(self):
        from datetime import datetime, timezone as dt_tz
        from usuarios.models import BiometriaFacial
        from asistente.consultas_roles import _estado_biometria_usuario

        u = User.objects.get(email="solicitante@emi.edu.bo")
        reg_utc = datetime(2026, 12, 5, 12, 5, 0, tzinfo=dt_tz.utc)
        BiometriaFacial.objects.update_or_create(
            usuario=u,
            defaults={"habilitado": True, "descriptor": [0.1, 0.2, 0.3], "registrado_en": reg_utc},
        )
        txt = _estado_biometria_usuario(u)
        self.assertIn("05/12/2026 08:05", txt)
        self.assertNotIn("12:05", txt)
