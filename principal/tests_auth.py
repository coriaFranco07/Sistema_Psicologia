import re

from django.contrib.auth import get_user_model
from django.core import mail
from django.test import TestCase
from django.urls import reverse

from apps.parametro.models import CicloVida, Estado, GradoEstudio, Ocupacion, Rama
from apps.usuario.models import Paciente, Psicologo
from datetime import date

PASSWORD = "ClaveSegura123"


class LoginPorEmailTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.activo = Estado.objects.create(dsc_estado="ACTIVO", flg_activo=True)
        cls.rama = Rama.objects.create(dsc_rama="CLINICA", flg_activo=True)
        cls.ocupacion = Ocupacion.objects.create(dsc_ocupacion="ESTUDIANTE", flg_activo=True)
        cls.grado = GradoEstudio.objects.create(dsc_grado_estudio="UNIVERSITARIO", flg_activo=True)
        cls.ciclo = CicloVida.objects.create(dsc_ciclo_vida="ADULTEZ INICIAL", flg_activo=True)
        cls.psicologo = Psicologo.objects.create(
            nombres="Laura Uno", email="laura@example.com", dni=30000001,
            cuil=20300000019, fch_nacimiento=date(1988, 6, 10), id_estado=cls.activo,
            id_rama=cls.rama, titulo="psicologos/titulos/test.pdf",
        )
        cls.user = get_user_model().objects.create_user("30000001", "laura@example.com", PASSWORD)

    def test_login_con_dni(self):
        response = self.client.post(reverse("login"), {"username": "30000001", "password": PASSWORD})
        self.assertRedirects(response, reverse("panel_psicologo"), fetch_redirect_response=False)

    def test_login_con_email_sin_importar_mayusculas(self):
        response = self.client.post(
            reverse("login"), {"username": "Laura@Example.com", "password": PASSWORD}
        )
        self.assertRedirects(response, reverse("panel_psicologo"), fetch_redirect_response=False)

    def test_email_inexistente_o_clave_incorrecta_dan_el_mismo_error(self):
        for username, password in (("nadie@example.com", PASSWORD), ("laura@example.com", "mala")):
            with self.subTest(username=username):
                response = self.client.post(reverse("login"), {"username": username, "password": password})
                self.assertEqual(response.status_code, 200)
                self.assertNotIn("_auth_user_id", self.client.session)


class RecuperarContrasenaTests(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user("30000001", "laura@example.com", PASSWORD)

    def test_pedido_envia_email_con_enlace_y_permite_cambiar_clave(self):
        response = self.client.post(reverse("password_reset"), {"email": "laura@example.com"})
        self.assertRedirects(response, reverse("password_reset_done"))
        self.assertEqual(len(mail.outbox), 1)
        self.assertIn("30000001", mail.outbox[0].body)

        enlace = re.search(r"https?://[^/]+(/restablecer-contrasena/\S+)", mail.outbox[0].body).group(1)
        response = self.client.get(enlace, follow=True)
        self.assertEqual(response.status_code, 200)
        post_url = response.redirect_chain[-1][0] if response.redirect_chain else enlace
        response = self.client.post(
            post_url, {"new_password1": "OtraClave98765", "new_password2": "OtraClave98765"}
        )
        self.assertRedirects(response, reverse("password_reset_complete"))
        self.user.refresh_from_db()
        self.assertTrue(self.user.check_password("OtraClave98765"))

    def test_email_desconocido_no_revela_nada_ni_envia_correo(self):
        response = self.client.post(reverse("password_reset"), {"email": "nadie@example.com"})
        self.assertRedirects(response, reverse("password_reset_done"))
        self.assertEqual(len(mail.outbox), 0)

    def test_login_muestra_link_de_recuperacion(self):
        response = self.client.get(reverse("login"))
        self.assertContains(response, reverse("password_reset"))
