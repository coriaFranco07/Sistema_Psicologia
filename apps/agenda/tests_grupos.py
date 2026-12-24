"""Sesiones de pareja y familia."""

from datetime import timedelta
from decimal import Decimal

from django.core import mail
from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from django.urls import reverse
from django.utils import timezone

from apps.parametro.models import Estado
from apps.usuario.fichas import crear_ficha
from apps.usuario.models import Grupo, GrupoMiembro, InvitacionPaciente, Paciente, Psicologo, PsicologoPaciente

from . import ausencias, calendario, cobranza, grupos, precios, services
from .models import AceptacionAusencias, Cobro, ConfiguracionAgenda, ParticipanteTurno, Turno
from .tests import AgendaBaseTestCase


class GrupoBase(AgendaBaseTestCase):
    """Marina y Juan son pareja y se atienden juntos con Laura: 90 minutos, $50.001."""

    def setUp(self):
        super().setUp()
        self.ana, self.juan = self.paciente, self.otro_paciente
        self.vinculo_juan = PsicologoPaciente.objects.create(
            id_psicologo=self.psicologo, id_paciente=self.juan, id_estado=self.activo
        )
        self.grupo = self.crear_grupo(self.ana, self.juan)
        self.client.force_login(self.user_psicologo)

    def crear_grupo(self, *personas, **datos):
        grupo = Grupo.objects.create(psicologo=self.psicologo, **{"precio_sesion": Decimal("50001"), **datos})
        for persona in personas:
            GrupoMiembro.objects.create(grupo=grupo, paciente=persona)
        return grupo


class ModeloTests(GrupoBase):
    def test_un_turno_es_de_un_paciente_o_de_un_grupo(self):
        datos = {"psicologo": self.psicologo, "inicio": self.lunes_9, "fin": self.lunes_9 + timedelta(minutes=50)}
        for quien in ({}, {"paciente": self.ana, "grupo": self.grupo}):
            with self.assertRaises(IntegrityError), transaction.atomic():
                Turno.objects.create(**datos, **quien)

    def test_sin_nombre_se_muestra_quienes_son(self):
        self.assertEqual(self.grupo.nombre_visible, "Marina Paciente y Juan Sinvinculo")
        self.grupo.nombre = "Los Pérez"
        self.assertEqual(self.grupo.nombre_visible, "Los Pérez")


class InvitacionTests(GrupoBase):
    def test_uno_no_puede_aceptar_la_invitacion_del_otro(self):
        ficha = crear_ficha(self.psicologo, Paciente(nombres="Luz Pareja", contacto_telefono="3515551234")).id_paciente
        self.crear_grupo(self.ana, ficha)
        invitacion = InvitacionPaciente.crear(psicologo=self.psicologo, ficha=ficha)
        self.client.force_login(self.user_paciente)
        respuesta = self.client.post(reverse("usuario:invitacion_aceptar", args=[invitacion.token]))
        self.assertContains(respuesta, "Esta invitación es para otra persona")
        invitacion.refresh_from_db()
        self.assertTrue(invitacion.esta_vigente)
        self.assertTrue(Paciente.objects.filter(pk=ficha.pk).exists())
        # Al que corresponde el link le sigue sirviendo, y conserva su lugar en la pareja.
        PsicologoPaciente.objects.filter(pk=self.vinculo_juan.pk).delete()
        self.client.force_login(self.user_otro_paciente)
        self.client.post(reverse("usuario:invitacion_aceptar", args=[invitacion.token]))
        self.assertEqual(GrupoMiembro.objects.filter(paciente=self.juan, hasta__isnull=True).count(), 2)
        self.assertFalse(Paciente.objects.filter(pk=ficha.pk).exists())


