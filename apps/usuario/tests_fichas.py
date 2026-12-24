"""Pacientes sin cuenta: alta por el psicologo, uso y union con la cuenta."""

from datetime import timedelta
from decimal import Decimal

from django.core import mail
from django.urls import reverse
from django.utils import timezone

from apps.agenda import services as agenda
from apps.agenda.models import Turno
from apps.agenda.tests import PASSWORD, AgendaBaseTestCase
from apps.chat.services import build_chat_conversations_for_user
from apps.clinica import services as clinica
from apps.clinica.models import HistoriaClinica
from apps.parametro.models import (
    Estado, GradoEstudio, Localidad, Ocupacion, Pais, Provincia, Sexo, TipoCivil, Zona,
)

from .fichas import crear_ficha, unir_ficha
from .models import InvitacionPaciente, Paciente, PsicologoPaciente


class FichaBase(AgendaBaseTestCase):
    def setUp(self):
        super().setUp()
        for estado in ("INACTIVO", "PENDIENTE", "APROBADO"):
            Estado.objects.get_or_create(dsc_estado=estado, defaults={"flg_activo": True})
        self.client.force_login(self.user_psicologo)

    def ficha(self, **datos):
        datos = {"nombres": "Rosa Nueva", "contacto_telefono": "351 555 1234", **datos}
        return crear_ficha(self.psicologo, Paciente(**datos)).id_paciente

    def turno(self, ficha, **extra):
        return agenda.reservar_turno(
            psicologo=self.psicologo, paciente=ficha, inicio=self.lunes_9, reservado_por=Turno.POR_PSICOLOGO, **extra
        )

    def sesion_con_nota(self, paciente, texto="Primera sesión"):
        inicio = timezone.now() - timedelta(days=3)
        turno = Turno.objects.create(
            psicologo=self.psicologo, paciente=paciente, inicio=inicio, fin=inicio + timedelta(minutes=50),
            estado=Turno.ESTADO_REALIZADO, monto_sesion=Decimal("30000"),
        )
        historia = clinica.historia_para(self.psicologo, paciente)
        clinica.crear_nota(
            historia, fecha=inicio, modalidad="VIRTUAL", texto=texto, usuario=self.user_psicologo, turno=turno
        )
        return turno, historia


class AltaTests(FichaBase):
    def alta(self, **datos):
        return self.client.post(
            reverse("usuario:ficha_nueva"), {"nombres": "Rosa Nueva", "contacto_telefono": "3515551234", **datos}
        )

    def test_con_nombre_y_telefono_alcanza(self):
        self.assertRedirects(self.alta(), reverse("usuario:psicologo_paciente_list"))
        ficha = Paciente.objects.get(nombres="Rosa Nueva")
        self.assertTrue(ficha.sin_cuenta)
        self.assertIsNotNone(agenda.vinculo_activo(self.psicologo, ficha))
        self.assertEqual(mail.outbox, [])
        self.assertContains(self.client.get(reverse("usuario:psicologo_paciente_list")), "Sin cuenta")

    def test_puede_seguir_directo_a_agendar(self):
        response = self.alta(agendar="1")
        vinculo = PsicologoPaciente.objects.get(id_paciente__nombres="Rosa Nueva")
        self.assertRedirects(response, f"{reverse('agenda:turno_nuevo')}?vinculo={vinculo.pk}")

    def test_varias_fichas_sin_dni_ni_mail_conviven(self):
        self.alta()
        self.alta(nombres="Pablo Nuevo")
        self.assertEqual(Paciente.objects.filter(dni__isnull=True).count(), 2)

    def test_no_repite_un_paciente_propio(self):
        self.alta(contacto_dni="33222111")
        self.assertContains(self.alta(contacto_telefono="351 555-1234"), "Ya tenés a Rosa Nueva")
        self.assertContains(self.alta(nombres="Otra", contacto_dni="33222111"), "Ya tenés a Rosa Nueva con ese DNI")
        self.assertContains(self.alta(contacto_telefono="12"), "le faltan números")
        self.assertEqual(Paciente.objects.filter(dni__isnull=True).count(), 1)

    def test_no_revela_que_la_persona_ya_tiene_cuenta(self):
        response = self.alta(contacto_dni="40000002", contacto_email="juan@example.com")
        self.assertEqual(response.status_code, 302)

    def test_solo_un_psicologo_y_solo_sus_fichas(self):
        ficha = self.ficha()
        urls = [reverse("usuario:ficha_editar", args=[ficha.pk]), reverse("usuario:paciente_detail", args=[ficha.pk])]
        for usuario in (self.user_paciente, self.user_otro_psicologo):
            self.client.force_login(usuario)
            for url in urls:
                self.assertIn(self.client.get(url).status_code, (403, 404), url)
            self.assertIn(self.client.post(reverse("usuario:ficha_invitar", args=[ficha.pk])).status_code, (403, 404))
        self.client.force_login(self.user_paciente)
        self.assertEqual(self.client.get(reverse("usuario:ficha_nueva")).status_code, 403)

    def test_no_edita_los_datos_de_un_paciente_con_cuenta(self):
        self.assertEqual(self.client.get(reverse("usuario:ficha_editar", args=[self.paciente.pk])).status_code, 404)

    def test_editar(self):
        ficha = self.ficha()
        self.client.post(
            reverse("usuario:ficha_editar", args=[ficha.pk]),
            {"nombres": "Rosa Bien", "contacto_telefono": "3515559999", "contacto_email": "", "contacto_dni": ""},
        )
        ficha.refresh_from_db()
        self.assertEqual((ficha.nombres, ficha.telefono_contacto), ("Rosa Bien", "3515559999"))


