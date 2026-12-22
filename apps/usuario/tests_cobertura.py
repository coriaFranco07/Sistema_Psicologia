from datetime import date

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse

from apps.parametro.models import CicloVida, Estado, GradoEstudio, ObraSocial, Ocupacion, Rama

from .models import Paciente, Psicologo

PASSWORD = "ClaveSegura123"


class CoberturaTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.activo = Estado.objects.create(dsc_estado="ACTIVO", flg_activo=True)
        rama = Rama.objects.create(dsc_rama="CLINICA", flg_activo=True)
        cls.osde = ObraSocial.objects.create(dsc_obra_social="OSDE")
        cls.ioma = ObraSocial.objects.create(dsc_obra_social="IOMA")
        cls.psi_osde = Psicologo.objects.create(
            nombres="Laura Osde", email="laura@example.com", dni=30000001, cuil=20300000019,
            fch_nacimiento=date(1988, 6, 10), id_estado=cls.activo, id_rama=rama,
            titulo="psicologos/titulos/test.pdf", acepta_reintegro=True,
        )
        cls.psi_osde.coberturas.add(cls.osde)
        cls.psi_part = Psicologo.objects.create(
            nombres="Pedro Particular", email="pedro@example.com", dni=30000002, cuil=20300000028,
            fch_nacimiento=date(1985, 1, 10), id_estado=cls.activo, id_rama=rama,
            titulo="psicologos/titulos/test.pdf",
        )
        ocupacion = Ocupacion.objects.create(dsc_ocupacion="ESTUDIANTE", flg_activo=True)
        grado = GradoEstudio.objects.create(dsc_grado_estudio="SECUNDARIO", flg_activo=True)
        ciclo = CicloVida.objects.create(dsc_ciclo_vida="ADULTEZ INICIAL", flg_activo=True)
        datos = dict(
            fch_nacimiento=date(1995, 3, 20), id_estado=cls.activo, id_ocupacion=ocupacion,
            id_ciclo_vida=ciclo, id_grado_estudio=grado,
        )
        cls.paciente = Paciente.objects.create(
            nombres="Marina", email="marina@example.com", dni=40000001, cuil=20400000019, **datos
        )
        cls.otro_paciente = Paciente.objects.create(
            nombres="Otro", email="otro@example.com", dni=40000002, cuil=20400000028, **datos
        )
        User = get_user_model()
        cls.u_paciente = User.objects.create_user("40000001", "marina@example.com", PASSWORD)
        cls.u_otro = User.objects.create_user("40000002", "otro@example.com", PASSWORD)
        cls.u_psi = User.objects.create_user("30000002", "pedro@example.com", PASSWORD)
        cls.u_psi_osde = User.objects.create_user("30000001", "laura@example.com", PASSWORD)

    def test_psicologo_guarda_coberturas_y_reintegro(self):
        self.client.force_login(self.u_psi)
        url = reverse("usuario:psicologo_atencion_update", args=[self.psi_part.pk])
        response = self.client.post(url, {
            "valor_sesion_base": "", "horario_respuesta": "",
            "coberturas": [self.ioma.pk], "acepta_reintegro": "on",
        })
        self.assertEqual(response.status_code, 302)
        self.psi_part.refresh_from_db()
        self.assertEqual(list(self.psi_part.coberturas.all()), [self.ioma])
        self.assertTrue(self.psi_part.acepta_reintegro)

    def test_paciente_ve_las_coberturas_en_el_perfil(self):
        self.client.force_login(self.u_paciente)
        response = self.client.get(reverse("usuario:psicologo_detail", args=[self.psi_osde.pk]))
        self.assertContains(response, "OSDE")
        self.assertContains(response, "comprobante para reintegro")
        response = self.client.get(reverse("usuario:psicologo_detail", args=[self.psi_part.pk]))
        self.assertContains(response, "Atiende de forma particular")

    def test_buscador_filtra_por_obra_social_y_reintegro(self):
        self.client.force_login(self.u_paciente)
        url = reverse("usuario:paciente_encontrar_psicologo")
        nombres = lambda r: {p.nombres for p in r.context["psicologos"]}
        self.assertEqual(nombres(self.client.get(url)), {"Laura Osde", "Pedro Particular"})
        self.assertEqual(nombres(self.client.get(url, {"obra_social": self.osde.pk})), {"Laura Osde"})
        self.assertEqual(nombres(self.client.get(url, {"obra_social": self.ioma.pk})), set())
        self.assertEqual(nombres(self.client.get(url, {"reintegro": "1"})), {"Laura Osde"})

    def test_paciente_edita_su_cobertura(self):
        self.client.force_login(self.u_paciente)
        url = reverse("usuario:paciente_cobertura_update", args=[self.paciente.pk])
        self.assertEqual(self.client.get(url).status_code, 200)
        response = self.client.post(url, {
            "modalidad_pago": "OBRA_SOCIAL", "id_obra_social": self.osde.pk,
            "nro_afiliado": "123456", "plan_cobertura": "210", "coseguro": "1500",
        })
        self.assertEqual(response.status_code, 302)
        self.paciente.refresh_from_db()
        self.assertEqual(self.paciente.id_obra_social, self.osde)
        self.assertEqual(self.paciente.nro_afiliado, "123456")

    def test_con_obra_social_hay_que_elegirla(self):
        self.client.force_login(self.u_paciente)
        url = reverse("usuario:paciente_cobertura_update", args=[self.paciente.pk])
        response = self.client.post(url, {"modalidad_pago": "REINTEGRO"})
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Elegi tu obra social o prepaga.")

    def test_particular_limpia_los_datos_de_cobertura(self):
        Paciente.objects.filter(pk=self.paciente.pk).update(
            modalidad_pago="OBRA_SOCIAL", id_obra_social=self.osde, nro_afiliado="999"
        )
        self.client.force_login(self.u_paciente)
        url = reverse("usuario:paciente_cobertura_update", args=[self.paciente.pk])
        self.client.post(url, {"modalidad_pago": "PARTICULAR", "id_obra_social": self.osde.pk, "nro_afiliado": "999"})
        self.paciente.refresh_from_db()
        self.assertIsNone(self.paciente.id_obra_social)
        self.assertEqual(self.paciente.nro_afiliado, "")

    def test_nadie_mas_edita_la_cobertura_de_un_paciente(self):
        url = reverse("usuario:paciente_cobertura_update", args=[self.paciente.pk])
        for user in (self.u_otro, self.u_psi, self.u_psi_osde):
            self.client.force_login(user)
            self.assertEqual(self.client.get(url).status_code, 403)
            self.assertEqual(self.client.post(url, {"modalidad_pago": "PARTICULAR"}).status_code, 403)
