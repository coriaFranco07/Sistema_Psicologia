from django.core import mail
from django.core.exceptions import ValidationError
from django.urls import reverse

from apps.parametro.models import Estado, Localidad, Pais, Provincia, Zona
from apps.usuario.models import PsicologoOficina

from . import services
from .forms import FranjaHorariaForm
from .models import FranjaHoraria, Turno
from .tests import AgendaBaseTestCase


class SedesTests(AgendaBaseTestCase):
    def setUp(self):
        super().setUp()
        pais = Pais.objects.create(dsc_pais="ARGENTINA", flg_activo=True)
        provincia = Provincia.objects.create(dsc_provincia="MENDOZA", flg_activo=True)
        localidad = Localidad.objects.create(dsc_localidad="GODOY CRUZ", flg_activo=True)
        zona = Zona.objects.create(dsc_zona="CENTRO", flg_activo=True)
        datos = dict(
            telefono="2615550000", id_pais=pais, id_provincia=provincia, id_localidad=localidad,
            id_zona=zona, id_estado=self.activo,
        )
        self.centro = PsicologoOficina.objects.create(id_psicologo=self.psicologo, domicilio="San Martín 100", **datos)
        self.sur = PsicologoOficina.objects.create(id_psicologo=self.psicologo, domicilio="Belgrano 200", **datos)
        self.ajena = PsicologoOficina.objects.create(id_psicologo=self.otro_psicologo, domicilio="Ajena 1", **datos)
        FranjaHoraria.objects.filter(psicologo=self.psicologo).update(modalidad="PRESENCIAL", sede=self.sur)

    def franja(self, **extra):
        datos = {"dia_semana": 2, "hora_inicio": "09:00", "hora_fin": "12:00", "modalidad": "PRESENCIAL", **extra}
        return FranjaHorariaForm(datos, psicologo=self.psicologo)

    def reservar(self, **extra):
        return services.reservar_turno(
            psicologo=self.psicologo, paciente=self.paciente, inicio=self.lunes_9,
            reservado_por=extra.pop("por", Turno.POR_PSICOLOGO), **extra,
        )

    def test_un_horario_presencial_pide_la_sede_propia(self):
        self.assertIn("sede", self.franja().errors)
        self.assertIn("sede", self.franja(sede=self.ajena.pk).errors)
        self.assertEqual(self.franja(sede=self.centro.pk).save().sede, self.centro)
        virtual = self.franja(dia_semana=3, modalidad="VIRTUAL", sede=self.centro.pk)
        self.assertIsNone(virtual.save().sede)

    def test_el_paciente_ve_la_sede_y_queda_en_el_turno_y_el_mail(self):
        self.client.force_login(self.user_paciente)
        url = reverse("agenda:reservar", args=[self.psicologo.pk])
        self.assertContains(self.client.get(url), "Belgrano 200, GODOY CRUZ")
        turno = self.reservar(por=Turno.POR_PACIENTE)
        self.assertEqual(turno.sede, self.sur)
        self.assertIn("Belgrano 200", mail.outbox[0].body)
        self.assertContains(self.client.get(reverse("agenda:mis_turnos")), "Belgrano 200")

    def test_el_psicologo_elige_y_cambia_la_sede(self):
        turno = self.reservar(modalidad="PRESENCIAL", sede=self.centro)
        self.assertEqual(turno.lugar, "San Martín 100, GODOY CRUZ")
        with self.assertRaises(ValidationError):
            services.reprogramar_turno(turno, inicio=turno.inicio, por=Turno.POR_PSICOLOGO, sede=self.ajena)
        mail.outbox.clear()
        self.client.force_login(self.user_psicologo)
        self.client.post(
            reverse("agenda:turno_editar", args=[turno.pk]),
            {"fecha": self.lunes_9.date().isoformat(), "hora": "09:00", "modalidad": "PRESENCIAL",
             "sede": self.sur.pk, "link_videollamada": ""},
        )
        turno.refresh_from_db()
        self.assertEqual(turno.sede, self.sur)
        self.assertTrue(mail.outbox)
        services.reprogramar_turno(turno, inicio=turno.inicio, por=Turno.POR_PSICOLOGO, modalidad="VIRTUAL")
        self.assertIsNone(turno.sede)

    def test_una_sede_dada_de_baja_no_ofrece_horarios(self):
        self.sur.id_estado = Estado.objects.create(dsc_estado="INACTIVO", flg_activo=True)
        self.sur.save()
        self.assertEqual(services.horarios_disponibles(self.psicologo, desde=self.lunes_9.date(), dias=1), [])

    def test_el_menu_tiene_cobros_y_horario_del_chat_y_el_perfil_no_tiene_botones(self):
        self.client.force_login(self.user_psicologo)
        html = self.client.get(reverse("usuario:psicologo_detail", args=[self.psicologo.pk])).content.decode()
        self.assertEqual(html.count(reverse("usuario:psicologo_atencion_update", args=[self.psicologo.pk])), 1)
        self.assertNotIn(reverse("usuario:psicologo_cobertura_update", args=[self.psicologo.pk]), html)
        self.assertEqual(html.count(reverse("agenda:cobros")), 1)
        for texto in ("Horario del chat", "Cobros"):
            self.assertIn(texto, html)
