import shutil
import tempfile
from datetime import date
from pathlib import Path

from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings

from apps.parametro.models import Estado, Rama
from apps.usuario.models import Psicologo

TMP_MEDIA = tempfile.mkdtemp(prefix="media-test-")


@override_settings(MEDIA_ROOT=TMP_MEDIA, MEDIA_X_ACCEL_PREFIX="")
class MediaProtegidaTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        for carpeta, nombre, contenido in (
            ("psicologos/titulos", "titulo.pdf", b"%PDF-1.4 titulo"),
            ("personas/fotos", "foto.png", b"PNG"),
        ):
            Path(TMP_MEDIA, carpeta).mkdir(parents=True, exist_ok=True)
            Path(TMP_MEDIA, carpeta, nombre).write_bytes(contenido)
        activo = Estado.objects.create(dsc_estado="ACTIVO", flg_activo=True)
        rama = Rama.objects.create(dsc_rama="CLINICA", flg_activo=True)
        Psicologo.objects.create(
            nombres="Laura", email="laura@example.com", dni=30000001, fch_nacimiento=date(1988, 1, 1),
            id_estado=activo, id_rama=rama, titulo="psicologos/titulos/titulo.pdf",
        )
        User = get_user_model()
        cls.duena = User.objects.create_user("30000001", "laura@example.com", "x")
        cls.otro = User.objects.create_user("40000001", "otro@example.com", "x")
        cls.staff = User.objects.create_user("admin", "admin@example.com", "x", is_staff=True)

    @classmethod
    def tearDownClass(cls):
        super().tearDownClass()
        shutil.rmtree(TMP_MEDIA, ignore_errors=True)

    def test_anonimo_va_al_login(self):
        response = self.client.get("/media/personas/fotos/foto.png")
        self.assertEqual(response.status_code, 302)
        self.assertIn("/login/", response["Location"])

    def test_titulo_solo_para_la_duena_y_el_staff(self):
        url = "/media/psicologos/titulos/titulo.pdf"
        self.client.force_login(self.otro)
        self.assertEqual(self.client.get(url).status_code, 404)
        self.client.force_login(self.duena)
        self.assertEqual(self.client.get(url).status_code, 200)
        self.client.force_login(self.staff)
        self.assertEqual(self.client.get(url).status_code, 200)

    def test_foto_para_cualquier_logueado(self):
        self.client.force_login(self.otro)
        self.assertEqual(self.client.get("/media/personas/fotos/foto.png").status_code, 200)

    def test_no_permite_salir_de_la_carpeta(self):
        self.client.force_login(self.staff)
        self.assertEqual(self.client.get("/media/../manage.py").status_code, 404)

    @override_settings(MEDIA_X_ACCEL_PREFIX="/protected-media/")
    def test_en_produccion_delega_en_nginx(self):
        self.client.force_login(self.duena)
        response = self.client.get("/media/psicologos/titulos/titulo.pdf")
        self.assertEqual(response["X-Accel-Redirect"], "/protected-media/psicologos/titulos/titulo.pdf")
