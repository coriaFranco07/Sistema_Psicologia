from datetime import date, timedelta

from django.contrib.auth import get_user_model
from django.core import mail
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from apps.parametro.models import (
    CicloVida,
    Estado,
    GradoEstudio,
    Localidad,
    Ocupacion,
    Pais,
    Provincia,
    Rama,
    Sexo,
    TipoCivil,
    Zona,
)

from .forms import TERMINOS_VERSION
from .models import InvitacionPaciente, Paciente, PacientePendiente, Psicologo, PsicologoPaciente

PASSWORD = "ClaveSegura123"


class InvitacionPacienteTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        for nombre in ("ACTIVO", "INACTIVO", "PENDIENTE", "APROBADO", "RECHAZADO"):
            Estado.objects.create(dsc_estado=nombre, flg_activo=True)
        cls.activo = Estado.objects.get(dsc_estado="ACTIVO")
        cls.rama = Rama.objects.create(dsc_rama="CLINICA", flg_activo=True)
        cls.sexo = Sexo.objects.create(dsc_tipo="FEMENINO", flg_activo=True)
        cls.estado_civil = TipoCivil.objects.create(dsc_std_civil="SOLTERA", flg_activo=True)
        cls.pais = Pais.objects.create(dsc_pais="ARGENTINA", flg_activo=True)
        cls.provincia = Provincia.objects.create(dsc_provincia="CORDOBA", flg_activo=True)
        cls.localidad = Localidad.objects.create(dsc_localidad="CORDOBA", flg_activo=True)
        cls.zona = Zona.objects.create(dsc_zona="CENTRO", flg_activo=True)
        cls.ocupacion = Ocupacion.objects.create(dsc_ocupacion="ESTUDIANTE", flg_activo=True)
        cls.grado = GradoEstudio.objects.create(dsc_grado_estudio="SECUNDARIO", flg_activo=True)
        for descripcion in ("INFANCIA", "ADOLESCENCIA", "ADULTEZ INICIAL", "ADULTEZ MADURA", "VEJEZ"):
            CicloVida.objects.get_or_create(dsc_ciclo_vida=descripcion, defaults={"flg_activo": True})

        cls.psicologo = Psicologo.objects.create(
            nombres="Laura Psicologa", email="laura@example.com", dni=30000001,
            cuil=20300000019, fch_nacimiento=date(1988, 6, 10), id_estado=cls.activo,
            id_rama=cls.rama, titulo="psicologos/titulos/test.pdf",
        )
        cls.otro_psicologo = Psicologo.objects.create(
            nombres="Pedro Psicologo", email="pedro@example.com", dni=30000002,
            cuil=20300000028, fch_nacimiento=date(1985, 1, 10), id_estado=cls.activo,
            id_rama=cls.rama, titulo="psicologos/titulos/test.pdf",
        )
        User = get_user_model()
        cls.user_psicologo = User.objects.create_user("30000001", "laura@example.com", PASSWORD)
        cls.user_otro_psicologo = User.objects.create_user("30000002", "pedro@example.com", PASSWORD)

    def payload(self, **overrides):
        data = {
            "acepta_terminos": "on",
            "nombres": "Marina Paciente",
            "email": "marina@example.com",
            "dni": "40111222",
            "cuil": "20401112229",
            "fch_nacimiento": date(1995, 3, 20).isoformat(),
            "id_ocupacion": self.ocupacion.pk,
            "id_grado_estudio": self.grado.pk,
            "sobre_mi": "Quiero empezar terapia.",
            "telefono": "3515551234",
            "domicilio": "San Martin 123",
            "id_sexo": self.sexo.pk,
            "id_std_civil": self.estado_civil.pk,
            "id_pais": self.pais.pk,
            "id_provincia": self.provincia.pk,
            "id_localidad": self.localidad.pk,
            "id_zona": self.zona.pk,
            "password1": PASSWORD,
            "password2": PASSWORD,
        }
        data.update(overrides)
        return data

    # --- Psicologo genera invitaciones -----------------------------------

    def test_psicologo_crea_invitacion_y_ve_el_link(self):
        self.client.force_login(self.user_psicologo)
        response = self.client.post(reverse("usuario:psicologo_invitaciones"), {"email": ""})
        invitacion = InvitacionPaciente.objects.get(id_psicologo=self.psicologo)
        self.assertRedirects(
            response, f"{reverse('usuario:psicologo_invitaciones')}?nueva={invitacion.pk}"
        )
        pagina = self.client.get(response["Location"])
        self.assertContains(pagina, reverse("usuario:invitacion_registro", args=[invitacion.token]))
        self.assertContains(pagina, "wa.me")

    def test_si_se_indica_email_se_envia_la_invitacion(self):
        self.client.force_login(self.user_psicologo)
        self.client.post(reverse("usuario:psicologo_invitaciones"), {"email": "nuevo@example.com"})
        self.assertEqual(len(mail.outbox), 1)
        self.assertEqual(mail.outbox[0].to, ["nuevo@example.com"])
        token = InvitacionPaciente.objects.get().token
        self.assertIn(token, mail.outbox[0].body + str(mail.outbox[0].alternatives))

    def test_solo_psicologos_pueden_invitar(self):
        user_paciente = get_user_model().objects.create_user("40000001", "p@example.com", PASSWORD)
        for user in (user_paciente,):
            self.client.force_login(user)
            self.assertEqual(self.client.get(reverse("usuario:psicologo_invitaciones")).status_code, 403)
            self.assertEqual(self.client.post(reverse("usuario:psicologo_invitaciones"), {}).status_code, 403)
        self.client.logout()
        self.assertEqual(self.client.get(reverse("usuario:psicologo_invitaciones")).status_code, 302)

    def test_psicologo_solo_revoca_sus_propias_invitaciones(self):
        invitacion = InvitacionPaciente.crear(psicologo=self.psicologo)
        self.client.force_login(self.user_otro_psicologo)
        response = self.client.post(reverse("usuario:psicologo_invitacion_revocar", args=[invitacion.pk]))
        self.assertEqual(response.status_code, 404)
        invitacion.refresh_from_db()
        self.assertFalse(invitacion.revocada)

        self.client.force_login(self.user_psicologo)
        self.client.post(reverse("usuario:psicologo_invitacion_revocar", args=[invitacion.pk]))
        invitacion.refresh_from_db()
        self.assertTrue(invitacion.revocada)

    # --- Paciente se registra con el link --------------------------------

    def test_registro_con_link_da_de_alta_vincula_y_loguea_sin_aprobacion_admin(self):
        invitacion = InvitacionPaciente.crear(psicologo=self.psicologo)
        url = reverse("usuario:invitacion_registro", args=[invitacion.token])

        pagina = self.client.get(url)
        self.assertEqual(pagina.status_code, 200)
        self.assertContains(pagina, "Laura Psicologa te invitó")

        response = self.client.post(url, self.payload())
        self.assertRedirects(response, reverse("panel_paciente"), fetch_redirect_response=False)

        paciente = Paciente.objects.get(dni=40111222)
        self.assertEqual(paciente.id_estado, self.activo)
        self.assertTrue(
            PsicologoPaciente.objects.filter(
                id_psicologo=self.psicologo, id_paciente=paciente, id_estado=self.activo
            ).exists()
        )
        invitacion.refresh_from_db()
        self.assertIsNotNone(invitacion.fch_uso)
        self.assertEqual(invitacion.paciente, paciente)
        # Quedo logueado con su cuenta nueva.
        self.assertEqual(self.client.session["_auth_user_id"], str(get_user_model().objects.get(username="40111222").pk))

    def test_sin_aceptar_los_terminos_no_se_registra(self):
        invitacion = InvitacionPaciente.crear(psicologo=self.psicologo)
        url = reverse("usuario:invitacion_registro", args=[invitacion.token])
        self.client.post(url, self.payload(acepta_terminos=""))
        self.assertFalse(Paciente.objects.exists())
        self.client.post(url, self.payload())
        self.assertTrue(Paciente.objects.exists())
        self.assertEqual(PacientePendiente.objects.get().terminos_version, TERMINOS_VERSION)

    def test_el_link_se_puede_usar_una_sola_vez(self):
        invitacion = InvitacionPaciente.crear(psicologo=self.psicologo)
        url = reverse("usuario:invitacion_registro", args=[invitacion.token])
        self.client.post(url, self.payload())
        self.client.logout()

        response = self.client.post(url, self.payload(nombres="Otra", email="otra@example.com", dni="40999888", cuil="20409998889"))
        self.assertEqual(response.status_code, 410)
        self.assertFalse(Paciente.objects.filter(dni=40999888).exists())

    def test_links_vencidos_revocados_o_inexistentes_no_funcionan(self):
        vencida = InvitacionPaciente.crear(psicologo=self.psicologo)
        InvitacionPaciente.objects.filter(pk=vencida.pk).update(fch_expira=timezone.now() - timedelta(minutes=1))
        revocada = InvitacionPaciente.crear(psicologo=self.psicologo)
        InvitacionPaciente.objects.filter(pk=revocada.pk).update(revocada=True)

        for token in (vencida.token, revocada.token, "token-que-no-existe"):
            with self.subTest(token=token[:8]):
                url = reverse("usuario:invitacion_registro", args=[token])
                self.assertEqual(self.client.get(url).status_code, 410)
                self.assertEqual(self.client.post(url, self.payload()).status_code, 410)
        self.assertFalse(Paciente.objects.exists())

    def test_invitacion_de_psicologo_inactivo_no_funciona(self):
        invitacion = InvitacionPaciente.crear(psicologo=self.psicologo)
        Psicologo.objects.filter(pk=self.psicologo.pk).update(
            id_estado=Estado.objects.get(dsc_estado="INACTIVO")
        )
        url = reverse("usuario:invitacion_registro", args=[invitacion.token])
        self.assertEqual(self.client.get(url).status_code, 410)

    def test_datos_invalidos_no_consumen_la_invitacion(self):
        invitacion = InvitacionPaciente.crear(psicologo=self.psicologo)
        url = reverse("usuario:invitacion_registro", args=[invitacion.token])
        response = self.client.post(url, self.payload(password2="distinta"))
        self.assertEqual(response.status_code, 200)
        invitacion.refresh_from_db()
        self.assertIsNone(invitacion.fch_uso)
        self.assertFalse(Paciente.objects.exists())

    def test_el_email_de_la_invitacion_precarga_el_formulario(self):
        invitacion = InvitacionPaciente.crear(psicologo=self.psicologo, email_destino="precargado@example.com")
        pagina = self.client.get(reverse("usuario:invitacion_registro", args=[invitacion.token]))
        self.assertContains(pagina, "precargado@example.com")