class AgendarTests(GrupoBase):
    def agendar(self, **datos):
        return services.reservar_turno(
            psicologo=self.psicologo, grupo=self.grupo, inicio=self.lunes_9, reservado_por=Turno.POR_PSICOLOGO, **datos
        )

    def test_dura_90_minutos_y_ocupa_ese_lugar(self):
        turno = self.agendar()
        self.assertEqual(turno.fin - turno.inicio, timedelta(minutes=90))
        for minutos in (50, 80):
            with self.assertRaises(ValidationError):
                services.reservar_turno(
                    psicologo=self.psicologo, paciente=self.ana, inicio=self.lunes_9 + timedelta(minutes=minutos),
                    reservado_por=Turno.POR_PSICOLOGO,
                )
        libres = services.horarios_disponibles(self.psicologo, desde=self.lunes_9.date(), dias=1)
        self.assertTrue(all(inicio >= turno.fin for _, horas in libres for inicio, _ in horas))
        services.reprogramar_turno(turno, inicio=self.lunes_9 + timedelta(hours=1), por=Turno.POR_PSICOLOGO)
        turno.refresh_from_db()
        self.assertEqual(turno.fin - turno.inicio, timedelta(minutes=90))

    def test_desde_la_pantalla_con_un_mail_para_cada_uno(self):
        url = reverse("agenda:turno_nuevo")
        self.assertContains(self.client.get(f"{url}?grupo={self.grupo.pk}"), f'value="g{self.grupo.pk}" selected')
        self.client.post(url, {
            "vinculo": f"g{self.grupo.pk}", "fecha": self.lunes_9.date(), "hora": "09:00", "modalidad": "VIRTUAL",
        })
        self.assertEqual(Turno.objects.get().grupo, self.grupo)
        self.assertEqual(sorted(m.to for m in mail.outbox), [["juan@example.com"], ["laura@example.com"], ["marina@example.com"]])
        self.assertContains(self.client.get(reverse("agenda:agenda")), "Marina Paciente y Juan Sinvinculo", count=1)

    def test_no_se_agenda_si_uno_ya_no_es_paciente_ni_lo_hace_un_paciente(self):
        with self.assertRaises(ValidationError):
            services.reservar_turno(
                psicologo=self.psicologo, grupo=self.grupo, inicio=self.lunes_9, reservado_por=Turno.POR_PACIENTE
            )
        PsicologoPaciente.objects.filter(pk=self.vinculo_juan.pk).delete()
        with self.assertRaises(ValidationError):
            self.agendar()

    def test_las_partes_suman_justo_y_uno_puede_pagar_todo(self):
        self.assertEqual([p.monto for p in self.agendar().partes], [Decimal("25000.50")] * 2)
        familia = self.crear_grupo(self.ana, self.juan, tipo=Grupo.FAMILIA, precio_sesion=Decimal("100"))
        tercero = crear_ficha(self.psicologo, Paciente(nombres="Luz", contacto_telefono="3515551234")).id_paciente
        GrupoMiembro.objects.create(grupo=familia, paciente=tercero)
        turno = services.reservar_turno(
            psicologo=self.psicologo, grupo=familia, inicio=self.lunes_9 + timedelta(days=1), reservado_por=Turno.POR_PSICOLOGO
        )
        self.assertEqual([p.monto for p in turno.partes], [Decimal("33.34"), Decimal("33.33"), Decimal("33.33")])
        familia.forma_pago, familia.pagador = Grupo.UNO, self.juan
        self.assertEqual(grupos.guardar(familia), 1)
        self.assertEqual([p.monto for p in Turno.objects.get(pk=turno.pk).partes], [0, 100, 0])

    def test_serie_y_sesiones_pasadas(self):
        turnos, _ = services.reservar_serie(
            psicologo=self.psicologo, grupo=self.grupo, inicio=self.lunes_9, modalidad="VIRTUAL", cada_semanas=1, cantidad=3
        )
        self.assertEqual([len(t.partes) for t in turnos], [2, 2, 2])
        self.assertEqual(len(mail.outbox), 3)
        ayer = timezone.now() - timedelta(days=1)
        services.registrar_sesiones_pasadas(
            psicologo=self.psicologo, grupo=self.grupo, inicio=ayer, estado="REALIZADO", modalidad="VIRTUAL", medio="EFECTIVO"
        )
        self.assertEqual(cobranza.deudores(self.psicologo), [])
        self.assertEqual(Cobro.objects.count(), 2)


