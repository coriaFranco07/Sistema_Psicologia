from django.urls import path

from . import views, views_cuentas, views_facturas

app_name = "agenda"

urlpatterns = [
    # Psicologo
    path("", views.AgendaView.as_view(), name="agenda"),
    path("historial/", views.HistorialView.as_view(), name="historial"),
    path("disponibilidad/", views.DisponibilidadView.as_view(), name="disponibilidad"),
    path("disponibilidad/<int:pk>/eliminar/", views.FranjaEliminarView.as_view(), name="franja_eliminar"),
    path("horarios/", views.HorariosView.as_view(), name="horarios"),
    path("cobros/", views.CobrosView.as_view(), name="cobros"),
    path("reglas/", views.ReglasAgendaView.as_view(), name="reglas"),
    path("turnos/nuevo/", views.TurnoNuevoPsicologoView.as_view(), name="turno_nuevo"),
    path("turnos/pasados/", views.SesionPasadaView.as_view(), name="sesion_pasada"),
    path("bloqueos/<int:pk>/eliminar/", views.BloqueoEliminarView.as_view(), name="bloqueo_eliminar"),
    path("turnos/<int:pk>/editar/", views.TurnoEditarView.as_view(), name="turno_editar"),
    path("turnos/<int:pk>/recibo/", views.ReciboPagoView.as_view(), name="recibo"),
    path("calendario/<str:token>.ics", views.CalendarioView.as_view(), name="calendario_ics"),
    path("turnos/<int:pk>/cancelar/", views.TurnoCancelarPsicologoView.as_view(), name="turno_cancelar"),
    path("turnos/<int:pk>/asistencia/", views.TurnoAsistenciaView.as_view(), name="turno_asistencia"),
    path("turnos/<int:pk>/pago-externo/", views.TurnoPagoExternoView.as_view(), name="turno_pago_externo"),
    path("turnos/<int:pk>/devuelto/", views_cuentas.TurnoDevueltoView.as_view(), name="turno_devuelto"),
    path("turnos/<int:pk>/monto/", views_cuentas.TurnoMontoView.as_view(), name="turno_monto"),
    path("cuentas/", views_cuentas.CuentasView.as_view(), name="cuentas"),
    path("cuentas/<int:paciente_pk>/", views_cuentas.CuentaPacienteView.as_view(), name="cuenta"),
    path("facturas/", views_facturas.FacturasView.as_view(), name="facturas"),
    path("facturas/datos/", views_facturas.DatosFacturacionView.as_view(), name="facturacion_datos"),
    path("facturas/<int:pk>/pdf/", views_facturas.FacturaPdfView.as_view(), name="factura_pdf"),
    path("facturas/<int:pk>/anular/", views_facturas.FacturaAnularView.as_view(), name="factura_anular"),
    path("facturas/<int:pk>/reintentar/", views_facturas.FacturaReintentarView.as_view(), name="factura_reintentar"),
    path("turnos/<int:pk>/facturar/", views_facturas.FacturarView.as_view(), name="facturar"),
    path("cobros/<int:pk>/borrar/", views_cuentas.CobroBorrarView.as_view(), name="cobro_borrar"),
    path("obras-sociales/", views.ResumenObrasSocialesView.as_view(), name="resumen_obras_sociales"),
    path("constancia/<int:vinculo_pk>/", views.ConstanciaSesionesView.as_view(), name="constancia"),
    path("mercadopago/conectar/", views.MercadoPagoConectarView.as_view(), name="mp_conectar"),
    path("mercadopago/callback/", views.MercadoPagoCallbackView.as_view(), name="mp_callback"),
    path("mercadopago/desconectar/", views.MercadoPagoDesconectarView.as_view(), name="mp_desconectar"),
    path("mercadopago/webhook/", views.MercadoPagoWebhookView.as_view(), name="mp_webhook"),
    path("whatsapp/webhook/", views.WhatsAppWebhookView.as_view(), name="whatsapp_webhook"),
    path("google/conectar/", views.GoogleConectarView.as_view(), name="google_conectar"),
    path("google/callback/", views.GoogleCallbackView.as_view(), name="google_callback"),
    path("google/desconectar/", views.GoogleDesconectarView.as_view(), name="google_desconectar"),
    # Paciente
    path("mis-turnos/", views.MisTurnosView.as_view(), name="mis_turnos"),
    path("reservar/<int:psicologo_pk>/", views.ReservarTurnoView.as_view(), name="reservar"),
    path("mis-turnos/<int:pk>/pagar/", views.TurnoPagarView.as_view(), name="turno_pagar"),
    path("mis-turnos/<int:pk>/cancelar/", views.TurnoCancelarPacienteView.as_view(), name="turno_cancelar_paciente"),
    path("mis-turnos/<int:pk>/cambiar/", views.TurnoReprogramarPacienteView.as_view(), name="turno_reprogramar"),
    path("pago/retorno/", views.PagoRetornoView.as_view(), name="pago_retorno"),
]
