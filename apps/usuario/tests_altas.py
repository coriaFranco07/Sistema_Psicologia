"""Alta rapida del psicologo y verificacion para aparecer en el buscador."""

from django.contrib.auth import get_user_model
from django.core import mail
from django.urls import reverse

from apps.agenda.tests import AgendaBaseTestCase
from apps.parametro.models import Estado, Provincia, Rama

from .models import Psicologo, PsicologoPaciente, PsicologoPendiente
from .tests import foto_upload, titulo_pdf_upload

CLAVE = "Clave-Segura-481"


class AltaBase(AgendaBaseTestCase):
    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        for nombre in ("PENDIENTE", "APROBADO", "RECHAZADO"):
            Estado.objects.get_or_create(dsc_estado=nombre, defaults={"flg_activo": True})
        cls.provincia = Provincia.objects.create(dsc_provincia="MENDOZA", flg_activo=True)
        cls.rama = Rama.objects.create(dsc_rama="CLINICA ADULTOS", flg_activo=True)
        cls.admin = get_user_model().objects.create_superuser("jefa", "jefa@example.com", CLAVE)

    def alta(self, **cambios):
        datos = {
            "nombres": "Nora Nueva", "email": "nora@example.com", "dni": "28999111", "matricula_nro": "M-481",
            "matricula_provincia": self.provincia.pk, "password1": CLAVE, "password2": CLAVE, "acepta_terminos": "on",
        }
        return self.client.post(reverse("usuario:psicologo_alta"), {**datos, **cambios})

    def nora(self):
        return Psicologo.objects.get(dni=28999111)

    def mandar_verificacion(self, **cambios):
        datos = {"matricula_nro": "M-481", "matricula_provincia": self.provincia.pk, "ramas": [self.rama.pk],
                 "sobre_mi": "Trabajo con adultos.", "titulo": titulo_pdf_upload()}
        datos.update({n: foto_upload(f"{n}.png") for n in ("dni_frente", "dni_dorso", "foto_identidad")})
        return self.client.post(reverse("usuario:verificacion"), {**datos, **cambios})

    def buscador(self):
        self.client.force_login(self.user_paciente)
        return self.client.get(reverse("usuario:paciente_encontrar_psicologo"))


class AltaRapidaTests(AltaBase):
    def test_entra_en_el_momento_y_trabaja_con_sus_pacientes(self):
        self.assertRedirects(self.alta(), reverse("panel_psicologo"))
        nora = self.nora()
        self.assertFalse(nora.verificado)
        self.assertTrue(nora.terminos_version)
        self.assertEqual(mail.outbox[0].to, ["nora@example.com"])
        self.assertContains(self.client.get(reverse("panel_psicologo")), "Aparecer en el buscador")
        for nombre in ("agenda:agenda", "agenda:cobros", "agenda:cuentas", "agenda:horarios", "clinica:inicio",
                       "usuario:psicologo_paciente_list", "usuario:ficha_nueva", "usuario:psicologo_oficina_list"):
            self.assertEqual(self.client.get(reverse(nombre)).status_code, 200, nombre)
        for nombre in ("psicologo_detail", "psicologo_update"):
            self.assertEqual(self.client.get(reverse(f"usuario:{nombre}", args=[nora.pk])).status_code, 200, nombre)
        self.client.post(reverse("usuario:ficha_nueva"), {"nombres": "Rosa Nueva", "contacto_telefono": "2615551234"})
        self.assertTrue(PsicologoPaciente.objects.filter(id_psicologo=nora, id_paciente__nombres="Rosa Nueva").exists())
        self.client.logout()
        self.assertTrue(self.client.login(username="28999111", password=CLAVE))

    def test_no_aparece_ni_recibe_solicitudes_hasta_verificarse(self):
        self.alta()
        self.client.logout()
        self.assertNotContains(self.buscador(), "Nora Nueva")
        nora = self.nora()
        self.assertEqual(self.client.get(reverse("usuario:psicologo_detail", args=[nora.pk])).status_code, 403)
        solicitar = reverse("usuario:paciente_solicitar_psicologo", args=[nora.pk])
        self.assertEqual(self.client.post(solicitar).status_code, 404)

    def test_datos_repetidos_o_incompletos(self):
        for cambios in (
            {"dni": str(self.psicologo.dni)}, {"dni": str(self.paciente.dni)}, {"email": self.psicologo.email},
            {"acepta_terminos": ""}, {"matricula_nro": ""}, {"password2": "otra"}, {"password1": "123", "password2": "123"},
        ):
            self.assertEqual(self.alta(**cambios).status_code, 200, cambios)
        self.assertFalse(Psicologo.objects.filter(nombres="Nora Nueva").exists())

    def test_si_ya_entro_va_a_su_panel(self):
        self.client.force_login(self.user_psicologo)
        self.assertEqual(self.client.get(reverse("usuario:psicologo_alta")).status_code, 302)


class VerificacionTests(AltaBase):
    def setUp(self):
        super().setUp()
        self.alta()

    def revisar(self, accion, **datos):
        self.client.force_login(self.admin)
        solicitud = PsicologoPendiente.objects.get(psicologo=self.nora())
        self.assertContains(
            self.client.get(reverse("usuario:psicologo_pendiente_detail", args=[solicitud.pk])), "Ya usa el sistema"
        )
        self.client.get(reverse("usuario:psicologo_pendiente_list"))
        return self.client.post(reverse(f"usuario:psicologo_pendiente_{accion}", args=[solicitud.pk]), datos)

    def test_al_aprobar_aparece_en_el_buscador(self):
        self.assertRedirects(self.mandar_verificacion(), reverse("usuario:verificacion"))
        self.assertContains(self.client.get(reverse("usuario:verificacion")), "Estamos revisando")
        self.mandar_verificacion()
        self.assertEqual(PsicologoPendiente.objects.count(), 1)
        self.revisar("confirmar")
        nora = self.nora()
        self.assertTrue(nora.verificado and nora.titulo and nora.matricula_verificada_en)
        self.assertEqual([r.id_rama for r in nora.get_ramas_activas()], [self.rama])
        self.assertIn("buscador", mail.outbox[-1].subject)
        self.assertContains(self.buscador(), "Nora Nueva")

    def test_si_se_rechaza_ve_el_motivo_sigue_trabajando_y_puede_reintentar(self):
        self.mandar_verificacion()
        self.revisar("rechazar", observacion_rechazo="La foto del DNI salió movida.")
        self.client.login(username="28999111", password=CLAVE)
        self.assertEqual(self.client.get(reverse("agenda:agenda")).status_code, 200)
        self.assertContains(self.client.get(reverse("usuario:verificacion")), "La foto del DNI salió movida.")
        self.mandar_verificacion()
        solicitud = PsicologoPendiente.objects.get()
        self.assertEqual((solicitud.estado, solicitud.observacion_rechazo), ("PENDIENTE", ""))

    def test_faltan_documentos(self):
        self.assertEqual(self.mandar_verificacion(foto_identidad="").status_code, 200)
        self.assertFalse(PsicologoPendiente.objects.exists())

    def test_los_que_ya_estaban_siguen_en_el_buscador(self):
        self.client.force_login(self.user_psicologo)
        self.assertContains(self.client.get(reverse("usuario:verificacion")), "Ya aparecés")
        self.assertContains(self.buscador(), self.psicologo.nombres)