class ConTurno(GrupoBase):
    """Con la regla de ausencias (24 h, 50 %) aceptada por los dos y una sesion conjunta."""

    def setUp(self):
        super().setUp()
        config = ConfiguracionAgenda.para(self.psicologo)
        config.ausencia_horas, config.ausencia_porcentaje = 24, 50
        config.save()
        for persona in (self.ana, self.juan):
            registro = ausencias.aceptar(self.psicologo, persona)
            AceptacionAusencias.objects.filter(pk=registro.pk).update(aceptado_en=timezone.now() - timedelta(days=60))
        Grupo.objects.filter(pk=self.grupo.pk).update(precio_sesion=50000)
        self.grupo.refresh_from_db()

    def turno(self, horas):
        inicio = timezone.now() + timedelta(hours=horas)
        turno = Turno.objects.create(
            psicologo=self.psicologo, grupo=self.grupo, inicio=inicio, fin=inicio + timedelta(minutes=90), monto_sesion=Decimal("50000")
        )
        for persona in self.grupo.personas:
            ParticipanteTurno.objects.create(turno=turno, paciente=persona)
        precios.repartir(turno)
        return Turno.objects.get(pk=turno.pk)

    def paga_ana(self):
        self.grupo.forma_pago, self.grupo.pagador = Grupo.UNO, self.ana
        self.grupo.save()

    def cargos(self, turno):
        return [p.cargo_ausencia for p in Turno.objects.get(pk=turno.pk).partes]

    def deudas(self):
        return [cobranza.deuda_de(self.psicologo, p) for p in (self.ana, self.juan)]


class NoVaTests(ConTurno):
    def test_si_avisa_uno_sigue_y_si_avisan_todos_se_cancela(self):
        turno = self.turno(72)
        ana, juan = turno.partes
        self.client.force_login(self.user_otro_paciente)
        self.client.post(reverse("agenda:no_va", args=[juan.pk]))
        turno.refresh_from_db()
        self.assertEqual(turno.estado, Turno.ESTADO_CONFIRMADO)
        self.assertEqual([m.to for m in mail.outbox], [["laura@example.com"]])
        self.client.post(reverse("agenda:va", args=[juan.pk]))
        juan.refresh_from_db()
        self.assertIsNone(juan.aviso_no_va_en)
        self.client.post(reverse("agenda:no_va", args=[juan.pk]))
        mail.outbox.clear()
        self.assertEqual(self.client.post(reverse("agenda:no_va", args=[ana.pk])).status_code, 404)
        services.avisar_no_va(ana)
        turno.refresh_from_db()
        self.assertEqual(turno.estado, Turno.ESTADO_CANCELADO)
        self.assertEqual(self.cargos(turno), [None, None])
        for mensaje in mail.outbox:
            self.assertEqual(len(mensaje.to), 1)
            if mensaje.to != ["laura@example.com"]:
                self.assertNotIn("avis", mensaje.body.lower())

    def test_en_la_agenda_se_ve_quien_aviso_y_no_se_le_recuerda(self):
        turno = self.turno(20)
        services.avisar_no_va(turno.partes[1])
        mail.outbox.clear()
        self.assertContains(self.client.get(reverse("agenda:agenda")), "Juan Sinvinculo avisó que no puede ir")
        services.enviar_recordatorios()
        self.assertEqual([m.to for m in mail.outbox], [["marina@example.com"]])
        services.enviar_recordatorios()
        self.assertEqual(len(mail.outbox), 1)


