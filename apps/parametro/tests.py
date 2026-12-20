from django.core.management import call_command
from django.test import TestCase

from .models import Estado


class SeedEstadosTests(TestCase):
    def test_crea_estados_base_y_es_idempotente(self):
        call_command("seed_estados", verbosity=0)
        call_command("seed_estados", verbosity=0)

        descripciones = set(Estado.objects.values_list("dsc_estado", flat=True))
        self.assertEqual(
            descripciones,
            {"ACTIVO", "INACTIVO", "PENDIENTE", "APROBADO", "RECHAZADO"},
        )
        self.assertEqual(Estado.objects.count(), 5)

    def test_reactiva_estado_inactivo_sin_duplicarlo(self):
        Estado.objects.create(dsc_estado="ACTIVO", flg_activo=False)
        call_command("seed_estados", verbosity=0)

        self.assertEqual(Estado.objects.filter(dsc_estado="ACTIVO").count(), 1)
        self.assertTrue(Estado.objects.get(dsc_estado="ACTIVO").flg_activo)
