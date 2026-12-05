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
