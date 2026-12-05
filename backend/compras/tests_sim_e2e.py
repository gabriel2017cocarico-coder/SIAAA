from django.core.files.uploadedfile import SimpleUploadedFile
from django.core.management import call_command
from rest_framework.test import APITestCase

from compras.models import SolicitudCompra
from mantenimiento.models import RequerimientoMantenimiento
from soporte.models import CategoriaTicket, Ticket
from usuarios.models import Area, Rol, Usuario, UsuarioRol


class SimulacroFlujosCompletosE2ETests(APITestCase):
    """Simula de principio a fin los 5 flujos reales del sistema verificando
    que cada rol vea el expediente en su bandeja y pueda completar su paso
    hasta el cierre definitivo."""

    def setUp(self):
        call_command("cargar_permisos_sigta")
        self.area = Area.objects.create(codigo="EMI-SCZ", nombre="Ingeniería")
        self.categoria = CategoriaTicket.objects.get(codigo="HARDWARE")
        self.usuarios = {}

        roles_necesarios = (
            "SOLICITANTE",
            "JEFE_UTIC",
            "ESPECIALISTA",
            "SERVICIOS_GENERALES",
            "AUXILIAR_SERVICIOS_GENERALES",
            "DAF",
            "DIRECTOR",
            "TESORERIA",
            "ENCARGADO_COMPRAS_ALMACEN",
            "ADMIN",
        )
        for codigo in roles_necesarios:
            rol = Rol.objects.get(codigo=codigo)
            usuario = Usuario.objects.create_user(
                username=f"e2e_{codigo.lower()}",
                email=f"e2e_{codigo.lower()}@emi.edu.bo",
                nombre_completo=f"Usuario {codigo}",
                password="Hola123*",
            )
            UsuarioRol.objects.create(usuario=usuario, rol=rol, activo=True)
            self.usuarios[codigo] = usuario

    def auth(self, rol):
        self.client.force_authenticate(self.usuarios[rol])

    @staticmethod
    def img(nombre="ev.jpg"):
        return SimpleUploadedFile(nombre, b"\xff\xd8\xff\xe0", content_type="image/jpeg")

    @staticmethod
    def pdf(nombre="doc.pdf"):
        return SimpleUploadedFile(nombre, b"%PDF-1.4\ncontenido", content_type="application/pdf")

    @staticmethod
    def firma():
        return [[[10, 10], [80, 40], [120, 25]]]

    @staticmethod
    def items_data(resp):
        data = resp.data
        return data if isinstance(data, list) else data.get("results", [])

    def assert_visible_en_bandeja(self, rol, url, item_id, msg=""):
        self.auth(rol)
        r = self.client.get(url)
        self.assertEqual(r.status_code, 200, f"{rol} GET {url}: {r.data}")
        ids = [x["id"] for x in self.items_data(r)]
        self.assertIn(item_id, ids, f"{rol} no ve id={item_id} en {url}. {msg}")

    def _ejecutar_compra_almacen_hasta_entrega(self, compra_id, recibe_nombre):
        # DAF ve y evalúa
        self.assert_visible_en_bandeja("DAF", "/api/compras/solicitudes/", compra_id)
        r = self.client.post(f"/api/compras/solicitudes/{compra_id}/evaluar-daf/", {"califica": True}, format="json")
        self.assertEqual(r.status_code, 200, f"evaluar-daf: {r.data}")

        # DAF bandeja certificación y certificar
        self.assert_visible_en_bandeja("DAF", "/api/compras/solicitudes/?bandeja=certificacion", compra_id)
        r = self.client.post(
            f"/api/compras/solicitudes/{compra_id}/certificar-daf/",
            {"certificacion_presupuestaria": self.pdf("cert.pdf")},
            format="multipart",
        )
        self.assertEqual(r.status_code, 200, f"certificar-daf: {r.data}")

        # Director bandeja dirección y V°B°
        self.assert_visible_en_bandeja("DIRECTOR", "/api/compras/solicitudes/?bandeja=direccion", compra_id)
        r = self.client.post(f"/api/compras/solicitudes/{compra_id}/visto-bueno-director/", {}, format="json")
        self.assertEqual(r.status_code, 200, f"visto-bueno-director: {r.data}")

        # Tesorería bandeja y recibo + desembolso
        self.assert_visible_en_bandeja("TESORERIA", "/api/compras/solicitudes/?tesoreria=1", compra_id)
        monto = SolicitudCompra.objects.get(pk=compra_id).monto_estimado or "50.00"
        recibo = self.client.post(
            f"/api/compras/solicitudes/{compra_id}/recibos-tesoreria/",
            {
                "monto_desembolsado": str(monto),
                "responsable_adquisicion": "Encargado Almacén",
                "tipo_desembolso": "Efectivo",
            },
            format="json",
        )
        self.assertEqual(recibo.status_code, 201, f"recibos-tesoreria: {recibo.data}")

        r = self.client.post(
            f"/api/compras/solicitudes/{compra_id}/desembolsar/",
            {
                "monto_desembolsado": str(monto),
                "responsable_adquisicion": "Encargado Almacén",
                "tipo_desembolso": "Efectivo",
                "recibo_id": recibo.data["id"],
                "recibo_firmado": self.pdf("recibo-firmado.pdf"),
            },
            format="multipart",
        )
        self.assertEqual(r.status_code, 200, f"desembolsar: {r.data}")

        # Almacén: ve expediente, confirma fondos, compra, ingresa, despacha, genera acta y entrega
        self.assert_visible_en_bandeja("ENCARGADO_COMPRAS_ALMACEN", "/api/compras/solicitudes/", compra_id)
        r = self.client.post(
            f"/api/compras/solicitudes/{compra_id}/confirmar-recepcion-fondos/",
            {"firma": self.firma()},
            format="json",
        )
        self.assertEqual(r.status_code, 200, f"confirmar-recepcion-fondos: {r.data}")

        r = self.client.post(
            f"/api/compras/solicitudes/{compra_id}/registrar-compra/",
            {
                "monto_real": str(monto),
                "proveedor": "Proveedor Oficial",
                "componente_verificado": True,
                "observacion_verificacion": "Conforme",
                "comprobante_compra": self.pdf("factura.pdf"),
            },
            format="multipart",
        )
        self.assertEqual(r.status_code, 200, f"registrar-compra: {r.data}")

        r = self.client.post(
            f"/api/compras/solicitudes/{compra_id}/registrar-ingreso-almacen/",
            {"cantidad_recibida": 1, "responsable_recepcion": "Encargado Almacén"},
            format="json",
        )
        self.assertEqual(r.status_code, 200, f"registrar-ingreso-almacen: {r.data}")

        r = self.client.post(
            f"/api/compras/solicitudes/{compra_id}/registrar-despacho-almacen/",
            {"cantidad_entregada": 1, "entregado_a": recibe_nombre},
            format="json",
        )
        self.assertEqual(r.status_code, 200, f"registrar-despacho-almacen: {r.data}")

        acta = self.client.post(
            f"/api/compras/solicitudes/{compra_id}/actas-almacen/",
            {"recibe": recibe_nombre, "entrega_confirmada": True, "observaciones": "Entrega OK"},
            format="json",
        )
        self.assertEqual(acta.status_code, 201, f"actas-almacen: {acta.data}")

        r = self.client.post(
            f"/api/compras/solicitudes/{compra_id}/entregar-con-acta/",
            {"acta_id": acta.data["id"], "acta_conformidad": self.pdf("acta-firmada.pdf")},
            format="multipart",
        )
        self.assertEqual(r.status_code, 200, f"entregar-con-acta: {r.data}")
        return r.data

    def test_01_soporte_sin_compra_completo_y_reapertura(self):
        # 1. Solicitante crea ticket
        self.auth("SOLICITANTE")
        r = self.client.post(
            "/api/soporte/tickets/",
            {
                "titulo": "Soporte sin compra E2E",
                "descripcion": "No abre el sistema contable",
                "area": self.area.id,
                "ubicacion": "Lab 1",
                "equipo_afectado": "PC-01",
                "categoria": self.categoria.id,
                "evidencia_archivo": self.img(),
            },
            format="multipart",
        )
        self.assertEqual(r.status_code, 201, r.data)
        pk = r.data["ticket"]["id"]

        # 2. Jefe UTIC ve en bandeja, valida, clasifica y asigna
        self.assert_visible_en_bandeja("JEFE_UTIC", "/api/soporte/tickets/", pk)
        self.assertEqual(self.client.post(f"/api/soporte/tickets/{pk}/validar-ticket/", {"es_valido": True}, format="json").status_code, 200)
        self.assertEqual(self.client.post(f"/api/soporte/tickets/{pk}/clasificar-prioridad/", {"prioridad": "MEDIA", "criterio_tecnico": "Atender en el día"}, format="json").status_code, 200)
        self.assertEqual(self.client.post(f"/api/soporte/tickets/{pk}/designar-revision/", {"tecnico_id": self.usuarios["ESPECIALISTA"].id}, format="json").status_code, 200)

        # 3. Especialista ve en bandeja, inicia, diagnostica SIN compra, interviene, pruebas
        self.assert_visible_en_bandeja("ESPECIALISTA", "/api/soporte/tickets/", pk)
        self.assertEqual(self.client.post(f"/api/soporte/tickets/{pk}/iniciar-atencion/", {}, format="json").status_code, 200)
        self.assertEqual(
            self.client.post(
                f"/api/soporte/tickets/{pk}/registrar-diagnostico/",
                {"diagnostico": "Servicio detenido", "plan_solucion": "Reiniciar agente", "requiere_compra": False},
                format="json",
            ).status_code,
            200,
        )
        self.assertEqual(
            self.client.post(
                f"/api/soporte/tickets/{pk}/registrar-intervencion/",
                {"solucion": "Agente reiniciado y verificado", "acciones_realizadas": "Reinicio y limpieza"},
                format="json",
            ).status_code,
            200,
        )
        r = self.client.post(
            f"/api/soporte/tickets/{pk}/pruebas-tecnicas/",
            {
                "resultado_pruebas": "Sistema operativo al 100%",
                "funciona_tecnicamente": True,
                "informe_tecnico": "Se restableció la operatividad completa.",
                "firma": self.firma(),
            },
            format="json",
        )
        self.assertEqual(r.status_code, 200, r.data)
        self.assertEqual(r.data["ticket"]["estado_codigo"], "PENDIENTE_CONFORMIDAD")

        # 4. Solicitante ve en su bandeja (?propias=1 y normal) en PENDIENTE_CONFORMIDAD y da conformidad
        self.assert_visible_en_bandeja("SOLICITANTE", "/api/soporte/tickets/?propias=1", pk)
        r = self.client.post(
            f"/api/soporte/tickets/{pk}/informar-conformidad/",
            {"conformidad": True, "observaciones": "Todo correcto."},
            format="json",
        )
        self.assertEqual(r.status_code, 200, r.data)
        self.assertEqual(r.data["ticket"]["estado_codigo"], "PENDIENTE_INFORME_FINAL")

        # 5. Jefe UTIC elabora informe final -> CERRADO
        self.assert_visible_en_bandeja("JEFE_UTIC", "/api/soporte/tickets/", pk)
        r = self.client.post(
            f"/api/soporte/tickets/{pk}/elaborar-informe-final/",
            {"informe_final": "Caso cerrado conforme.", "firma": self.firma()},
            format="json",
        )
        self.assertEqual(r.status_code, 200, r.data)
        self.assertEqual(r.data["ticket"]["estado_codigo"], "CERRADO")

        # 6. Director recibe informe -> proceso_finalizado_en
        self.assert_visible_en_bandeja("DIRECTOR", "/api/soporte/tickets/", pk)
        r = self.client.post(f"/api/soporte/tickets/{pk}/recibir-informe/", {}, format="json")
        self.assertEqual(r.status_code, 200, r.data)
        self.assertIsNotNone(r.data["ticket"]["proceso_finalizado_en"])

        # 7. Solicitante puede reabrir dentro de 7 días (R06)
        self.auth("SOLICITANTE")
        r = self.client.post(
            f"/api/soporte/tickets/{pk}/reabrir/",
            {"motivo": "Volvió a presentarse la falla horas después."},
            format="json",
        )
        self.assertEqual(r.status_code, 200, r.data)

    def test_02_soporte_con_compra_completo(self):
        self.auth("SOLICITANTE")
        r = self.client.post(
            "/api/soporte/tickets/",
            {
                "titulo": "Soporte con compra E2E",
                "descripcion": "Fuente quemada",
                "area": self.area.id,
                "ubicacion": "Lab 2",
                "equipo_afectado": "PC-02",
                "categoria": self.categoria.id,
                "evidencia_archivo": self.img(),
            },
            format="multipart",
        )
        self.assertEqual(r.status_code, 201, r.data)
        pk = r.data["ticket"]["id"]

        self.auth("JEFE_UTIC")
        self.client.post(f"/api/soporte/tickets/{pk}/validar-ticket/", {"es_valido": True}, format="json")
        self.client.post(f"/api/soporte/tickets/{pk}/clasificar-prioridad/", {"prioridad": "ALTA", "criterio_tecnico": "Urgente"}, format="json")
        self.client.post(f"/api/soporte/tickets/{pk}/designar-revision/", {"tecnico_id": self.usuarios["ESPECIALISTA"].id}, format="json")

        self.auth("ESPECIALISTA")
        self.client.post(f"/api/soporte/tickets/{pk}/iniciar-atencion/", {}, format="json")
        self.client.post(
            f"/api/soporte/tickets/{pk}/registrar-diagnostico/",
            {"diagnostico": "Fuente dañada", "plan_solucion": "Reemplazar fuente", "requiere_compra": True},
            format="json",
        )
        r = self.client.post(
            f"/api/soporte/tickets/{pk}/solicitar-requerimiento-componente/",
            {
                "componente_requerido": "Fuente ATX 500W",
                "cantidad_componente": 1,
                "especificaciones_tecnicas": "500W real",
                "justificacion_compra": "Equipo inoperativo",
                "costo_estimado": "90.00",
                "cotizacion_archivo": self.pdf("cot.pdf"),
            },
            format="multipart",
        )
        self.assertEqual(r.status_code, 200, r.data)

        self.auth("JEFE_UTIC")
        r = self.client.post(f"/api/soporte/tickets/{pk}/validar-viabilidad-compra/", {}, format="json")
        self.assertEqual(r.status_code, 200, r.data)
        r = self.client.post(
            f"/api/soporte/tickets/{pk}/evaluar-viabilidad-compra/",
            {"viable": True, "poa": self.pdf("poa.pdf"), "pedido": self.pdf("pedido.pdf")},
            format="multipart",
        )
        self.assertEqual(r.status_code, 200, r.data)
        compra_codigo = r.data["ticket"]["codigo_compra_vinculada"]
        compra_id = SolicitudCompra.objects.get(codigo=compra_codigo).id

        # Todo el circuito de compra hasta entrega con acta al especialista
        self._ejecutar_compra_almacen_hasta_entrega(compra_id, self.usuarios["ESPECIALISTA"].nombre_completo)

        # Especialista ya debe tener habilitado intervenir y probar
        self.assert_visible_en_bandeja("ESPECIALISTA", "/api/soporte/tickets/", pk)
        r = self.client.post(
            f"/api/soporte/tickets/{pk}/registrar-intervencion/",
            {"solucion": "Fuente nueva instalada", "acciones_realizadas": "Cambio de fuente"},
            format="json",
        )
        self.assertEqual(r.status_code, 200, f"registrar-intervencion tras entrega: {r.data}")
        r = self.client.post(
            f"/api/soporte/tickets/{pk}/pruebas-tecnicas/",
            {
                "resultado_pruebas": "Encendido estable",
                "funciona_tecnicamente": True,
                "informe_tecnico": "Cambio exitoso",
                "firma": self.firma(),
            },
            format="json",
        )
        self.assertEqual(r.status_code, 200, r.data)
        self.assertEqual(r.data["ticket"]["estado_codigo"], "PENDIENTE_CONFORMIDAD")

        self.assert_visible_en_bandeja("SOLICITANTE", "/api/soporte/tickets/?propias=1", pk)
        r = self.client.post(
            f"/api/soporte/tickets/{pk}/informar-conformidad/",
            {"conformidad": True, "observaciones": "Equipo funcionando"},
            format="json",
        )
        self.assertEqual(r.status_code, 200, r.data)

        self.auth("JEFE_UTIC")
        r = self.client.post(
            f"/api/soporte/tickets/{pk}/elaborar-informe-final/",
            {"informe_final": "Cierre con repuesto adquirido.", "firma": self.firma()},
            format="json",
        )
        self.assertEqual(r.status_code, 200, r.data)

        self.auth("DIRECTOR")
        r = self.client.post(f"/api/soporte/tickets/{pk}/recibir-informe/", {}, format="json")
        self.assertEqual(r.status_code, 200, r.data)
        self.assertIsNotNone(r.data["ticket"]["proceso_finalizado_en"])

    def test_03_mantenimiento_con_compra_completo_y_conformidad(self):
        self.auth("SOLICITANTE")
        r = self.client.post(
            "/api/mantenimiento/requerimientos/",
            {
                "titulo": "Mantenimiento con compra E2E",
                "descripcion": "Fuga en válvula de agua",
                "ubicacion": "Bloque B",
                "evidencia_archivo": self.img(),
            },
            format="multipart",
        )
        self.assertEqual(r.status_code, 201, r.data)
        pk = r.data["requerimiento"]["id"]

        self.assert_visible_en_bandeja("SERVICIOS_GENERALES", "/api/mantenimiento/requerimientos/", pk)
        self.assertEqual(self.client.post(f"/api/mantenimiento/requerimientos/{pk}/validar-ticket/", {"es_valido": True}, format="json").status_code, 200)
        self.assertEqual(self.client.post(f"/api/mantenimiento/requerimientos/{pk}/clasificar-prioridad/", {"prioridad": "ALTA", "criterio_prioridad": "Fuga activa"}, format="json").status_code, 200)
        self.assertEqual(self.client.post(f"/api/mantenimiento/requerimientos/{pk}/designar-revision/", {"tecnico_id": self.usuarios["AUXILIAR_SERVICIOS_GENERALES"].id}, format="json").status_code, 200)

        self.assert_visible_en_bandeja("AUXILIAR_SERVICIOS_GENERALES", "/api/mantenimiento/requerimientos/", pk)
        r = self.client.post(
            f"/api/mantenimiento/requerimientos/{pk}/solicitar-requerimiento/",
            {
                "producto_requerido": "Válvula 1/2 pulgada",
                "especificacion_producto": "Bronce",
                "cantidad_requerida": 1,
                "costo_estimado": "85.00",
                "cotizacion_archivo": self.pdf("proforma.pdf"),
            },
            format="multipart",
        )
        self.assertEqual(r.status_code, 200, r.data)

        self.assert_visible_en_bandeja("SERVICIOS_GENERALES", "/api/mantenimiento/requerimientos/", pk)
        self.assertEqual(self.client.post(f"/api/mantenimiento/requerimientos/{pk}/validar-viabilidad-compra/", {}, format="json").status_code, 200)
        r = self.client.post(
            f"/api/mantenimiento/requerimientos/{pk}/evaluar-viabilidad-compra/",
            {"viable": True, "poa": self.pdf("poa.pdf"), "pedido": self.pdf("pedido.pdf")},
            format="multipart",
        )
        self.assertEqual(r.status_code, 200, r.data)
        compra_codigo = r.data["requerimiento"]["codigo_compra_vinculada"]
        compra_id = SolicitudCompra.objects.get(codigo=compra_codigo).id

        # Circuito de compra hasta entrega al auxiliar
        self._ejecutar_compra_almacen_hasta_entrega(compra_id, self.usuarios["AUXILIAR_SERVICIOS_GENERALES"].nombre_completo)

        # Auxiliar recibe componente con acta y completa reparación + pruebas + informe
        self.assert_visible_en_bandeja("AUXILIAR_SERVICIOS_GENERALES", "/api/mantenimiento/requerimientos/", pk)
        r = self.client.post(
            f"/api/mantenimiento/requerimientos/{pk}/recibir-componente-acta/",
            {"observacion_recepcion_componente": "Recibido completo"},
            format="json",
        )
        self.assertEqual(r.status_code, 200, f"recibir-componente-acta: {r.data}")
        self.assertEqual(self.client.post(f"/api/mantenimiento/requerimientos/{pk}/realizar-mantenimiento/", {"trabajo_realizado": "Válvula instalada"}, format="json").status_code, 200)
        self.assertEqual(self.client.post(f"/api/mantenimiento/requerimientos/{pk}/pruebas-tecnicas/", {"resultado_pruebas": "Sin fugas bajo presión"}, format="json").status_code, 200)
        r = self.client.post(
            f"/api/mantenimiento/requerimientos/{pk}/registrar-informe/",
            {"informe_trabajo": "Instalación terminada", "firma": self.firma()},
            format="json",
        )
        self.assertEqual(r.status_code, 200, r.data)
        self.assertEqual(r.data["requerimiento"]["estado_codigo"], "INFORME_REGISTRADO")

        # Solicitante ve requerimiento en ?propias=1 y confirma funcionamiento -> CONFORMIDAD_INFORMADA
        self.assert_visible_en_bandeja("SOLICITANTE", "/api/mantenimiento/requerimientos/?propias=1", pk)
        r = self.client.post(
            f"/api/mantenimiento/requerimientos/{pk}/verificar-funcionamiento/",
            {"problema_resuelto": True, "observaciones": "Ya no gotea."},
            format="json",
        )
        self.assertEqual(r.status_code, 200, f"verificar-funcionamiento: {r.data}")
        self.assertEqual(r.data["requerimiento"]["estado_codigo"], "CONFORMIDAD_INFORMADA")

        # Jefe Mantenimiento elabora informe final -> FINALIZADO
        self.assert_visible_en_bandeja("SERVICIOS_GENERALES", "/api/mantenimiento/requerimientos/", pk)
        r = self.client.post(
            f"/api/mantenimiento/requerimientos/{pk}/elaborar-informe-final/",
            {"informe_final": "Mantenimiento concluido y validado.", "firma": self.firma()},
            format="json",
        )
        self.assertEqual(r.status_code, 200, r.data)

        # Director recibe informe -> FINALIZADO completo
        self.assert_visible_en_bandeja("DIRECTOR", "/api/mantenimiento/requerimientos/", pk)
        r = self.client.post(f"/api/mantenimiento/requerimientos/{pk}/recibir-informe/", {}, format="json")
        self.assertEqual(r.status_code, 200, r.data)
        self.assertEqual(r.data["requerimiento"]["estado_codigo"], "FINALIZADO")
        self.assertIsNotNone(r.data["requerimiento"]["proceso_finalizado_en"])

    def test_04_compra_directa_mayor_500_con_3_cotizaciones(self):
        self.auth("SOLICITANTE")
        r = self.client.post(
            "/api/compras/solicitudes/",
            {
                "titulo": "Switch de red 24 puertos",
                "descripcion": "Reemplazo switch principal",
                "area": self.area.id,
                "tipo": "BIEN",
                "cantidad": 1,
                "especificaciones": "Gigabit administrable",
                "justificacion": "Necesario para laboratorio",
                "monto_estimado": "850.00",
                "informe": self.pdf("informe.pdf"),
                "poa": self.pdf("poa.pdf"),
                "pedido": self.pdf("pedido.pdf"),
                "proforma": self.pdf("proforma.pdf"),
            },
            format="multipart",
        )
        self.assertEqual(r.status_code, 201, r.data)
        cid = r.data["id"]

        for idx in range(1, 4):
            rc = self.client.post(
                f"/api/compras/solicitudes/{cid}/cotizaciones/",
                {
                    "proveedor": f"Proveedor {idx}",
                    "descripcion": "Switch de red 24 puertos",
                    "cantidad": 1,
                    "precio_unitario": str(850 + idx * 10),
                    "documento": self.pdf(f"cot{idx}.pdf"),
                },
                format="multipart",
            )
            self.assertEqual(rc.status_code, 201, rc.data)

        # DAF consulta cotizaciones (no registra) y evalúa expediente > Bs. 500
        self.auth("DAF")
        self.assertEqual(self.client.get(f"/api/compras/solicitudes/{cid}/cotizaciones/").status_code, 200)

        self._ejecutar_compra_almacen_hasta_entrega(cid, self.usuarios["SOLICITANTE"].nombre_completo)

        # Solicitante firma acta y recibe solicitud -> CERRADO_ARCHIVADO
        self.assert_visible_en_bandeja("SOLICITANTE", "/api/compras/solicitudes/", cid)
        r = self.client.post(
            f"/api/compras/solicitudes/{cid}/firmar-acta/",
            {"firma": self.firma()},
            format="json",
        )
        self.assertEqual(r.status_code, 200, r.data)
        r = self.client.post(f"/api/compras/solicitudes/{cid}/recibir-solicitud/", {}, format="json")
        self.assertEqual(r.status_code, 200, r.data)
        self.assertEqual(r.data["estado"], "CERRADO_ARCHIVADO")

    def test_05_mantenimiento_sin_compra_y_no_conformidad(self):
        self.auth("SOLICITANTE")
        r = self.client.post(
            "/api/mantenimiento/requerimientos/",
            {
                "titulo": "Mantenimiento sin compra con retorno",
                "descripcion": "Luminaria parpadea en aula 3",
                "ubicacion": "Aula 3",
                "evidencia_archivo": self.img(),
            },
            format="multipart",
        )
        self.assertEqual(r.status_code, 201, r.data)
        pk = r.data["requerimiento"]["id"]

        self.assert_visible_en_bandeja("SERVICIOS_GENERALES", "/api/mantenimiento/requerimientos/", pk)
        self.assertEqual(self.client.post(f"/api/mantenimiento/requerimientos/{pk}/validar-ticket/", {"es_valido": True}, format="json").status_code, 200)
        self.assertEqual(self.client.post(f"/api/mantenimiento/requerimientos/{pk}/clasificar-prioridad/", {"prioridad": "MEDIA", "criterio_prioridad": "Revisión eléctrica"}, format="json").status_code, 200)
        self.assertEqual(self.client.post(f"/api/mantenimiento/requerimientos/{pk}/designar-revision/", {"tecnico_id": self.usuarios["AUXILIAR_SERVICIOS_GENERALES"].id}, format="json").status_code, 200)

        self.assert_visible_en_bandeja("AUXILIAR_SERVICIOS_GENERALES", "/api/mantenimiento/requerimientos/", pk)
        self.assertEqual(
            self.client.post(
                f"/api/mantenimiento/requerimientos/{pk}/registrar-diagnostico/",
                {"diagnostico": "Balasto flojo", "plan_solucion": "Ajustar o reemplazar", "requiere_compra": False},
                format="json",
            ).status_code,
            200,
        )
        self.assertEqual(self.client.post(f"/api/mantenimiento/requerimientos/{pk}/realizar-mantenimiento/", {"trabajo_realizado": "Ajuste de balasto"}, format="json").status_code, 200)
        self.assertEqual(self.client.post(f"/api/mantenimiento/requerimientos/{pk}/pruebas-tecnicas/", {"resultado_pruebas": "Enciende normal"}, format="json").status_code, 200)
        r = self.client.post(
            f"/api/mantenimiento/requerimientos/{pk}/registrar-informe/",
            {"informe_trabajo": "Ajuste inicial", "firma": self.firma()},
            format="json",
        )
        self.assertEqual(r.status_code, 200, r.data)
        self.assertEqual(r.data["requerimiento"]["estado_codigo"], "INFORME_REGISTRADO")

        # Solicitante rechaza -> retorna a EN_MANTENIMIENTO con rework_count=1
        self.assert_visible_en_bandeja("SOLICITANTE", "/api/mantenimiento/requerimientos/?propias=1", pk)
        r = self.client.post(
            f"/api/mantenimiento/requerimientos/{pk}/verificar-funcionamiento/",
            {"problema_resuelto": False, "observaciones": "Sigue parpadeando"},
            format="json",
        )
        self.assertEqual(r.status_code, 200, r.data)
        self.assertEqual(r.data["requerimiento"]["estado_codigo"], "EN_MANTENIMIENTO")
        self.assertEqual(r.data["requerimiento"]["rework_count"], 1)

        # Auxiliar corrige definitivamente y registra nuevo informe
        self.assert_visible_en_bandeja("AUXILIAR_SERVICIOS_GENERALES", "/api/mantenimiento/requerimientos/", pk)
        self.assertEqual(self.client.post(f"/api/mantenimiento/requerimientos/{pk}/realizar-mantenimiento/", {"trabajo_realizado": "Cambio de cableado interno"}, format="json").status_code, 200)
        self.assertEqual(self.client.post(f"/api/mantenimiento/requerimientos/{pk}/pruebas-tecnicas/", {"resultado_pruebas": "Luz estable"}, format="json").status_code, 200)
        r = self.client.post(
            f"/api/mantenimiento/requerimientos/{pk}/registrar-informe/",
            {"informe_trabajo": "Reparación definitiva", "firma": self.firma()},
            format="json",
        )
        self.assertEqual(r.status_code, 200, r.data)

        # Solicitante aprueba -> Jefe -> Director -> FINALIZADO
        self.auth("SOLICITANTE")
        r = self.client.post(
            f"/api/mantenimiento/requerimientos/{pk}/verificar-funcionamiento/",
            {"problema_resuelto": True, "observaciones": "Ahora funciona perfecto"},
            format="json",
        )
        self.assertEqual(r.status_code, 200, r.data)
        self.assertEqual(r.data["requerimiento"]["estado_codigo"], "CONFORMIDAD_INFORMADA")

        self.auth("SERVICIOS_GENERALES")
        self.assertEqual(
            self.client.post(
                f"/api/mantenimiento/requerimientos/{pk}/elaborar-informe-final/",
                {"informe_final": "Cerrado tras retrabajo.", "firma": self.firma()},
                format="json",
            ).status_code,
            200,
        )

        self.auth("DIRECTOR")
        r = self.client.post(f"/api/mantenimiento/requerimientos/{pk}/recibir-informe/", {}, format="json")
        self.assertEqual(r.status_code, 200, r.data)
        self.assertEqual(r.data["requerimiento"]["estado_codigo"], "FINALIZADO")

    def test_06_soporte_no_conformidad_y_retrabajo(self):
        self.auth("SOLICITANTE")
        r = self.client.post(
            "/api/soporte/tickets/",
            {
                "titulo": "Soporte con no conformidad",
                "descripcion": "Impresora no imprime en red",
                "area": self.area.id,
                "ubicacion": "Oficina 2",
                "equipo_afectado": "IMP-02",
                "categoria": self.categoria.id,
                "evidencia_archivo": self.img(),
            },
            format="multipart",
        )
        self.assertEqual(r.status_code, 201, r.data)
        pk = r.data["ticket"]["id"]

        self.auth("JEFE_UTIC")
        self.client.post(f"/api/soporte/tickets/{pk}/validar-ticket/", {"es_valido": True}, format="json")
        self.client.post(f"/api/soporte/tickets/{pk}/clasificar-prioridad/", {"prioridad": "ALTA", "criterio_tecnico": "Revisión"}, format="json")
        self.client.post(f"/api/soporte/tickets/{pk}/designar-revision/", {"tecnico_id": self.usuarios["ESPECIALISTA"].id}, format="json")

        self.auth("ESPECIALISTA")
        self.client.post(f"/api/soporte/tickets/{pk}/iniciar-atencion/", {}, format="json")
        self.client.post(
            f"/api/soporte/tickets/{pk}/registrar-diagnostico/",
            {"diagnostico": "Cola atascada", "plan_solucion": "Limpiar spooler", "requiere_compra": False},
            format="json",
        )
        self.assertEqual(
            self.client.post(
                f"/api/soporte/tickets/{pk}/registrar-intervencion/",
                {"solucion": "Reinicio de spooler", "acciones_realizadas": "Limpieza de cola"},
                format="json",
            ).status_code,
            200,
        )
        r = self.client.post(
            f"/api/soporte/tickets/{pk}/pruebas-tecnicas/",
            {
                "resultado_pruebas": "Página de prueba impresa",
                "funciona_tecnicamente": True,
                "informe_tecnico": "Operativa",
                "firma": self.firma(),
            },
            format="json",
        )
        self.assertEqual(r.status_code, 200, r.data)
        self.assertEqual(r.data["ticket"]["estado_codigo"], "PENDIENTE_CONFORMIDAD")

        # Solicitante reporta no conformidad -> EN_EJECUCION con rework_count=1 y solucion conservada
        self.auth("SOLICITANTE")
        r = self.client.post(
            f"/api/soporte/tickets/{pk}/informar-conformidad/",
            {"conformidad": False, "observaciones": "Vuelve a fallar al enviar PDF"},
            format="json",
        )
        self.assertEqual(r.status_code, 200, r.data)
        self.assertEqual(r.data["ticket"]["estado_codigo"], "EN_EJECUCION")
        self.assertEqual(r.data["ticket"]["rework_count"], 1)
        self.assertTrue(bool(r.data["ticket"]["solucion"]))

        # Especialista re-interviene y vuelve a probar
        self.assert_visible_en_bandeja("ESPECIALISTA", "/api/soporte/tickets/", pk)
        self.assertEqual(
            self.client.post(
                f"/api/soporte/tickets/{pk}/registrar-intervencion/",
                {"solucion": "Reinstalación completa de driver", "acciones_realizadas": "Driver actualizado"},
                format="json",
            ).status_code,
            200,
        )
        r = self.client.post(
            f"/api/soporte/tickets/{pk}/pruebas-tecnicas/",
            {
                "resultado_pruebas": "Impresión de PDF exitosa",
                "funciona_tecnicamente": True,
                "informe_tecnico": "Resuelto definitivamente",
                "firma": self.firma(),
            },
            format="json",
        )
        self.assertEqual(r.status_code, 200, r.data)
        self.assertEqual(r.data["ticket"]["estado_codigo"], "PENDIENTE_CONFORMIDAD")

        self.auth("SOLICITANTE")
        r = self.client.post(
            f"/api/soporte/tickets/{pk}/informar-conformidad/",
            {"conformidad": True, "observaciones": "Ahora imprime perfecto"},
            format="json",
        )
        self.assertEqual(r.status_code, 200, r.data)
        self.assertEqual(r.data["ticket"]["estado_codigo"], "PENDIENTE_INFORME_FINAL")

        self.auth("JEFE_UTIC")
        self.assertEqual(
            self.client.post(
                f"/api/soporte/tickets/{pk}/elaborar-informe-final/",
                {"informe_final": "Cerrado tras re-intervención.", "firma": self.firma()},
                format="json",
            ).status_code,
            200,
        )

        self.auth("DIRECTOR")
        r = self.client.post(f"/api/soporte/tickets/{pk}/recibir-informe/", {}, format="json")
        self.assertEqual(r.status_code, 200, r.data)
        self.assertIsNotNone(r.data["ticket"]["proceso_finalizado_en"])

    def test_07_flujos_libres_sin_bloqueos_de_reglas(self):
        # 1. Dos tickets simultáneos al mismo especialista (sin límite R07) y componente > Bs. 100 (sin límite R01/R02/R08)
        self.auth("SOLICITANTE")
        t1 = self.client.post(
            "/api/soporte/tickets/",
            {"titulo": "Ticket simultaneo 1", "descripcion": "Falla RAM", "area": self.area.id, "ubicacion": "Lab 1", "equipo_afectado": "PC-10", "categoria": self.categoria.id, "evidencia_archivo": self.img()},
            format="multipart",
        ).data["ticket"]["id"]
        t2 = self.client.post(
            "/api/soporte/tickets/",
            {"titulo": "Ticket simultaneo 2", "descripcion": "Falla SSD", "area": self.area.id, "ubicacion": "Lab 1", "equipo_afectado": "PC-11", "categoria": self.categoria.id, "evidencia_archivo": self.img()},
            format="multipart",
        ).data["ticket"]["id"]

        self.auth("JEFE_UTIC")
        for tid in (t1, t2):
            self.assertEqual(self.client.post(f"/api/soporte/tickets/{tid}/validar-ticket/", {"es_valido": True}, format="json").status_code, 200)
            self.assertEqual(self.client.post(f"/api/soporte/tickets/{tid}/clasificar-prioridad/", {"prioridad": "MEDIA", "criterio_tecnico": "Normal"}, format="json").status_code, 200)
            r_des = self.client.post(f"/api/soporte/tickets/{tid}/designar-revision/", {"tecnico_id": self.usuarios["ESPECIALISTA"].id}, format="json")
            self.assertEqual(r_des.status_code, 200, f"designar {tid}: {r_des.data}")

        # Especialista solicita componente de Bs. 650 sin bloqueo de Bs. 100 ni 3 cotizaciones
        self.auth("ESPECIALISTA")
        self.client.post(f"/api/soporte/tickets/{t1}/iniciar-atencion/", {}, format="json")
        self.client.post(f"/api/soporte/tickets/{t1}/registrar-diagnostico/", {"diagnostico": "SSD muerto", "plan_solucion": "Reemplazar SSD", "requiere_compra": True}, format="json")
        r_req = self.client.post(
            f"/api/soporte/tickets/{t1}/solicitar-requerimiento-componente/",
            {
                "componente_requerido": "SSD NVMe 1TB",
                "cantidad_componente": 1,
                "especificaciones_tecnicas": "NVMe M.2",
                "justificacion_compra": "Disco dañado",
                "costo_estimado": "650.00",
                "cotizacion_archivo": self.pdf("ssd.pdf"),
            },
            format="multipart",
        )
        self.assertEqual(r_req.status_code, 200, r_req.data)
        self.auth("JEFE_UTIC")
        self.assertEqual(self.client.post(f"/api/soporte/tickets/{t1}/validar-viabilidad-compra/", {}, format="json").status_code, 200)
        r_ev = self.client.post(f"/api/soporte/tickets/{t1}/evaluar-viabilidad-compra/", {"viable": True, "poa": self.pdf("poa.pdf"), "pedido": self.pdf("ped.pdf")}, format="multipart")
        self.assertEqual(r_ev.status_code, 200, r_ev.data)
        cid_sop = SolicitudCompra.objects.get(codigo=r_ev.data["ticket"]["codigo_compra_vinculada"]).id
        self._ejecutar_compra_almacen_hasta_entrega(cid_sop, self.usuarios["ESPECIALISTA"].nombre_completo)

        # 2. Mantenimiento con componente de Bs. 850 (sin límite Bs. 100)
        self.auth("SOLICITANTE")
        m_id = self.client.post(
            "/api/mantenimiento/requerimientos/",
            {"titulo": "Mant bomba > 100", "descripcion": "Bomba quemada", "ubicacion": "Cisterna", "evidencia_archivo": self.img()},
            format="multipart",
        ).data["requerimiento"]["id"]
        self.auth("SERVICIOS_GENERALES")
        self.client.post(f"/api/mantenimiento/requerimientos/{m_id}/validar-ticket/", {"es_valido": True}, format="json")
        self.client.post(f"/api/mantenimiento/requerimientos/{m_id}/clasificar-prioridad/", {"prioridad": "ALTA", "criterio_prioridad": "Urgente"}, format="json")
        self.client.post(f"/api/mantenimiento/requerimientos/{m_id}/designar-revision/", {"tecnico_id": self.usuarios["AUXILIAR_SERVICIOS_GENERALES"].id}, format="json")
        self.auth("AUXILIAR_SERVICIOS_GENERALES")
        r_mreq = self.client.post(
            f"/api/mantenimiento/requerimientos/{m_id}/solicitar-requerimiento/",
            {"producto_requerido": "Bomba 1HP", "especificacion_producto": "1HP", "cantidad_requerida": 1, "costo_estimado": "850.00", "cotizacion_archivo": self.pdf("bomba.pdf")},
            format="multipart",
        )
        self.assertEqual(r_mreq.status_code, 200, r_mreq.data)
        self.auth("SERVICIOS_GENERALES")
        self.assertEqual(self.client.post(f"/api/mantenimiento/requerimientos/{m_id}/validar-viabilidad-compra/", {}, format="json").status_code, 200)
        r_mev = self.client.post(f"/api/mantenimiento/requerimientos/{m_id}/evaluar-viabilidad-compra/", {"viable": True, "poa": self.pdf("poa2.pdf"), "pedido": self.pdf("ped2.pdf")}, format="multipart")
        self.assertEqual(r_mev.status_code, 200, r_mev.data)
        cid_mant = SolicitudCompra.objects.get(codigo=r_mev.data["requerimiento"]["codigo_compra_vinculada"]).id
        self._ejecutar_compra_almacen_hasta_entrega(cid_mant, self.usuarios["AUXILIAR_SERVICIOS_GENERALES"].nombre_completo)

        # 3. Compra directa > Bs. 6200 (supera antiguo tope Bs. 5000, Bs. 500 y Bs. 300 sin 3 cotizaciones)
        self.auth("SOLICITANTE")
        r_big = self.client.post(
            "/api/compras/solicitudes/",
            {
                "titulo": "Servidor de aula",
                "descripcion": "Servidor para laboratorio",
                "area": self.area.id,
                "tipo": "BIEN",
                "cantidad": 1,
                "especificaciones": "Xeon 32GB",
                "justificacion": "Reemplazo servidor",
                "monto_estimado": "6200.00",
                "informe": self.pdf("inf.pdf"),
                "poa": self.pdf("poa3.pdf"),
                "pedido": self.pdf("ped3.pdf"),
                "proforma": self.pdf("prof3.pdf"),
            },
            format="multipart",
        )
        self.assertEqual(r_big.status_code, 201, r_big.data)
        cid_big = r_big.data["id"]
        self._ejecutar_compra_almacen_hasta_entrega(cid_big, self.usuarios["SOLICITANTE"].nombre_completo)
        self.auth("SOLICITANTE")
        self.assertEqual(self.client.post(f"/api/compras/solicitudes/{cid_big}/firmar-acta/", {"firma": self.firma()}, format="json").status_code, 200)
        r_rec = self.client.post(f"/api/compras/solicitudes/{cid_big}/recibir-solicitud/", {}, format="json")
        self.assertEqual(r_rec.status_code, 200, r_rec.data)
        self.assertEqual(r_rec.data["estado"], "CERRADO_ARCHIVADO")
