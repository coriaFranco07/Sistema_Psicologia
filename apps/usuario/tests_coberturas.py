from datetime import date
from decimal import Decimal

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse

from apps.parametro.models import CicloVida, Estado, GradoEstudio, ObraSocial, Ocupacion, Rama

from .models import Paciente, Psicologo, PsicologoPaciente

PASSWORD = "ClaveSegura123"


class CoberturasTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.activo = Estado.objects.create(dsc_estado="ACTIVO", flg_activo=True)
        rama = Rama.objects.create(dsc_rama="CLINICA", flg_activo=True)
        cls.osde = ObraSocial.objects.get_or_create(dsc_obra_social="OSDE")[0]
        cls.ioma = ObraSocial.objects.get_or_create(dsc_obra_social="IOMA")[0]
        cls.laura = Psicologo.objects.create(
            nombres="Laura Uno", email="laura@example.com", dni=30000001, cuil=20300000019,
            fch_nacimiento=date(1988, 6, 10), id_estado=cls.activo, id_rama=rama,
            titulo="psicologos/titulos/test.pdf",
        )
        cls.pedro = Psicologo.objects.create(
            nombres="Pedro Dos", email="pedro@example.com", dni=30000002, cuil=20300000028,
            fch_nacimiento=date(1985, 1, 10), id_estado=cls.activo, id_rama=rama,
            titulo="psicologos/titulos/test.pdf",
        )
        cls.laura.obras_sociales.add(cls.osde)
        ocupacion = Ocupacion.objects.create(dsc_ocupacion="ESTUDIANTE", flg_activo=True)
        grado = GradoEstudio.objects.create(dsc_grado_estudio="SECUNDARIO", flg_activo=True)
        ciclo = CicloVida.objects.create(dsc_ciclo_vida="ADULTEZ INICIAL", flg_activo=True)
        cls.paciente = Paciente.objects.create(
            nombres="Marina Paciente", email="marina@example.com", dni=40000001, cuil=20400000019,
            fch_nacimiento=date(1995, 3, 20), id_estado=cls.activo, id_ocupacion=ocupacion,
            id_ciclo_vida=ciclo, id_grado_estudio=grado,
        )
        cls.vinculo = PsicologoPaciente.objects.create(id_psicologo=cls.laura, id_paciente=cls.paciente, id_estado=cls.activo)
        User = get_user_model()
        cls.user_laura = User.objects.create_user("30000001", "laura@example.com", PASSWORD)
        cls.user_pedro = User.objects.create_user("30000002", "pedro@example.com", PASSWORD)
        cls.user_paciente = User.objects.create_user("40000001", "marina@example.com", PASSWORD)

    def test_catalogo_de_obras_sociales_cargado(self):
        self.assertTrue(ObraSocial.objects.filter(dsc_obra_social="SWISS MEDICAL").exists())

    def test_psicologo_carga_sus_coberturas(self):
        self.client.force_login(self.user_laura)
        url = reverse("usuario:psicologo_cobertura_update", args=[self.laura.pk])
        response = self.client.post(url, {"atiende_particular": "on", "acepta_reintegro": "on", "obras_sociales": [self.ioma.pk]})
        self.assertRedirects(response, reverse("usuario:psicologo_cobertura_update", args=[self.laura.pk]), fetch_redirect_response=False)
        self.laura.refresh_from_db()
        self.assertTrue(self.laura.acepta_reintegro)
        self.assertEqual(list(self.laura.obras_sociales.all()), [self.ioma])

    def test_tiene_que_elegir_al_menos_una_forma_de_atencion(self):
        self.client.force_login(self.user_laura)
        url = reverse("usuario:psicologo_cobertura_update", args=[self.laura.pk])
        response = self.client.post(url, {})
        self.assertContains(response, "Elegí al menos una forma de atención")

    def test_otro_psicologo_no_edita_coberturas_ajenas(self):
        self.client.force_login(self.user_pedro)
        url = reverse("usuario:psicologo_cobertura_update", args=[self.laura.pk])
        self.assertEqual(self.client.get(url).status_code, 403)

    def test_paciente_filtra_por_obra_social(self):
        self.client.force_login(self.user_paciente)
        url = reverse("usuario:paciente_encontrar_psicologo")
        nombres = [p.nombres for p in self.client.get(url, {"cobertura": self.osde.pk}).context["psicologos"]]
        self.assertEqual(nombres, ["Laura Uno"])
        nombres = [p.nombres for p in self.client.get(url, {"cobertura": self.ioma.pk}).context["psicologos"]]
        self.assertEqual(nombres, [])

    def test_cobertura_del_paciente_obra_social_requiere_cual(self):
        self.client.force_login(self.user_laura)
        url = reverse("usuario:vinculo_cobertura_update", args=[self.vinculo.pk])
        response = self.client.post(url, {"modalidad_pago": "OBRA_SOCIAL"})
        self.assertContains(response, "Indicá la obra social del paciente.")
        response = self.client.post(
            url,
            {"modalidad_pago": "OBRA_SOCIAL", "obra_social": self.osde.pk, "nro_afiliado": "618", "coseguro": "3500", "sesiones_autorizadas": "20"},
        )
        self.assertRedirects(response, reverse("usuario:psicologo_paciente_list"), fetch_redirect_response=False)
        self.vinculo.refresh_from_db()
        self.assertEqual(self.vinculo.obra_social, self.osde)
        self.assertEqual(self.vinculo.coseguro, Decimal("3500"))
        self.assertEqual(self.vinculo.sesiones_autorizadas, 20)

    def test_el_paciente_solo_ofrece_las_obras_sociales_del_psicologo(self):
        self.client.force_login(self.user_laura)
        url = reverse("usuario:vinculo_cobertura_update", args=[self.vinculo.pk])

        def opciones():
            return list(self.client.get(url).context["form"].fields["obra_social"].queryset)

        self.assertEqual(opciones(), [self.osde])
        datos = {"modalidad_pago": "OBRA_SOCIAL", "obra_social": self.ioma.pk}
        self.assertEqual(self.client.post(url, datos).status_code, 200)

        # La que ya tenia guardada se conserva aunque el psicologo deje de atenderla.
        self.vinculo.obra_social = self.ioma
        self.vinculo.save()
        self.assertEqual(opciones(), [self.ioma, self.osde])

        self.vinculo.obra_social = None
        self.vinculo.save()
        self.laura.obras_sociales.clear()
        self.assertContains(self.client.get(url), "Todavía no cargaste obras sociales")

    def test_si_pasa_a_particular_se_limpian_los_datos_de_obra_social(self):
        self.vinculo.modalidad_pago = PsicologoPaciente.MODALIDAD_OBRA_SOCIAL
        self.vinculo.obra_social = self.osde
        self.vinculo.nro_afiliado = "618"
        self.vinculo.save()
        self.client.force_login(self.user_laura)
        url = reverse("usuario:vinculo_cobertura_update", args=[self.vinculo.pk])
        self.client.post(url, {"modalidad_pago": "PARTICULAR", "obra_social": self.osde.pk, "nro_afiliado": "618"})
        self.vinculo.refresh_from_db()
        self.assertEqual(self.vinculo.modalidad_pago, "PARTICULAR")
        self.assertIsNone(self.vinculo.obra_social)
        self.assertEqual(self.vinculo.nro_afiliado, "")

    def test_otro_psicologo_no_ve_la_cobertura_del_paciente(self):
        self.client.force_login(self.user_pedro)
        url = reverse("usuario:vinculo_cobertura_update", args=[self.vinculo.pk])
        self.assertEqual(self.client.get(url).status_code, 404)

    def test_el_psicologo_ve_precio_y_obras_sociales_en_su_perfil(self):
        self.client.force_login(self.user_laura)
        response = self.client.get(reverse("usuario:psicologo_mi_perfil"), follow=True)
        self.assertContains(response, reverse("agenda:cobros"))
        self.assertContains(response, "Precio y cobertura")
        self.assertContains(
            self.client.get(reverse("agenda:cobros")),
            reverse("usuario:psicologo_cobertura_update", args=[self.laura.pk]),
        )

    def test_el_psicologo_elige_si_atiende_parejas_y_el_paciente_lo_filtra(self):
        usuario, _ = get_user_model().objects.get_or_create(username=str(self.laura.dni))
        self.client.force_login(usuario)
        url = reverse("usuario:psicologo_sobre_mi_update", args=[self.laura.pk])
        self.assertContains(self.client.get(url), "Atiendo parejas")
        self.client.post(url, {"sobre_mi": "Hola", "atiende_parejas": "on"})
        self.laura.refresh_from_db()
        self.assertEqual(self.laura.atiende_a, "Personas y parejas")

        paciente, _ = get_user_model().objects.get_or_create(username=str(self.paciente.dni))
        self.client.force_login(paciente)
        buscador = reverse("usuario:paciente_encontrar_psicologo")
        todos = self.client.get(buscador)
        self.assertContains(todos, "Pedro Dos")
        self.assertContains(todos, "Atiende personas y parejas", count=1)
        parejas = self.client.get(buscador, {"para": "pareja"})
        self.assertContains(parejas, "Laura Uno")
        self.assertNotContains(parejas, "Pedro Dos")
        self.assertNotContains(self.client.get(buscador, {"para": "familia"}), "Laura Uno")
        self.assertContains(self.client.get(reverse("usuario:psicologo_detail", args=[self.laura.pk])), "Personas y parejas")
