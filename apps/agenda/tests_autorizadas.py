from datetime import timedelta

from django.core import mail
from django.urls import reverse
from django.utils import timezone

from apps.usuario.models import PsicologoPaciente

from . import services
from .models import Turno
from .tests import AgendaBaseTestCase

AVISO = "Sesiones autorizadas por terminarse"


class PocasSesionesTests(AgendaBaseTestCase):
    def setUp(self):
        super().setUp()
        self.hoy = timezone.localdate()
        self.cobertura(autorizadas=4, desde=self.hoy - timedelta(days=60))
        self.client.force_login(self.user_psicologo)

    def cobertura(self, autorizadas, desde, modalidad=PsicologoPaciente.MODALIDAD_OBRA_SOCIAL):
        self.vinculo.modalidad_pago, self.vinculo.obra_social = modalidad, self.osde
        self.vinculo.sesiones_autorizadas, self.vinculo.sesiones_desde = autorizadas, desde
        self.vinculo.save()

    def turno(self, dias, estado="CONFIRMADO"):
        inicio = timezone.now() + timedelta(days=dias)
        return Turno.objects.create(
            psicologo=self.psicologo, paciente=self.paciente, inicio=inicio, fin=inicio + timedelta(minutes=50), estado=estado
        )

    def realizar(self, dias):
        with self.captureOnCommitCallbacks(execute=True):
            services.marcar_asistencia(self.turno(dias), estado="REALIZADO")

    def agenda(self):
        return self.client.get(reverse("agenda:agenda"))

    def test_avisa_en_la_agenda_y_por_mail(self):
        self.realizar(-30)
        self.assertNotContains(self.agenda(), AVISO)
        self.assertEqual(mail.outbox, [])
        self.realizar(-23)
        self.turno(3)
        respuesta = self.agenda()
        self.assertContains(respuesta, AVISO)
        self.assertContains(respuesta, "Quedan 2")
        self.assertContains(respuesta, "tiene 1 turno por delante")
        self.assertEqual([(m.subject, m.to) for m in mail.outbox], [("Quedan 2 sesiones autorizadas", [self.psicologo.email])])
        self.realizar(-16)
        self.assertContains(self.agenda(), "Queda 1")
        self.assertEqual(len(mail.outbox), 1)
        self.realizar(-9)
        self.assertContains(self.agenda(), "No le quedan")
        self.assertEqual(mail.outbox[-1].subject, "Se terminaron las sesiones autorizadas")

    def test_con_una_autorizacion_nueva_deja_de_avisar(self):
        for dias in (-30, -23, -16):
            self.turno(dias, estado="REALIZADO")
        self.assertContains(self.agenda(), AVISO)
        self.cobertura(autorizadas=4, desde=self.hoy)
        self.assertNotContains(self.agenda(), AVISO)

    def test_una_sesion_de_antes_del_periodo_no_avisa(self):
        self.cobertura(autorizadas=2, desde=self.hoy - timedelta(days=5))
        self.realizar(-30)
        self.assertEqual(mail.outbox, [])

    def test_solo_obra_social_con_cantidad_y_vinculo_propio(self):
        self.cobertura(autorizadas=1, desde=self.hoy, modalidad=PsicologoPaciente.MODALIDAD_PARTICULAR)
        self.assertNotContains(self.agenda(), AVISO)
        self.cobertura(autorizadas=None, desde=self.hoy)
        self.assertNotContains(self.agenda(), AVISO)
        self.cobertura(autorizadas=1, desde=self.hoy)
        self.assertContains(self.agenda(), AVISO)
        self.client.force_login(self.user_otro_psicologo)
        self.assertNotContains(self.agenda(), AVISO)