class AusenciasConjuntasTests(ConTurno):
    """Cada fila de la tabla de ausencias, pagando en partes y pagando uno solo."""

    def asistencia(self, turno, *vinieron):
        return self.client.post(
            reverse("agenda:turno_asistencia", args=[turno.pk]), {"vino": [p.pk for p in vinieron]}, follow=True
        )

    def test_si_vino_uno_se_hizo_y_cada_uno_debe_su_parte(self):
        turno = self.turno(-3)
        self.asistencia(turno, self.ana)
        turno.refresh_from_db()
        self.assertEqual((turno.estado, self.cargos(turno), self.deudas()), ("REALIZADO", [None, None], [25000, 25000]))
        self.assertEqual([p.asistio for p in turno.partes], [True, False])

    def test_no_vino_nadie(self):
        turno = self.turno(-3)
        # Ana habia avisado con tiempo.
        turno.participantes.filter(paciente=self.ana).update(aviso_no_va_en=turno.inicio - timedelta(hours=48))
        self.assertContains(self.asistencia(turno), "Sumamos $12.500")
        self.assertEqual(self.cargos(turno), [None, 12500])
        self.asistencia(turno, self.ana, self.juan)
        self.assertEqual(self.cargos(turno), [None, None])
        self.paga_ana()
        turno = self.turno(-6)
        self.asistencia(turno)
        self.assertEqual(self.cargos(turno), [25000, None])

    def test_avisaron_todos_y_uno_tarde(self):
        for paga_uno, esperado in ((False, [None, 12500]), (True, [25000, None])):
            if paga_uno:
                self.paga_ana()
            turno = self.turno(10 if paga_uno else 6)
            turno.participantes.filter(paciente=self.ana).update(aviso_no_va_en=turno.inicio - timedelta(hours=48))
            services.avisar_no_va(turno.partes[1])
            self.assertEqual(self.cargos(turno), esperado)

    def test_el_psicologo_marca_quien_aviso_tarde(self):
        turno = self.turno(6)
        url = reverse("agenda:cancelo_tarde", args=[turno.pk])
        self.assertContains(self.client.post(url, follow=True), "Marcá quién avisó tarde")
        self.client.post(url, {"tarde": [self.juan.pk]})
        self.assertEqual(self.cargos(turno), [None, 12500])

    def test_si_cancela_el_psicologo_o_no_acepto_la_regla_no_se_cobra(self):
        turno = self.turno(6)
        services.cancelar_turno(turno, por=Turno.POR_PSICOLOGO)
        self.assertEqual(self.cargos(turno), [None, None])
        AceptacionAusencias.objects.filter(paciente=self.juan).delete()
        turno = self.turno(-3)
        self.asistencia(turno)
        self.assertEqual(self.cargos(turno), [12500, None])


class PlataTests(ConTurno):
    def setUp(self):
        super().setUp()
        self.sesion = self.turno(-3)
        services.marcar_asistencia(self.sesion, vinieron=[self.ana.pk, self.juan.pk])
        self.de_ana, self.de_juan = Turno.objects.get(pk=self.sesion.pk).partes

    def test_el_pago_de_una_no_baja_la_deuda_del_otro(self):
        self.client.post(
            reverse("agenda:parte_turno_pago_externo", args=[self.de_ana.pk]), {"monto": "25000", "medio": "EFECTIVO"}
        )
        self.assertEqual(self.deudas(), [0, 25000])
        self.assertEqual([d["paciente"] for d in cobranza.deudores(self.psicologo)], [self.juan])
        with self.assertRaises(ValidationError):
            cobranza.registrar_pago_externo(self.sesion, medio="EFECTIVO")
        cobranza.registrar_pago_del_paciente(self.psicologo, self.juan, monto=Decimal("10000"), medio="EFECTIVO")
        self.assertEqual(self.deudas(), [0, 15000])
        for url in ("agenda", "historial", "cuentas"):
            self.assertEqual(self.client.get(reverse(f"agenda:{url}")).status_code, 200)
        self.assertContains(self.client.get(reverse("agenda:cuenta", args=[self.juan.pk])), "Su parte de la sesión de pareja")
        self.assertContains(self.client.get(reverse("agenda:grupo", args=[self.grupo.pk])), "Debe $15.000")

    def test_a_la_que_no_paga_no_le_aparece_deuda(self):
        self.paga_ana()
        turno = self.turno(-30)
        services.marcar_asistencia(turno, vinieron=[self.ana.pk])
        self.assertEqual(self.deudas(), [75000, 25000])

    def test_un_aumento_no_toca_los_turnos_con_pagos(self):
        Psicologo.objects.filter(pk=self.psicologo.pk).update(valor_sesion_base=30000)
        pagado, libre = self.turno(24 * 20), self.turno(24 * 21)
        cobranza.registrar_pago_externo(pagado.partes[0], medio="EFECTIVO")
        precios.programar_aumento(
            Psicologo.objects.get(pk=self.psicologo.pk), porcentaje=Decimal("10"), desde=timezone.localdate() + timedelta(days=1),
            incluye_propios=True,
        )
        self.assertEqual([p.monto for p in Turno.objects.get(pk=pagado.pk).partes], [25000, 25000])
        self.assertEqual([p.monto for p in Turno.objects.get(pk=libre.pk).partes], [27500, 27500])

    def test_cambiar_cuanto_paga_cada_uno(self):
        url = reverse("agenda:turno_monto", args=[self.sesion.pk])
        self.assertContains(self.client.get(url), "Juan Sinvinculo ($)")
        self.client.post(url, {str(self.ana.pk): "10000", str(self.juan.pk): "30000"})
        self.sesion.refresh_from_db()
        self.assertEqual((self.sesion.monto_sesion, self.deudas()), (40000, [10000, 30000]))

    def test_uno_no_ve_nada_de_la_otra(self):
        cobranza.registrar_pago_externo(self.de_ana, medio="EFECTIVO")
        self.turno(48)
        precios.cambiar_partes(self.sesion, {self.ana.pk: Decimal("25000"), self.juan.pk: Decimal("777")})
        self.client.force_login(self.user_otro_paciente)
        self.assertEqual(self.client.get(reverse("agenda:parte_recibo", args=[self.de_ana.pk])).status_code, 404)
        self.assertEqual(self.client.get(reverse("agenda:recibo", args=[self.sesion.pk])).status_code, 404)
        self.assertEqual(self.client.get(reverse("agenda:grupo", args=[self.grupo.pk])).status_code, 403)
        pagina = self.client.get(reverse("agenda:mis_turnos"))
        self.assertContains(pagina, "con Marina Paciente")
        for ajeno in ("marina@example.com", "40000001", "50.000", "50000"):
            self.assertNotContains(pagina, ajeno)
        self.assertEqual(self.client.get(reverse("panel_paciente")).status_code, 200)
        self.client.force_login(self.user_paciente)
        recibo = self.client.get(reverse("agenda:parte_recibo", args=[self.de_ana.pk]))
        self.assertEqual(recibo["Content-Type"], "application/pdf")

    def test_constancia_solo_si_vino(self):
        services.marcar_asistencia(self.sesion, vinieron=[self.ana.pk])
        mes = f"?mes={timezone.localtime(self.sesion.inicio):%Y-%m}"
        pagina = self.client.get(reverse("agenda:constancia", args=[self.vinculo.pk]) + mes)
        self.assertEqual(len(pagina.context["turnos"]), 1)
        self.assertNotContains(pagina, "Juan")
        pagina = self.client.get(reverse("agenda:constancia", args=[self.vinculo_juan.pk]) + mes)
        self.assertEqual(len(pagina.context["turnos"]), 0)


