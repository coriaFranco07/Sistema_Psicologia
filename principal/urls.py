from django.conf import settings
from django.conf.urls.static import static
from django.contrib import admin
from django.contrib.auth import views as auth_views
from django.contrib.auth.views import LogoutView
from django.views.generic import TemplateView
from django.urls import include, path, re_path

from .media import media_protegida
from .views import AppInicioView, PanelAdminView, PanelPacienteView, PanelPsicologoView, StyledLoginView


urlpatterns = [
    path("", TemplateView.as_view(template_name="inicio.html"), name="home"),
    path("app/", AppInicioView.as_view(), name="app_inicio"),
    path(
        "manifest.webmanifest",
        TemplateView.as_view(template_name="pwa/manifest.webmanifest", content_type="application/manifest+json"),
        name="manifest",
    ),
    path(
        "sw.js",
        TemplateView.as_view(template_name="pwa/sw.js", content_type="application/javascript"),
        name="service_worker",
    ),
    path("sin-conexion/", TemplateView.as_view(template_name="pwa/sin_conexion.html"), name="sin_conexion"),
    path("terminos/", TemplateView.as_view(template_name="legal/terminos.html"), name="terminos"),
    path("privacidad/", TemplateView.as_view(template_name="legal/privacidad.html"), name="privacidad"),
    path("login/", StyledLoginView.as_view(), name="login"),
    path("logout/", LogoutView.as_view(next_page="login"), name="logout"),
    path(
        "recuperar-contrasena/",
        auth_views.PasswordResetView.as_view(
            template_name="registration/password_reset_form.html",
            email_template_name="registration/password_reset_email.txt",
            subject_template_name="registration/password_reset_subject.txt",
        ),
        name="password_reset",
    ),
    path(
        "recuperar-contrasena/enviado/",
        auth_views.PasswordResetDoneView.as_view(
            template_name="registration/password_reset_done.html"
        ),
        name="password_reset_done",
    ),
    path(
        "restablecer-contrasena/<uidb64>/<token>/",
        auth_views.PasswordResetConfirmView.as_view(
            template_name="registration/password_reset_confirm.html"
        ),
        name="password_reset_confirm",
    ),
    path(
        "restablecer-contrasena/listo/",
        auth_views.PasswordResetCompleteView.as_view(
            template_name="registration/password_reset_complete.html"
        ),
        name="password_reset_complete",
    ),
    path("panel-admin/", PanelAdminView.as_view(), name="panel_admin"),
    path("panel-psicologo/", PanelPsicologoView.as_view(), name="panel_psicologo"),
    path("panel-paciente/", PanelPacienteView.as_view(), name="panel_paciente"),
    path("admin/", admin.site.urls),
    path("chat/", include(("apps.chat.urls", "chat"), namespace="chat")),
    path("avisos/", include(("apps.avisos.urls", "avisos"), namespace="avisos")),
    path("agenda/", include(("apps.agenda.urls", "agenda"), namespace="agenda")),
    path("clinica/", include(("apps.clinica.urls", "clinica"), namespace="clinica")),
    path("", include(("apps.usuario.urls", "usuario"), namespace="usuario")),
]

# Fotos y titulos: siempre pasan por el control de acceso (tambien en produccion).
urlpatterns += [re_path(r"^media/(?P<path>.+)$", media_protegida, name="media_protegida")]

if settings.DEBUG:
    urlpatterns += static(settings.STATIC_URL, document_root=settings.STATICFILES_DIRS[0])
