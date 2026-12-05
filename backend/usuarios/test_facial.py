import base64
from io import BytesIO

from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.test import TestCase
from PIL import Image, ImageDraw
from rest_framework.test import APIClient

User = get_user_model()


def _imagen_b64(dibujar_fn, seed_offset: int = 0) -> str:
    img = Image.new("RGB", (320, 240), (210 + seed_offset, 200, 195))
    draw = ImageDraw.Draw(img)
    dibujar_fn(draw, seed_offset)
    buf = BytesIO()
    img.save(buf, format="JPEG", quality=88)
    return "data:image/jpeg;base64," + base64.b64encode(buf.getvalue()).decode("ascii")


def _rostro_a(draw: ImageDraw.ImageDraw, d: int):
    draw.ellipse((95 + d, 35, 225 + d, 205), fill=(195, 155, 130), outline=(80, 50, 40), width=3)
    draw.ellipse((125 + d, 90, 148 + d, 108), fill=(40, 30, 30))
    draw.ellipse((172 + d, 90, 195 + d, 108), fill=(40, 30, 30))
    draw.polygon([(160 + d, 108), (150 + d, 145), (170 + d, 145)], fill=(170, 125, 100))
    draw.arc((135 + d, 150, 185 + d, 178), start=10, end=170, fill=(120, 50, 50), width=4)


def _rostro_b(draw: ImageDraw.ImageDraw, d: int):
    draw.rectangle((85 + d, 30, 235 + d, 210), fill=(95, 75, 65), outline=(30, 20, 15), width=5)
    draw.rectangle((110 + d, 75, 150 + d, 95), fill=(240, 240, 240))
    draw.rectangle((170 + d, 75, 210 + d, 95), fill=(240, 240, 240))
    draw.line((115 + d, 165, 205 + d, 165), fill=(240, 240, 240), width=8)


def _frames_rostro(fn):
    return [_imagen_b64(fn, i) for i in (0, 2, 4)]


class BiometriaFacialTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        call_command("cargar_permisos_sigta")
        call_command("cargar_usuarios_prueba")

    def test_flujo_completo_registro_2fa_login_y_desactivacion(self):
        user = User.objects.get(email="solicitante@emi.edu.bo")
        auth_client = APIClient()
        auth_client.force_authenticate(user=user)

        # 1. Estado inicial inactivo
        r0 = auth_client.get("/api/usuarios/face-status/")
        self.assertEqual(r0.status_code, 200)
        self.assertFalse(r0.data["face_2fa_enabled"])

        # 2. Rechaza imagen oscura o frames idénticos
        negra = _imagen_b64(lambda d, o: d.rectangle((0, 0, 320, 240), fill=(2, 2, 2)), 0)
        r_negra = auth_client.post("/api/usuarios/face-register/", {"frames": [negra, negra, negra]}, format="json")
        self.assertEqual(r_negra.status_code, 400)

        # 3. Registro exitoso con rostro A
        frames_a = _frames_rostro(_rostro_a)
        r_reg = auth_client.post("/api/usuarios/face-register/", {"frames": frames_a}, format="json")
        self.assertEqual(r_reg.status_code, 200)
        self.assertTrue(r_reg.data["face_2fa_enabled"])

        # 4. Login con contraseña dispara 2FA facial
        anon = APIClient()
        r_login = anon.post("/api/usuarios/login/", {"email": "solicitante@emi.edu.bo", "password": "Hola123*"}, format="json")
        self.assertEqual(r_login.status_code, 200)
        self.assertTrue(r_login.data["requires_2fa"])
        face_token = r_login.data["face_token"]

        # 5. Verificación 2FA falla con rostro distinto B
        r_fail = anon.post("/api/usuarios/face-verify/", {"face_token": face_token, "frames": _frames_rostro(_rostro_b)}, format="json")
        self.assertEqual(r_fail.status_code, 401)

        # 6. Verificación 2FA exitosa con rostro A
        r_ok = anon.post("/api/usuarios/face-verify/", {"face_token": face_token, "frames": frames_a}, format="json")
        self.assertEqual(r_ok.status_code, 200)
        self.assertIn("token", r_ok.data)

        # 7. Login facial directo exitoso con rostro A y fallido con B
        r_fl_fail = anon.post("/api/usuarios/face-login/", {"email": "solicitante@emi.edu.bo", "frames": _frames_rostro(_rostro_b)}, format="json")
        self.assertEqual(r_fl_fail.status_code, 401)

        r_fl_ok = anon.post("/api/usuarios/face-login/", {"email": "solicitante@emi.edu.bo", "frames": frames_a}, format="json")
        self.assertEqual(r_fl_ok.status_code, 200)
        self.assertIn("token", r_fl_ok.data)

        # 8. Desactivar 2FA facial
        r_dis = auth_client.delete("/api/usuarios/face-disable/")
        self.assertEqual(r_dis.status_code, 200)
        self.assertFalse(r_dis.data["face_2fa_enabled"])

        # 9. Tras desactivar, login vuelve a ser directo sin 2FA
        r_login2 = anon.post("/api/usuarios/login/", {"email": "solicitante@emi.edu.bo", "password": "Hola123*"}, format="json")
        self.assertEqual(r_login2.status_code, 200)
        self.assertNotIn("requires_2fa", r_login2.data)
        self.assertIn("token", r_login2.data)

    def test_actualizar_rostro_y_registro_otros_roles(self):
        # Otro rol operativo (ej. DAF) también puede registrar y actualizar una nueva cara
        daf = User.objects.get(email="daf@emi.edu.bo")
        c_daf = APIClient()
        c_daf.force_authenticate(user=daf)

        frames_a = _frames_rostro(_rostro_a)
        frames_b = _frames_rostro(_rostro_b)

        # Registrar rostro A
        r_reg1 = c_daf.post("/api/usuarios/face-register/", {"frames": frames_a}, format="json")
        self.assertEqual(r_reg1.status_code, 200)
        self.assertTrue(r_reg1.data["face_2fa_enabled"])

        # Actualizar rostro a rostro B (nueva cara)
        r_reg2 = c_daf.post("/api/usuarios/face-register/", {"frames": frames_b}, format="json")
        self.assertEqual(r_reg2.status_code, 200)
        self.assertTrue(r_reg2.data["face_2fa_enabled"])

        # Rostro anterior A ya no autentica; rostro nuevo B sí autentica
        anon = APIClient()
        self.assertEqual(
            anon.post("/api/usuarios/face-login/", {"email": "daf@emi.edu.bo", "frames": frames_a}, format="json").status_code,
            401,
        )
        r_ok = anon.post("/api/usuarios/face-login/", {"email": "daf@emi.edu.bo", "frames": frames_b}, format="json")
        self.assertEqual(r_ok.status_code, 200)
        self.assertIn("token", r_ok.data)

        # Opción skip_2fa funciona cuando el usuario elige entrar solo con contraseña
        r_skip = anon.post(
            "/api/usuarios/login/",
            {"email": "daf@emi.edu.bo", "password": "Hola123*", "skip_2fa": True},
            format="json",
        )
        self.assertEqual(r_skip.status_code, 200)
        self.assertIn("token", r_skip.data)
