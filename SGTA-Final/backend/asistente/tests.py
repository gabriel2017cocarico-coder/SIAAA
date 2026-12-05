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
