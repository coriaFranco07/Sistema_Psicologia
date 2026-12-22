import hashlib
import hmac
import json
from datetime import date, datetime, time, timedelta
from decimal import Decimal
from unittest import mock

from django.contrib.auth import get_user_model
from django.core import mail
from django.core.exceptions import ValidationError
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from apps.parametro.models import CicloVida, Estado, GradoEstudio, ObraSocial, Ocupacion, Rama
from apps.usuario.models import Paciente, Psicologo, PsicologoPaciente

from . import crypto, services
from .models import ConfiguracionAgenda, FranjaHoraria, Turno

PASSWORD = "ClaveSegura123"


def proximo(dia_semana, hora, semanas=1):
    """Fecha/hora aware del proximo `dia_semana` (0=lunes) dentro de `semanas` semanas."""
    hoy = timezone.localdate()
    dias = (dia_semana - hoy.weekday()) % 7 + 7 * semanas
    fecha = hoy + timedelta(days=dias)
    return timezone.make_aware(datetime.combine(fecha, hora), timezone.get_current_timezone())


@override_settings(
    EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend",
    SITE_URL="https://menteclara.test",
    MP_CLIENT_ID="123",
    MP_CLIENT_SECRET="secreto",
    MP_WEBHOOK_SECRET="",
)
class AgendaBaseTestCase(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.activo = Estado.objects.create(dsc_estado="ACTIVO", flg_activo=True)
        cls.rama = Rama.objects.create(dsc_rama="CLINICA", flg_activo=True)
        cls.osde = ObraSocial.objects.get_or_create(dsc_obra_social="OSDE")[0]
        cls.psicologo = Psicologo.objects.create(
            nombres="Laura Uno", email="laura@example.com", dni=30000001, cuil=20300000019,
            fch_nacimiento=date(1988, 6, 10), id_estado=cls.activo, id_rama=cls.rama,
            titulo="psicologos/titulos/test.pdf", valor_sesion_base=Decimal("30000"),
        )
        cls.otro_psicologo = Psicologo.objects.create(
            nombres="Pedro Dos", email="pedro@example.com", dni=30000002, cuil=20300000028,
            fch_nacimiento=date(1985, 1, 10), id_estado=cls.activo, id_rama=cls.rama,
            titulo="psicologos/titulos/test.pdf",
        )
        ocupacion = Ocupacion.objects.create(dsc_ocupacion="ESTUDIANTE", flg_activo=True)
        grado = GradoEstudio.objects.create(dsc_grado_estudio="SECUNDARIO", flg_activo=True)
        ciclo = CicloVida.objects.create(dsc_ciclo_vida="ADULTEZ INICIAL", flg_activo=True)
        cls.paciente = Paciente.objects.create(
            nombres="Marina Paciente", email="marina@example.com", dni=40000001, cuil=20400000019,
            fch_nacimiento=date(1995, 3, 20), id_estado=cls.activo, id_ocupacion=ocupacion,
            id_ciclo_vida=ciclo, id_grado_estudio=grado,
        )
        cls.otro_paciente = Paciente.objects.create(
            nombres="Juan Sinvinculo", email="juan@example.com", dni=40000002, cuil=20400000028,
            fch_nacimiento=date(1990, 3, 20), id_estado=cls.activo, id_ocupacion=ocupacion,
            id_ciclo_vida=ciclo, id_grado_estudio=grado,
        )
        cls.vinculo = PsicologoPaciente.objects.create(
            id_psicologo=cls.psicologo, id_paciente=cls.paciente, id_estado=cls.activo
        )
        User = get_user_model()
        cls.user_psicologo = User.objects.create_user("30000001", "laura@example.com", PASSWORD)
        cls.user_otro_psicologo = User.objects.create_user("30000002", "pedro@example.com", PASSWORD)
        cls.user_paciente = User.objects.create_user("40000001", "marina@example.com", PASSWORD)
        cls.user_otro_paciente = User.objects.create_user("40000002", "juan@example.com", PASSWORD)

    def setUp(self):
        # Lunes de 9 a 12, sesiones de 50 minutos.
        FranjaHoraria.objects.create(psicologo=self.psicologo, dia_semana=0, hora_inicio=time(9), hora_fin=time(12))
        self.lunes_9 = proximo(0, time(9))

    def conectar_mp(self, modo=ConfiguracionAgenda.COBRO_SENA):
        config = ConfiguracionAgenda.para(self.psicologo)
        config.guardar_tokens_mp(access_token="APP_USR-token", refresh_token="TG-refresh", user_id="999", expires_in=15552000)
        config.modo_cobro = modo
        config.save()
        return config


class DisponibilidadTests(AgendaBaseTestCase):
    def test_corta_la_franja_segun_la_duracion(self):
        dias = services.horarios_disponibles(self.psicologo, desde=self.lunes_9.date(), dias=1)
        self.assertEqual(len(dias), 1)
        horas = [timezone.localtime(inicio).strftime("%H:%M") for inicio, _ in dias[0][1]]
        # 9:00, 9:50, 10:40 (11:30 ya no entra porque terminaria 12:20)
        self.assertEqual(horas, ["09:00", "09:50", "10:40"])

    def test_un_turno_tomado_desaparece_de_la_lista(self):
        services.reservar_turno(psicologo=self.psicologo, paciente=self.paciente, inicio=self.lunes_9, reservado_por=Turno.POR_PACIENTE)
        dias = services.horarios_disponibles(self.psicologo, desde=self.lunes_9.date(), dias=1)
        horas = [timezone.localtime(inicio).strftime("%H:%M") for inicio, _ in dias[0][1]]
        self.assertNotIn("09:00", horas)

    def test_respeta_la_anticipacion_minima(self):
        ahora = self.lunes_9 - timedelta(hours=2)  # el turno de las 9 empieza en 2 h y se piden 12
        dias = services.horarios_disponibles(self.psicologo, desde=self.lunes_9.date(), dias=1, ahora=ahora)
        horas = [timezone.localtime(inicio).strftime("%H:%M") for inicio, _ in dias[0][1]] if dias else []
        self.assertEqual(horas, [])


class ReservaTests(AgendaBaseTestCase):
    def test_paciente_reserva_y_queda_confirmado_con_mail(self):
        self.client.force_login(self.user_paciente)
        response = self.client.post(
            reverse("agenda:reservar", args=[self.psicologo.pk]), {"inicio": self.lunes_9.isoformat()}
        )
        self.assertRedirects(response, reverse("agenda:mis_turnos"), fetch_redirect_response=False)
        turno = Turno.objects.get()
        self.assertEqual(turno.estado, Turno.ESTADO_CONFIRMADO)
        self.assertEqual(turno.monto_sesion, Decimal("30000"))
        self.assertEqual(turno.fin - turno.inicio, timedelta(minutes=50))
        destinatarios = sorted(m.to[0] for m in mail.outbox)
        self.assertEqual(destinatarios, ["laura@example.com", "marina@example.com"])

    def test_sin_vinculo_no_puede_reservar(self):
        self.client.force_login(self.user_otro_paciente)
        response = self.client.get(reverse("agenda:reservar", args=[self.psicologo.pk]))
        self.assertRedirects(response, reverse("usuario:psicologo_detail", args=[self.psicologo.pk]), fetch_redirect_response=False)
        response = self.client.post(reverse("agenda:reservar", args=[self.psicologo.pk]), {"inicio": self.lunes_9.isoformat()})
        self.assertEqual(response.status_code, 404)
        self.assertFalse(Turno.objects.exists())

    def test_no_se_puede_reservar_dos_veces_el_mismo_horario(self):
        services.reservar_turno(psicologo=self.psicologo, paciente=self.paciente, inicio=self.lunes_9, reservado_por=Turno.POR_PACIENTE)
        with self.assertRaises(ValidationError):
            services.reservar_turno(psicologo=self.psicologo, paciente=self.paciente, inicio=self.lunes_9, reservado_por=Turno.POR_PACIENTE)
        self.assertEqual(Turno.objects.count(), 1)

    def test_horario_fuera_de_la_agenda_se_rechaza(self):
        with self.assertRaises(ValidationError):
            services.reservar_turno(
                psicologo=self.psicologo, paciente=self.paciente,
                inicio=self.lunes_9 + timedelta(minutes=10), reservado_por=Turno.POR_PACIENTE,
            )

    def test_paciente_obra_social_paga_el_coseguro(self):
        self.vinculo.modalidad_pago = PsicologoPaciente.MODALIDAD_OBRA_SOCIAL
        self.vinculo.obra_social = self.osde
        self.vinculo.coseguro = Decimal("4000")
        self.vinculo.save()
        turno = services.reservar_turno(psicologo=self.psicologo, paciente=self.paciente, inicio=self.lunes_9, reservado_por=Turno.POR_PACIENTE)
        self.assertEqual(turno.monto_sesion, Decimal("4000"))

    def test_psicologo_agenda_un_turno_para_su_paciente(self):
        self.client.force_login(self.user_psicologo)
        martes = proximo(1, time(18))  # fuera de sus franjas: el psicologo puede igual
        response = self.client.post(
            reverse("agenda:turno_nuevo"),
            {"vinculo": self.vinculo.pk, "fecha": martes.date().isoformat(), "hora": "18:00", "modalidad": "VIRTUAL"},
        )
        self.assertRedirects(response, reverse("agenda:agenda"), fetch_redirect_response=False)
        self.assertEqual(Turno.objects.get().reservado_por, Turno.POR_PSICOLOGO)

    def test_paciente_cancela_respetando_el_plazo(self):
        turno = services.reservar_turno(psicologo=self.psicologo, paciente=self.paciente, inicio=self.lunes_9, reservado_por=Turno.POR_PACIENTE)
        self.client.force_login(self.user_paciente)
        self.client.post(reverse("agenda:turno_cancelar_paciente", args=[turno.pk]))
        turno.refresh_from_db()
        self.assertEqual(turno.estado, Turno.ESTADO_CANCELADO)
        self.assertEqual(turno.cancelado_por, Turno.POR_PACIENTE)

    def test_paciente_no_cancela_fuera_de_plazo(self):
        turno = Turno.objects.create(
            psicologo=self.psicologo, paciente=self.paciente,
            inicio=timezone.now() + timedelta(hours=3), fin=timezone.now() + timedelta(hours=4),
        )
        with self.assertRaises(ValidationError):
            services.cancelar_turno(turno, por=Turno.POR_PACIENTE)

    def test_otro_psicologo_no_puede_tocar_el_turno(self):
        turno = services.reservar_turno(psicologo=self.psicologo, paciente=self.paciente, inicio=self.lunes_9, reservado_por=Turno.POR_PACIENTE)
        self.client.force_login(self.user_otro_psicologo)
        response = self.client.post(reverse("agenda:turno_cancelar", args=[turno.pk]))
        self.assertEqual(response.status_code, 404)
        turno.refresh_from_db()
        self.assertEqual(turno.estado, Turno.ESTADO_CONFIRMADO)

    def test_paciente_no_entra_a_la_agenda_del_psicologo(self):
        self.client.force_login(self.user_paciente)
        self.assertEqual(self.client.get(reverse("agenda:agenda")).status_code, 403)
        self.client.force_login(self.user_psicologo)
        self.assertEqual(self.client.get(reverse("agenda:mis_turnos")).status_code, 403)


class AsistenciaYObrasSocialesTests(AgendaBaseTestCase):
    def crear_turno_pasado(self, dias_atras=3):
        inicio = timezone.now() - timedelta(days=dias_atras)
        return Turno.objects.create(psicologo=self.psicologo, paciente=self.paciente, inicio=inicio, fin=inicio + timedelta(minutes=50))

    def test_marcar_realizado_cuenta_sesiones_de_obra_social(self):
        self.vinculo.modalidad_pago = PsicologoPaciente.MODALIDAD_OBRA_SOCIAL
        self.vinculo.obra_social = self.osde
        self.vinculo.sesiones_autorizadas = 4
        self.vinculo.sesiones_desde = timezone.localdate() - timedelta(days=10)
        self.vinculo.save()
        turno = self.crear_turno_pasado()
        self.client.force_login(self.user_psicologo)
        self.client.post(reverse("agenda:turno_asistencia", args=[turno.pk]), {"estado": "REALIZADO"})
        turno.refresh_from_db()
        self.assertEqual(turno.estado, Turno.ESTADO_REALIZADO)
        self.assertEqual(services.sesiones_usadas(self.vinculo), 1)
        self.assertEqual(services.sesiones_restantes(self.vinculo), 3)

    def test_no_se_marca_asistencia_de_un_turno_futuro(self):
        turno = services.reservar_turno(psicologo=self.psicologo, paciente=self.paciente, inicio=self.lunes_9, reservado_por=Turno.POR_PACIENTE)
        with self.assertRaises(ValidationError):
            services.marcar_asistencia(turno, estado=Turno.ESTADO_REALIZADO)

    def test_resumen_mensual_exporta_csv(self):
        self.vinculo.modalidad_pago = PsicologoPaciente.MODALIDAD_OBRA_SOCIAL
        self.vinculo.obra_social = self.osde
        self.vinculo.nro_afiliado = "61234567801"
        self.vinculo.save()
        turno = self.crear_turno_pasado(dias_atras=0)
        turno.inicio = timezone.now() - timedelta(hours=2)
        turno.estado = Turno.ESTADO_REALIZADO
        turno.save()
        self.client.force_login(self.user_psicologo)
        mes = timezone.localtime(turno.inicio).strftime("%Y-%m")
        response = self.client.get(reverse("agenda:resumen_obras_sociales"), {"mes": mes, "export": "csv"})
        contenido = response.content.decode("utf-8")
        self.assertIn("OSDE", contenido)
        self.assertIn("61234567801", contenido)
        self.assertIn("Marina Paciente", contenido)

    def test_registrar_pago_externo(self):
        turno = self.crear_turno_pasado()
        self.client.force_login(self.user_psicologo)
        self.client.post(reverse("agenda:turno_pago_externo", args=[turno.pk]), {"medio": "TRANSFERENCIA"})
        turno.refresh_from_db()
        self.assertEqual(turno.pago_estado, Turno.PAGO_EXTERNO)
        self.assertEqual(turno.medio_pago_externo, "TRANSFERENCIA")

    def test_constancia_solo_para_el_psicologo_y_su_paciente(self):
        url = reverse("agenda:constancia", args=[self.vinculo.pk])
        self.client.force_login(self.user_paciente)
        self.assertEqual(self.client.get(url).status_code, 200)
        self.client.force_login(self.user_psicologo)
        self.assertEqual(self.client.get(url).status_code, 200)
        self.client.force_login(self.user_otro_paciente)
        self.assertEqual(self.client.get(url).status_code, 404)


class RecordatoriosTests(AgendaBaseTestCase):
    def test_envia_un_solo_recordatorio_dentro_de_la_ventana(self):
        turno = services.reservar_turno(psicologo=self.psicologo, paciente=self.paciente, inicio=self.lunes_9, reservado_por=Turno.POR_PACIENTE)
        mail.outbox.clear()
        self.assertEqual(services.enviar_recordatorios(ahora=self.lunes_9 - timedelta(hours=30)), 0)
        self.assertEqual(services.enviar_recordatorios(ahora=self.lunes_9 - timedelta(hours=20)), 1)
        self.assertEqual(services.enviar_recordatorios(ahora=self.lunes_9 - timedelta(hours=10)), 0)
        self.assertEqual([m.to[0] for m in mail.outbox], ["marina@example.com"])
        turno.refresh_from_db()
        self.assertIsNotNone(turno.recordatorio_enviado_en)

    def test_comando_procesar_agenda(self):
        from django.core.management import call_command
        from io import StringIO

        out = StringIO()
        call_command("procesar_agenda", stdout=out)
        self.assertIn("Recordatorios enviados", out.getvalue())


class MercadoPagoTests(AgendaBaseTestCase):
    def test_reserva_con_sena_queda_pendiente_y_va_a_mercado_pago(self):
        self.conectar_mp()
        respuesta_mp = {"id": "pref-1", "init_point": "https://www.mercadopago.com.ar/checkout/v1/redirect?pref_id=pref-1"}
        self.client.force_login(self.user_paciente)
        with mock.patch("apps.agenda.mercadopago._request", return_value=respuesta_mp) as request_mock:
            response = self.client.post(reverse("agenda:reservar", args=[self.psicologo.pk]), {"inicio": self.lunes_9.isoformat()})
        self.assertEqual(response.status_code, 302)
        self.assertEqual(response["Location"], respuesta_mp["init_point"])
        turno = Turno.objects.get()
        self.assertEqual(turno.estado, Turno.ESTADO_PENDIENTE_PAGO)
        self.assertEqual(turno.monto_online, Decimal("15000.00"))  # 50 % de 30000
        metodo, path = request_mock.call_args.args[:2]
        self.assertEqual((metodo, path), ("POST", "/checkout/preferences"))
        self.assertEqual(request_mock.call_args.kwargs["token"], "APP_USR-token")
        payload = request_mock.call_args.kwargs["payload"]
        self.assertEqual(payload["external_reference"], f"turno-{turno.pk}")
        self.assertTrue(payload["notification_url"].startswith("https://menteclara.test/agenda/mercadopago/webhook/"))
        self.assertEqual(mail.outbox, [])  # todavia no se confirma

    def test_pago_aprobado_confirma_el_turno(self):
        self.conectar_mp()
        turno = services.reservar_turno(psicologo=self.psicologo, paciente=self.paciente, inicio=self.lunes_9, reservado_por=Turno.POR_PACIENTE)
        pago = {"status": "approved", "external_reference": f"turno-{turno.pk}", "transaction_amount": 15000}
        with mock.patch("apps.agenda.mercadopago._request", return_value=pago):
            services.verificar_pago(turno, "555")
        turno.refresh_from_db()
        self.assertEqual(turno.estado, Turno.ESTADO_CONFIRMADO)
        self.assertEqual(turno.pago_estado, Turno.PAGO_ONLINE)
        self.assertEqual(turno.mp_payment_id, "555")

    def test_pago_de_otro_turno_o_monto_menor_no_confirma(self):
        self.conectar_mp()
        turno = services.reservar_turno(psicologo=self.psicologo, paciente=self.paciente, inicio=self.lunes_9, reservado_por=Turno.POR_PACIENTE)
        for pago in (
            {"status": "approved", "external_reference": "turno-9999", "transaction_amount": 15000},
            {"status": "approved", "external_reference": f"turno-{turno.pk}", "transaction_amount": 10},
            {"status": "pending", "external_reference": f"turno-{turno.pk}", "transaction_amount": 15000},
        ):
            with mock.patch("apps.agenda.mercadopago._request", return_value=pago):
                services.verificar_pago(turno, "555")
            turno.refresh_from_db()
            self.assertEqual(turno.estado, Turno.ESTADO_PENDIENTE_PAGO)

    def test_reserva_sin_pagar_se_libera(self):
        self.conectar_mp()
        turno = services.reservar_turno(psicologo=self.psicologo, paciente=self.paciente, inicio=self.lunes_9, reservado_por=Turno.POR_PACIENTE)
        services.liberar_reservas_vencidas(ahora=timezone.now() + timedelta(minutes=31))
        turno.refresh_from_db()
        self.assertEqual(turno.estado, Turno.ESTADO_CANCELADO)
        self.assertEqual(turno.cancelado_por, Turno.POR_SISTEMA)

    @override_settings(MP_WEBHOOK_SECRET="clave-webhook")
    def test_webhook_valida_la_firma_y_confirma(self):
        self.conectar_mp()
        turno = services.reservar_turno(psicologo=self.psicologo, paciente=self.paciente, inicio=self.lunes_9, reservado_por=Turno.POR_PACIENTE)
        url = reverse("agenda:mp_webhook") + f"?turno={turno.pk}&data.id=777&type=payment"
        body = json.dumps({"type": "payment", "data": {"id": "777"}})

        response = self.client.post(url, body, content_type="application/json", HTTP_X_SIGNATURE="ts=1,v1=falsa", HTTP_X_REQUEST_ID="req-1")
        self.assertEqual(response.status_code, 401)

        firma = hmac.new(b"clave-webhook", b"id:777;request-id:req-1;ts:1700000000;", hashlib.sha256).hexdigest()
        pago = {"status": "approved", "external_reference": f"turno-{turno.pk}", "transaction_amount": 15000}
        with mock.patch("apps.agenda.mercadopago._request", return_value=pago):
            response = self.client.post(
                url, body, content_type="application/json",
                HTTP_X_SIGNATURE=f"ts=1700000000,v1={firma}", HTTP_X_REQUEST_ID="req-1",
            )
        self.assertEqual(response.status_code, 200)
        turno.refresh_from_db()
        self.assertEqual(turno.estado, Turno.ESTADO_CONFIRMADO)

    def test_no_se_puede_cobrar_online_sin_conectar_mercado_pago(self):
        self.client.force_login(self.user_psicologo)
        response = self.client.post(
            reverse("agenda:cobros"),
            {"accion": "cobro", "modo_cobro": "SENA", "porcentaje_sena": 50},
        )
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "primero conectá tu cuenta de Mercado Pago")
        self.assertEqual(ConfiguracionAgenda.para(self.psicologo).modo_cobro, ConfiguracionAgenda.COBRO_NINGUNO)

    def test_conexion_oauth_guarda_el_token_cifrado(self):
        self.client.force_login(self.user_psicologo)
        response = self.client.post(reverse("agenda:mp_conectar"))
        self.assertTrue(response["Location"].startswith("https://auth.mercadopago.com.ar/authorization?"))
        state = self.client.session["mp_oauth_state"]

        bad = self.client.get(reverse("agenda:mp_callback"), {"code": "abc", "state": "otro"})
        self.assertRedirects(bad, reverse("agenda:cobros"), fetch_redirect_response=False)
        self.assertFalse(ConfiguracionAgenda.para(self.psicologo).mp_conectado)

        self.client.post(reverse("agenda:mp_conectar"))
        state = self.client.session["mp_oauth_state"]
        token = {"access_token": "APP_USR-nuevo", "refresh_token": "TG-x", "user_id": 42, "expires_in": 15552000}
        with mock.patch("apps.agenda.mercadopago._request", return_value=token):
            self.client.get(reverse("agenda:mp_callback"), {"code": "abc", "state": state})
        config = ConfiguracionAgenda.para(self.psicologo)
        self.assertTrue(config.mp_conectado)
        self.assertEqual(config.mp_access_token, "APP_USR-nuevo")
        self.assertNotIn("APP_USR-nuevo", config.mp_access_token_cifrado)

    def test_cifrado_ida_y_vuelta(self):
        cifrado = crypto.encrypt("secreto")
        self.assertNotEqual(cifrado, "secreto")
        self.assertEqual(crypto.decrypt(cifrado), "secreto")
        self.assertEqual(crypto.decrypt("basura"), "")


