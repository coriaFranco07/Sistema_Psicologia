from datetime import date

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from apps.agenda.tests import AgendaBaseTestCase
from apps.parametro.models import Provincia

from .models import Paciente, Psicologo


class ContactosTests(AgendaBaseTestCase):
    def test_carga_el_paciente_o_su_psicologo(self):
        url = reverse("usuario:paciente_contacto_update", args=[self.paciente.pk])
        datos = {
            "emergencia_nombre": "Ana Hermana", "emergencia_relacion": "Hermana", "emergencia_telefono": "2615551234",
            "responsable_nombre": "", "responsable_dni": "", "responsable_relacion": "", "responsable_telefono": "",
        }
        for usuario in (self.user_otro_paciente, self.user_otro_psicologo):
            self.client.force_login(usuario)
            self.assertIn(self.client.post(url, datos).status_code, (302, 403, 404))
            self.paciente.refresh_from_db()
            self.assertEqual(self.paciente.emergencia_nombre, "")
        for usuario in (self.user_paciente, self.user_psicologo):
            Paciente.objects.filter(pk=self.paciente.pk).update(emergencia_nombre="")
            self.client.force_login(usuario)
            self.assertEqual(self.client.get(url).status_code, 200)
            self.assertEqual(self.client.post(url, datos).status_code, 302)
            self.paciente.refresh_from_db()
            self.assertEqual(self.paciente.emergencia_nombre, "Ana Hermana")

    def test_menor_sin_responsable_queda_incompleto(self):
        self.paciente.fch_nacimiento = date(timezone.localdate().year - 10, 1, 1)
        self.paciente.emergencia_nombre, self.paciente.emergencia_telefono = "Ana", "2615551234"
        self.assertTrue(self.paciente.es_menor)
        self.assertTrue(self.paciente.contacto_incompleto)


class MatriculaTests(AgendaBaseTestCase):
    def test_solo_el_administrador_la_marca_verificada(self):
        provincia = Provincia.objects.create(dsc_provincia="PROVINCIA TEST", flg_activo=True)
        Psicologo.objects.filter(pk=self.psicologo.pk).update(matricula_nro="1234", matricula_provincia=provincia)
        url = reverse("usuario:psicologo_verificar_matricula", args=[self.psicologo.pk])
        self.client.force_login(self.user_psicologo)
        self.client.post(url)
        self.psicologo.refresh_from_db()
        self.assertIsNone(self.psicologo.matricula_verificada_en)
        self.client.force_login(get_user_model().objects.create_superuser("admin", "a@example.com", "x"))
        self.client.post(url)
        self.psicologo.refresh_from_db()
        self.assertIsNotNone(self.psicologo.matricula_verificada_en)
        self.assertIn("1234", self.psicologo.matricula_texto)


class VolverDelPerfilTests(AgendaBaseTestCase):
    def test_al_editar_su_perfil_no_vuelve_a_la_lista_del_administrador(self):
        for usuario, tipo, perfil in (
            (self.user_psicologo, "psicologo", self.psicologo),
            (self.user_paciente, "paciente", self.paciente),
        ):
            self.client.force_login(usuario)
            response = self.client.get(reverse(f"usuario:{tipo}_update", args=[perfil.pk]))
            self.assertEqual(response.context["cancel_url"], reverse(f"usuario:{tipo}_detail", args=[perfil.pk]))


class LegalesTests(TestCase):
    def test_terminos_y_privacidad_son_publicos(self):
        for nombre in ("terminos", "privacidad"):
            self.assertEqual(self.client.get(reverse(nombre)).status_code, 200)
        self.assertContains(self.client.get("/", follow=True), reverse("privacidad"))
