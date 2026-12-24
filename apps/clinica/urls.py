from django.urls import path

from . import descarga, views

app_name = "clinica"

urlpatterns = [
    # Psicologo
    path("", views.InicioView.as_view(), name="inicio"),
    path("mis-datos/", descarga.DescargarTodoView.as_view(), name="descargar_todo"),
    path("historia/<int:paciente_pk>/", views.HistoriaView.as_view(), name="historia"),
    path("historia/<int:paciente_pk>/ficha/", views.FichaView.as_view(), name="ficha"),
    path("historia/<int:paciente_pk>/notas/nueva/", views.NotaNuevaView.as_view(), name="nota_nueva"),
    path("historia/<int:paciente_pk>/alta/", views.AltaView.as_view(), name="alta"),
    path("historia/<int:paciente_pk>/accesos/", views.AccesosView.as_view(), name="accesos"),
    path("historia/<int:paciente_pk>/pdf/", views.HistoriaPdfView.as_view(), name="historia_pdf"),
    path("historia/<int:paciente_pk>/evaluacion/", views.EvaluacionPedirView.as_view(), name="evaluacion_pedir"),
    # La historia conjunta de una pareja o familia
    path("conjunta/<int:grupo_pk>/", views.HistoriaView.as_view(), name="historia_conjunta"),
    path("conjunta/<int:grupo_pk>/ficha/", views.FichaView.as_view(), name="ficha_conjunta"),
    path("conjunta/<int:grupo_pk>/notas/nueva/", views.NotaNuevaView.as_view(), name="nota_nueva_conjunta"),
    path("conjunta/<int:grupo_pk>/alta/", views.AltaView.as_view(), name="alta_conjunta"),
    path("conjunta/<int:grupo_pk>/accesos/", views.AccesosView.as_view(), name="accesos_conjunta"),
    path("conjunta/<int:grupo_pk>/pdf/", views.HistoriaPdfView.as_view(), name="historia_pdf_conjunta"),
    path(
        "conjunta/<int:grupo_pk>/consentimiento/<int:paciente_pk>/",
        views.ConsentimientoPapelView.as_view(), name="consentimiento_papel",
    ),
    path("copias/<int:pk>/autorizo/<int:paciente_pk>/", views.CopiaAutorizadaPorEscritoView.as_view(), name="copia_por_escrito"),
    path("notas/<int:pk>/", views.NotaCorregirView.as_view(), name="nota_corregir"),
    path("copias/<int:pk>/entregar/", views.CopiaEntregarView.as_view(), name="copia_entregar"),
    path("evaluaciones/<int:pk>/", views.EvaluacionDetalleView.as_view(), name="evaluacion_detalle"),
    path("evaluaciones/<int:pk>/pdf/", views.EvaluacionPdfView.as_view(), name="evaluacion_pdf"),
    # Paciente
    path("mi-salud/", views.MiSaludView.as_view(), name="mi_salud"),
    path("mi-salud/copia/<int:psicologo_pk>/", views.CopiaPedirView.as_view(), name="copia_pedir"),
    path("mi-salud/copia/<int:pk>/pdf/", views.CopiaPdfView.as_view(), name="copia_pdf"),
    path("mi-salud/copia/conjunta/<int:grupo_pk>/", views.CopiaPedirView.as_view(), name="copia_pedir_conjunta"),
    path("mi-salud/copia/<int:pk>/autorizar/", views.CopiaAutorizarView.as_view(), name="copia_autorizar"),
    path("consentimiento/conjunto/<int:grupo_pk>/", views.ConsentimientoView.as_view(), name="consentimiento_conjunto"),
    path("consentimiento/<int:psicologo_pk>/", views.ConsentimientoView.as_view(), name="consentimiento"),
    path("consentimiento/<int:pk>/revocar/", views.ConsentimientoRevocarView.as_view(), name="consentimiento_revocar"),
    path("evaluaciones/<int:pk>/responder/", views.EvaluacionResponderView.as_view(), name="evaluacion_responder"),
    # Los dos
    path("consentimiento/<int:pk>/pdf/", views.ConsentimientoPdfView.as_view(), name="consentimiento_pdf"),
]