class UsoTests(FichaBase):
    def test_agenda_historia_cobros_y_pdf_funcionan(self):
        ficha = self.ficha()
        futuro = self.turno(ficha)
        pasado, historia = self.sesion_con_nota(ficha)
        agenda.registrar_pago_externo(pasado, medio="EFECTIVO")
        paginas = [
            reverse("agenda:agenda"), reverse("agenda:historial"), reverse("agenda:turno_editar", args=[futuro.pk]),
            reverse("agenda:recibo", args=[pasado.pk]), reverse("clinica:inicio") + "?q=on",
            reverse("clinica:historia", args=[ficha.pk]), reverse("clinica:historia_pdf", args=[ficha.pk]),
            reverse("agenda:constancia", args=[agenda.vinculo_activo(self.psicologo, ficha).pk]),
            reverse("usuario:paciente_detail", args=[ficha.pk]), reverse("usuario:psicologo_paciente_list"),
            reverse("usuario:psicologo_paciente_list") + "?export=excel", reverse("panel_psicologo"),
            reverse("usuario:paciente_contacto_update", args=[ficha.pk]),
        ]
        for url in paginas:
            response = self.client.get(url)
            self.assertEqual(response.status_code, 200, url)
            if "html" in response.get("Content-Type", ""):
                self.assertNotContains(response, "None", msg_prefix=url)
        self.assertContains(self.client.get(reverse("agenda:agenda")), "wa.me/5493515551234")

    def test_sin_mail_solo_le_avisa_al_psicologo(self):
        self.turno(self.ficha())
        self.assertEqual([m.to for m in mail.outbox], [["laura@example.com"]])

    def test_con_mail_le_avisa_sin_mandarlo_a_mis_turnos(self):
        turno = self.turno(self.ficha(contacto_email="rosa@example.com"))
        agenda.cancelar_turno(turno, por=Turno.POR_PSICOLOGO)
        para_rosa = [m for m in mail.outbox if m.to == ["rosa@example.com"]]
        self.assertEqual(len(para_rosa), 2)
        self.assertNotIn("Mis turnos", para_rosa[0].body)

    def test_no_aparece_en_el_chat_ni_recibe_cuestionarios(self):
        ficha = self.ficha()
        conversaciones, _, _ = build_chat_conversations_for_user(self.user_psicologo)
        self.assertEqual([c.id_paciente for c in conversaciones], [self.paciente])
        self.client.post(reverse("clinica:evaluacion_pedir", args=[ficha.pk]), {"tipo": "PHQ9"})
        self.assertFalse(ficha.evaluaciones.exists())

    def test_el_administrador_no_la_ve_ni_la_edita(self):
        ficha = self.ficha()
        self.user_otro_paciente.is_staff = True
        self.user_otro_paciente.save()
        self.client.force_login(self.user_otro_paciente)
        self.assertNotContains(self.client.get(reverse("usuario:paciente_list")), "Rosa Nueva")
        self.assertEqual(self.client.get(reverse("usuario:paciente_update", args=[ficha.pk])).status_code, 404)