class GrupoPantallasTests(ConTurno):
    def test_crear_pide_dos_para_una_pareja_y_que_lo_hayan_hablado(self):
        datos = {
            "tipo": "PAREJA", "integrantes": [self.ana.pk, self.juan.pk], "duracion_minutos": 60, "precio_sesion": "40000",
            "forma_pago": "UNO", "pagador": self.juan.pk, "acordado": "on",
        }
        url = reverse("agenda:grupo_nuevo")
        self.assertEqual(self.client.get(url).status_code, 200)
        self.assertContains(self.client.post(url, {**datos, "integrantes": [self.ana.pk]}), "Una pareja son dos personas")
        self.assertContains(self.client.post(url, {**datos, "acordado": ""}), "hablalo con todos")
        self.assertContains(self.client.post(url, {**datos, "pagador": ""}), "Elegí cuál de ellos paga")
        self.assertEqual(Grupo.objects.count(), 1)
        self.client.post(url, datos)
        self.assertCountEqual(Grupo.objects.first().personas, [self.ana, self.juan])
        self.assertContains(self.client.get(reverse("agenda:grupos")), "Juan Sinvinculo y Marina Paciente")

    def test_editar_cambia_solo_lo_agendado_sin_pagar(self):
        hecha, futura = self.turno(-3), self.turno(72)
        services.marcar_asistencia(hecha, vinieron=[self.ana.pk])
        url = reverse("agenda:grupo_editar", args=[self.grupo.pk])
        self.assertEqual(self.client.get(url).status_code, 200)
        self.client.post(url, {"nombre": "Los Pérez", "duracion_minutos": 90, "precio_sesion": "60000", "forma_pago": "PARTES"})
        self.assertEqual([p.monto for p in Turno.objects.get(pk=futura.pk).partes], [30000, 30000])
        self.assertEqual([p.monto for p in Turno.objects.get(pk=hecha.pk).partes], [25000, 25000])

    def test_se_llega_desde_mis_pacientes(self):
        self.assertContains(self.client.get(reverse("usuario:psicologo_paciente_list")), reverse("agenda:grupos"))

    def test_otro_psicologo_no_entra(self):
        self.client.force_login(self.user_otro_psicologo)
        for nombre in ("grupo", "grupo_editar"):
            self.assertEqual(self.client.get(reverse(f"agenda:{nombre}", args=[self.grupo.pk])).status_code, 404)

    def test_si_se_va_uno_de_la_pareja_se_cancela_lo_que_falta(self):
        turno = self.turno(72)
        self.client.post(reverse("agenda:grupo_sacar", args=[self.grupo.pk, self.juan.pk]))
        self.grupo.refresh_from_db()
        turno.refresh_from_db()
        self.assertFalse(self.grupo.activo)
        self.assertEqual((turno.estado, self.cargos(turno)), ("CANCELADO", [None, None]))

    def test_si_se_va_uno_de_la_familia_los_demas_siguen(self):
        Estado.objects.create(dsc_estado="INACTIVO", flg_activo=True)
        luz = crear_ficha(self.psicologo, Paciente(nombres="Luz", contacto_telefono="3515551234")).id_paciente
        GrupoMiembro.objects.create(grupo=self.grupo, paciente=luz)
        Grupo.objects.filter(pk=self.grupo.pk).update(tipo=Grupo.FAMILIA)
        turno = self.turno(72)
        cobranza.registrar_pago_externo(turno.partes[1], medio="EFECTIVO")
        # Con un pago adelantado no se puede ir, tampoco terminando el vinculo.
        fin = reverse("usuario:psicologo_paciente_deactivate", args=[self.vinculo_juan.pk])
        self.assertContains(self.client.post(fin, follow=True), "Devolvele el dinero")
        self.assertIsNotNone(services.vinculo_activo(self.psicologo, self.juan))
        cobranza.borrar_cobro(Cobro.objects.get())
        self.client.post(fin)
        self.assertIsNone(services.vinculo_activo(self.psicologo, self.juan))
        turno = Turno.objects.get(pk=turno.pk)
        self.assertEqual((turno.estado, [p.monto for p in turno.partes]), ("CONFIRMADO", [25000, 25000]))

    def test_no_se_va_la_que_paga_sin_elegir_otro(self):
        luz = crear_ficha(self.psicologo, Paciente(nombres="Luz", contacto_telefono="3515551234")).id_paciente
        GrupoMiembro.objects.create(grupo=self.grupo, paciente=luz)
        self.paga_ana()
        respuesta = self.client.post(reverse("agenda:grupo_sacar", args=[self.grupo.pk, self.ana.pk]), follow=True)
        self.assertContains(respuesta, "Primero elegí quién paga ahora")

    def test_calendario_solo_iniciales(self):
        self.turno(72)
        texto = calendario.generar(self.psicologo)
        self.assertIn("M.P. y J.S.", texto)
        self.assertNotIn("Marina", texto)


