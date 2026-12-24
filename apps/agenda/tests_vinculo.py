from django.core import mail
from django.urls import reverse

from apps.parametro.models import Estado

from . import services
from .models import Turno
from .tests import AgendaBaseTestCase


class CancelarVinculoTests(AgendaBaseTestCase):
    def test_cancelar_el_vinculo_cancela_los_turnos_futuros(self):
        Estado.objects.get_or_create(dsc_estado="INACTIVO", defaults={"flg_activo": True})
        turno = services.reservar_turno(
            psicologo=self.psicologo, paciente=self.paciente, inicio=self.lunes_9, reservado_por=Turno.POR_PSICOLOGO
        )
        vinculo = services.vinculo_activo(self.psicologo, self.paciente)
        mail.outbox.clear()
        self.client.force_login(self.user_psicologo)
        self.client.post(reverse("usuario:psicologo_paciente_deactivate", args=[vinculo.pk]))
        turno.refresh_from_db()
        self.assertEqual(turno.estado, Turno.ESTADO_CANCELADO)
        self.assertIn(self.paciente.email, [destino for m in mail.outbox for destino in m.to])