class UnionTests(FichaBase):
    def invitar(self, ficha):
        self.client.post(reverse("usuario:ficha_invitar", args=[ficha.pk]))
        return ficha.invitaciones.get(revocada=False, fch_uso__isnull=True)

    def registro(self, **datos):
        pais = Pais.objects.create(dsc_pais="ARGENTINA", flg_activo=True)
        provincia = Provincia.objects.create(dsc_provincia="CORDOBA", flg_activo=True)
        localidad = Localidad.objects.create(dsc_localidad="CORDOBA", flg_activo=True)
        return {
            "acepta_terminos": "on", "nombres": "Rosa Nueva Gomez", "email": "rosa@example.com", "dni": "33222111",
            "fch_nacimiento": "1990-05-02", "id_ocupacion": Ocupacion.objects.first().pk,
            "id_grado_estudio": GradoEstudio.objects.first().pk, "telefono": "3515551234", "domicilio": "Colon 1",
            "id_sexo": Sexo.objects.create(dsc_tipo="FEMENINO", flg_activo=True).pk,
            "id_std_civil": TipoCivil.objects.create(dsc_std_civil="SOLTERO", flg_activo=True).pk,
            "id_pais": pais.pk, "id_provincia": provincia.pk, "id_localidad": localidad.pk,
            "id_zona": Zona.objects.create(dsc_zona="CENTRO", flg_activo=True).pk,
            "password1": PASSWORD, "password2": PASSWORD, **datos,
        }

    def test_al_registrarse_la_cuenta_se_une_a_la_ficha(self):
        ficha = self.ficha()
        turno, historia = self.sesion_con_nota(ficha)
        vinculo = agenda.vinculo_activo(self.psicologo, ficha)
        invitacion = self.invitar(ficha)
        total = Paciente.objects.count()
        self.client.logout()

        url = reverse("usuario:invitacion_registro", args=[invitacion.token])
        self.assertContains(self.client.get(url), "Rosa Nueva")
        response = self.client.post(url, self.registro())
        self.assertRedirects(response, reverse("panel_paciente"), fetch_redirect_response=False)

        self.assertEqual(Paciente.objects.count(), total)
        ficha.refresh_from_db()
        self.assertEqual((ficha.dni, ficha.email, ficha.nombres), (33222111, "rosa@example.com", "Rosa Nueva Gomez"))
        self.assertEqual(ficha.turnos.get(), turno)
        self.assertEqual(ficha.historias_clinicas.get(), historia)
        # El vinculo es el mismo y no cambia la fecha de inicio (se usa para contar sesiones).
        self.assertEqual(agenda.vinculo_activo(self.psicologo, ficha).fecha_inicio, vinculo.fecha_inicio)
        self.assertContains(self.client.get(reverse("agenda:mis_turnos")), "Laura Uno")
        conversaciones, _, _ = build_chat_conversations_for_user(self.user_psicologo)
        self.assertIn(ficha, [c.id_paciente for c in conversaciones])
        self.assertEqual(self.client.get(url).status_code, 410)

    def test_el_que_ya_tenia_cuenta_entra_y_acepta(self):
        ficha = self.ficha(emergencia_nombre="Ana", emergencia_telefono="3511112222")
        turno, historia = self.sesion_con_nota(ficha)
        futuro = self.turno(ficha)
        invitacion = self.invitar(ficha)
        url = reverse("usuario:invitacion_aceptar", args=[invitacion.token])
        self.client.logout()
        self.assertRedirects(self.client.get(url), f"{reverse('login')}?next={url}")
        entrar = self.client.post(f"{reverse('login')}?next={url}", {"username": "40000002", "password": PASSWORD})
        self.assertRedirects(entrar, url)
        self.assertRedirects(self.client.post(url), reverse("panel_paciente"), fetch_redirect_response=False)

        self.assertFalse(Paciente.objects.filter(pk=ficha.pk).exists())
        self.assertEqual(set(self.otro_paciente.turnos.all()), {turno, futuro})
        historia.refresh_from_db()
        self.assertEqual(historia.paciente, self.otro_paciente)
        self.assertIsNotNone(agenda.vinculo_activo(self.psicologo, self.otro_paciente))
        self.otro_paciente.refresh_from_db()
        self.assertEqual(self.otro_paciente.emergencia_nombre, "Ana")
        invitacion.refresh_from_db()
        self.assertEqual(invitacion.paciente, self.otro_paciente)
        self.assertEqual(self.client.post(url).status_code, 410)

    def test_otra_persona_no_se_queda_con_la_ficha(self):
        ficha = self.ficha(contacto_dni=33222111)
        self.sesion_con_nota(ficha)
        invitacion = self.invitar(ficha)
        url = reverse("usuario:invitacion_aceptar", args=[invitacion.token])
        self.client.force_login(self.user_otro_paciente)
        self.assertContains(self.client.get(url), "Sí, soy Rosa Nueva")
        self.assertContains(self.client.post(url), "no es el de tu cuenta")
        invitacion.refresh_from_db()
        self.assertIsNone(invitacion.fch_uso)
        self.assertEqual(ficha.historias_clinicas.count(), 1)
        self.assertFalse(self.otro_paciente.historias_clinicas.exists())

    def test_si_ya_habia_historia_se_juntan_sin_perder_nada(self):
        _, historia = self.sesion_con_nota(self.paciente, "Nota vieja")
        campos = {c: "" for c in HistoriaClinica.CAMPOS}
        clinica.guardar_ficha(historia, {**campos, "motivo_consulta": "Ansiedad"}, self.user_psicologo)
        ficha = self.ficha()
        inicio = timezone.now() - timedelta(days=1)
        otra = clinica.historia_para(self.psicologo, ficha)
        clinica.crear_nota(otra, fecha=inicio, modalidad="VIRTUAL", texto="Nota nueva", usuario=self.user_psicologo)
        clinica.guardar_ficha(otra, {**campos, "motivo_consulta": "Duelo"}, self.user_psicologo)

        unir_ficha(ficha, self.paciente)

        historia = HistoriaClinica.objects.get(psicologo=self.psicologo)
        self.assertEqual(historia.paciente, self.paciente)
        self.assertEqual({n.actual.texto for n in historia.notas.all()}, {"Nota vieja", "Nota nueva"})
        self.assertEqual(historia.motivo_consulta, "Ansiedad\n\nDuelo")
        self.assertEqual([v.numero for v in historia.versiones.all()], [3, 2, 1])
        self.assertEqual(PsicologoPaciente.objects.filter(id_paciente=self.paciente).count(), 1)

    def test_un_psicologo_no_puede_aceptar(self):
        invitacion = self.invitar(self.ficha())
        self.client.force_login(self.user_otro_psicologo)
        url = reverse("usuario:invitacion_aceptar", args=[invitacion.token])
        self.assertContains(self.client.post(url), "es para un paciente")
        invitacion.refresh_from_db()
        self.assertIsNone(invitacion.fch_uso)

    def test_una_invitacion_comun_tambien_se_acepta_con_cuenta(self):
        invitacion = InvitacionPaciente.crear(psicologo=self.psicologo)
        self.client.force_login(self.user_otro_paciente)
        self.client.post(reverse("usuario:invitacion_aceptar", args=[invitacion.token]))
        self.assertIsNotNone(agenda.vinculo_activo(self.psicologo, self.otro_paciente))

    def test_invitar_de_nuevo_o_cortar_el_vinculo_anula_el_link(self):
        ficha = self.ficha()
        primera = self.invitar(ficha)
        segunda = self.invitar(ficha)
        primera.refresh_from_db()
        self.assertTrue(primera.revocada)
        vinculo = agenda.vinculo_activo(self.psicologo, ficha)
        self.client.post(reverse("usuario:psicologo_paciente_deactivate", args=[vinculo.pk]))
        segunda.refresh_from_db()
        self.assertTrue(segunda.revocada)

    def test_el_login_comun_sigue_yendo_al_panel(self):
        self.client.logout()
        response = self.client.post(
            f"{reverse('login')}?next=https://malo.example/invitacion/", {"username": "40000001", "password": PASSWORD}
        )
        self.assertRedirects(response, reverse("panel_paciente"), fetch_redirect_response=False)