class TerminarAntesTests(ConTurno):
    """Desde que empieza la sesion se puede marcar, sin esperar a la hora de fin."""

    def individual(self, horas):
        inicio = timezone.now() + timedelta(hours=horas)
        return Turno.objects.create(
            psicologo=self.psicologo, paciente=self.ana, inicio=inicio, fin=inicio + timedelta(minutes=50)
        )

    def test_en_curso_se_puede_marcar(self):
        for turno, datos, estado in (
            (self.individual(-0.5), {"estado": "REALIZADO"}, "REALIZADO"),
            (self.individual(-0.4), {"estado": "AUSENTE"}, "AUSENTE"),
            (self.turno(-0.5), {"vino": [self.ana.pk]}, "REALIZADO"),
        ):
            url = reverse("agenda:turno_asistencia", args=[turno.pk])
            self.assertContains(self.client.get(reverse("agenda:agenda")), url)
            self.client.post(url, datos)
            self.assertEqual(Turno.objects.get(pk=turno.pk).estado, estado)
            self.assertNotContains(self.client.get(reverse("agenda:agenda")), url)

    def test_antes_de_empezar_no(self):
        for turno, datos in ((self.individual(1), {"estado": "REALIZADO"}), (self.turno(3), {"vino": [self.ana.pk]})):
            url = reverse("agenda:turno_asistencia", args=[turno.pk])
            self.assertNotContains(self.client.get(reverse("agenda:agenda")), url)
            self.client.post(url, datos)
            self.assertEqual(Turno.objects.get(pk=turno.pk).estado, Turno.ESTADO_CONFIRMADO)
