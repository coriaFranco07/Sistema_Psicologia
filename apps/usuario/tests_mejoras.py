from datetime import date
from decimal import Decimal

from django.contrib.auth import get_user_model
from django.core import mail
from django.test import TestCase
from django.urls import reverse

from apps.parametro.models import (
    CicloVida, Estado, GradoEstudio, Localidad, Ocupacion, Pais, Provincia, Rama, Sexo, TipoCivil, Zona,
)

from .models import Paciente, PacientePendiente, Psicologo, PsicologoRama

PASSWORD = "ClaveSegura123"


class AtencionPsicologoTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.activo = Estado.objects.create(dsc_estado="ACTIVO", flg_activo=True)
        cls.rama = Rama.objects.create(dsc_rama="CLINICA", flg_activo=True)
        cls.psicologo = Psicologo.objects.create(
            nombres="Laura Uno", email="laura@example.com", dni=30000001, cuil=20300000019,
            fch_nacimiento=date(1988, 6, 10), id_estado=cls.activo, id_rama=cls.rama,
            titulo="psicologos/titulos/test.pdf",
        )
        cls.otro = Psicologo.objects.create(
            nombres="Pedro Dos", email="pedro@example.com", dni=30000002, cuil=20300000028,
            fch_nacimiento=date(1985, 1, 10), id_estado=cls.activo, id_rama=cls.rama,
            titulo="psicologos/titulos/test.pdf",
        )
        User = get_user_model()
        ocupacion = Ocupacion.objects.create(dsc_ocupacion="ESTUDIANTE", flg_activo=True)
        grado = GradoEstudio.objects.create(dsc_grado_estudio="SECUNDARIO", flg_activo=True)
        ciclo = CicloVida.objects.create(dsc_ciclo_vida="ADULTEZ INICIAL", flg_activo=True)
        Paciente.objects.create(
            nombres="Marina Paciente", email="marina@example.com", dni=40000001, cuil=20400000019,
            fch_nacimiento=date(1995, 3, 20), id_estado=cls.activo, id_ocupacion=ocupacion,
            id_ciclo_vida=ciclo, id_grado_estudio=grado,
        )
        cls.user_paciente = User.objects.create_user("40000001", "marina@example.com", PASSWORD)
        cls.user = User.objects.create_user("30000001", "laura@example.com", PASSWORD)
        cls.user_otro = User.objects.create_user("30000002", "pedro@example.com", PASSWORD)
        cls.staff = User.objects.create_user("30000009", "staff@example.com", PASSWORD, is_staff=True)

    def test_precio_base_se_guarda_y_lo_ve_el_paciente(self):
        self.client.force_login(self.user)
        url = reverse("usuario:psicologo_atencion_update", args=[self.psicologo.pk])
        response = self.client.post(url, {"valor_sesion_base": "35000", "horario_respuesta": "Lun a vie 9 a 18"})
        self.assertRedirects(
            response, reverse("usuario:psicologo_atencion_update", args=[self.psicologo.pk]), fetch_redirect_response=False
        )
        self.psicologo.refresh_from_db()
        # El precio se carga en Cobros: desde esta pantalla el psicologo solo cambia el horario.
        self.assertIsNone(self.psicologo.valor_sesion_base)
        self.assertEqual(self.psicologo.horario_respuesta, "Lun a vie 9 a 18")
        self.client.force_login(self.staff)
        self.client.post(url, {"valor_sesion_base": "35000", "horario_respuesta": "Lun a vie 9 a 18"})
        self.psicologo.refresh_from_db()
        self.assertEqual(self.psicologo.valor_sesion_base, Decimal("35000"))
        # Ficha que ve un paciente
        self.client.force_login(self.user_paciente)
        ficha = self.client.get(reverse("usuario:psicologo_detail", args=[self.psicologo.pk]))
        self.assertContains(ficha, "$35.000")

    def test_precio_negativo_se_rechaza(self):
        self.client.force_login(self.staff)
        url = reverse("usuario:psicologo_atencion_update", args=[self.psicologo.pk])
        response = self.client.post(url, {"valor_sesion_base": "-5", "horario_respuesta": ""})
        self.assertEqual(response.status_code, 200)
        self.psicologo.refresh_from_db()
        self.assertIsNone(self.psicologo.valor_sesion_base)

    def test_otro_psicologo_no_puede_editar_precio_ajeno(self):
        self.client.force_login(self.user_otro)
        url = reverse("usuario:psicologo_atencion_update", args=[self.psicologo.pk])
        self.assertEqual(self.client.get(url).status_code, 403)
        self.assertEqual(self.client.post(url, {"valor_sesion_base": "1"}).status_code, 403)


class EmailRechazoTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        for nombre in ("ACTIVO", "INACTIVO", "PENDIENTE", "APROBADO", "RECHAZADO"):
            Estado.objects.create(dsc_estado=nombre, flg_activo=True)
        sexo = Sexo.objects.create(dsc_tipo="FEMENINO", flg_activo=True)
        civil = TipoCivil.objects.create(dsc_std_civil="SOLTERA", flg_activo=True)
        pais = Pais.objects.create(dsc_pais="ARGENTINA", flg_activo=True)
        prov = Provincia.objects.create(dsc_provincia="CORDOBA", flg_activo=True)
        loc = Localidad.objects.create(dsc_localidad="CORDOBA", flg_activo=True)
        zona = Zona.objects.create(dsc_zona="CENTRO", flg_activo=True)
        ocupacion = Ocupacion.objects.create(dsc_ocupacion="ESTUDIANTE", flg_activo=True)
        grado = GradoEstudio.objects.create(dsc_grado_estudio="SECUNDARIO", flg_activo=True)
        for d in ("INFANCIA", "ADOLESCENCIA", "ADULTEZ INICIAL", "ADULTEZ MADURA", "VEJEZ"):
            CicloVida.objects.get_or_create(dsc_ciclo_vida=d, defaults={"flg_activo": True})
        cls.solicitud = PacientePendiente.objects.create(
            nombres="Marina Paciente", email="marina@example.com", dni=40111222, cuil=20401112229,
            fch_nacimiento=date(1995, 3, 20), id_ocupacion=ocupacion, id_grado_estudio=grado,
            telefono="3515551234", domicilio="San Martin 123", id_sexo=sexo, id_std_civil=civil,
            id_pais=pais, id_provincia=prov, id_localidad=loc, id_zona=zona,
            password_hash="x", estado=PacientePendiente.ESTADO_PENDIENTE,
        )
        staff = get_user_model().objects.create_user("admin", "admin@example.com", PASSWORD)
        staff.is_staff = True
        staff.save()
        cls.staff = staff

    def test_rechazar_solicitud_envia_email_con_el_motivo(self):
        self.client.force_login(self.staff)
        response = self.client.post(
            reverse("usuario:paciente_pendiente_rechazar", args=[self.solicitud.pk]),
            {"observacion_rechazo": "El DNI no coincide con el nombre"},
        )
        self.assertEqual(response.status_code, 302)
        self.solicitud.refresh_from_db()
        self.assertEqual(self.solicitud.estado, PacientePendiente.ESTADO_RECHAZADO)
        self.assertEqual(len(mail.outbox), 1)
        self.assertEqual(mail.outbox[0].to, ["marina@example.com"])
        self.assertIn("El DNI no coincide con el nombre", mail.outbox[0].body)


class MiPerfilSinPerfilTests(TestCase):
    def test_usuario_sin_dni_numerico_no_rompe_mi_perfil(self):
        admin = get_user_model().objects.create_user("admin", "a@example.com", PASSWORD, is_staff=True)
        self.client.force_login(admin)
        for nombre in ("usuario:psicologo_mi_perfil", "usuario:paciente_mi_perfil"):
            self.assertEqual(self.client.get(reverse(nombre)).status_code, 302)