class ValorSesionDesdeDisponibilidadTests(TestCase):
    def test_psicologo_carga_el_valor_desde_mis_horarios_y_cobro(self):
        from datetime import date as _date

        from apps.parametro.models import Estado, Rama

        activo = Estado.objects.create(dsc_estado="ACTIVO", flg_activo=True)
        rama = Rama.objects.create(dsc_rama="CLINICA", flg_activo=True)
        psicologo = Psicologo.objects.create(
            nombres="Valor Test", email="valor@example.com", dni=31000001, cuil=20310000019,
            fch_nacimiento=_date(1988, 1, 1), id_estado=activo, id_rama=rama, titulo="x.pdf",
        )
        user = get_user_model().objects.create_user("31000001", "valor@example.com", "ClaveSegura123")
        self.client.force_login(user)
        url = reverse("agenda:cobros")
        self.assertContains(self.client.get(url), "Valor de tu sesión")
        response = self.client.post(url, {"accion": "valor", "valor_sesion_base": "28000"})
        self.assertRedirects(response, url, fetch_redirect_response=False)
        psicologo.refresh_from_db()
        self.assertEqual(psicologo.valor_sesion_base, 28000)


class PantallasDeAgendaTests(AgendaBaseTestCase):
    def test_reglas_de_la_agenda_se_guardan(self):
        self.client.force_login(self.user_psicologo)
        url = reverse("agenda:reglas")
        response = self.client.post(url, {"duracion_minutos": 45, "anticipacion_horas": 6, "dias_a_futuro": 60,
                                          "cancelacion_horas": 12, "recordatorio_horas": 48})
        self.assertRedirects(response, url, fetch_redirect_response=False)
        config = ConfiguracionAgenda.para(self.psicologo)
        self.assertEqual((config.duracion_minutos, config.dias_a_futuro, config.recordatorio_horas), (45, 60, 48))

    def test_horarios_agrega_una_franja(self):
        self.client.force_login(self.user_psicologo)
        url = reverse("agenda:horarios")
        response = self.client.post(url, {"dia_semana": 2, "hora_inicio": "15:00", "hora_fin": "18:00", "modalidad": "VIRTUAL"})
        self.assertRedirects(response, url, fetch_redirect_response=False)
        self.assertTrue(FranjaHoraria.objects.filter(psicologo=self.psicologo, dia_semana=2).exists())

    def test_direccion_vieja_lleva_a_horarios(self):
        self.client.force_login(self.user_psicologo)
        self.assertRedirects(self.client.get(reverse("agenda:disponibilidad")), reverse("agenda:horarios"), fetch_redirect_response=False)

    def test_menu_lateral_del_psicologo_tiene_los_modulos(self):
        self.client.force_login(self.user_psicologo)
        response = self.client.get(reverse("agenda:agenda"))
        for nombre in ("Calendario", "Horarios", "Cobros", "Reglas de la agenda", "Resumen de obras sociales"):
            self.assertContains(response, nombre)
        for ruta in ("agenda:horarios", "agenda:cobros", "agenda:reglas", "agenda:resumen_obras_sociales"):
            self.assertContains(response, reverse(ruta))

    def test_agenda_no_tiene_submenu_y_sus_secciones_son_calendario_reglas_y_resumen(self):
        self.client.force_login(self.user_psicologo)
        html = self.client.get(reverse("agenda:agenda")).content.decode()
        self.assertNotIn('class="admin-nav-group"', html)
        subnav = html.split('class="ag-subnav"', 1)[1].split("</nav>", 1)[0]
        self.assertIn(reverse("agenda:reglas"), subnav)
        self.assertIn(reverse("agenda:resumen_obras_sociales"), subnav)
        self.assertNotIn(reverse("agenda:horarios"), subnav)
        self.assertNotIn(reverse("agenda:cobros"), subnav)

    def test_paciente_no_entra_a_las_pantallas_del_psicologo(self):
        self.client.force_login(self.user_paciente)
        for ruta in ("agenda:horarios", "agenda:cobros", "agenda:reglas"):
            self.assertEqual(self.client.get(reverse(ruta)).status_code, 403)
