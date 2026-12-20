from django import forms
from django.contrib.auth import authenticate, get_user_model
from django.contrib.auth.forms import AuthenticationForm
from django.core.exceptions import ValidationError

from apps.usuario.models import Paciente, Psicologo

from .auth_utils import user_has_inactive_profile


def resolve_login_identifier(identifier):
    """Permite entrar con DNI (username) o con el email del perfil.

    Si el texto parece un email y coincide con un psicologo/paciente (o con un
    unico usuario), devuelve el username real. Si no, devuelve el texto tal cual
    para que falle como cualquier credencial invalida (sin revelar si existe).
    """
    identifier = (identifier or "").strip()
    if "@" not in identifier:
        return identifier

    for model in (Psicologo, Paciente):
        perfil = model.objects.filter(email__iexact=identifier).first()
        if perfil is not None:
            return str(perfil.dni)

    user_model = get_user_model()
    matches = list(user_model._default_manager.filter(email__iexact=identifier)[:2])
    if len(matches) == 1:
        return getattr(matches[0], user_model.USERNAME_FIELD)
    return identifier


class LoginForm(AuthenticationForm):
    error_messages = {
        **AuthenticationForm.error_messages,
        "inactive_profile": (
            "Tu cuenta esta inactiva. Comunicate con administracion para volver a habilitarla."
        ),
    }

    username = forms.CharField(
        label="",
        widget=forms.TextInput(
            attrs={
                "class": "login-input",
                "placeholder": "DNI o email",
                "autocomplete": "username",
            }
        ),
    )
    password = forms.CharField(
        label="",
        widget=forms.PasswordInput(
            attrs={
                "class": "login-input",
                "placeholder": "Ingresa tu contraseña",
                "autocomplete": "current-password",
            }
        ),
    )
    remember_me = forms.BooleanField(required=False, label="Recordarme")

    def clean(self):
        username = resolve_login_identifier(self.cleaned_data.get("username"))
        password = self.cleaned_data.get("password")

        if username and password:
            self.user_cache = authenticate(
                self.request,
                username=username,
                password=password,
            )
            if self.user_cache is None:
                user_model = get_user_model()
                raw_user = user_model._default_manager.filter(
                    **{user_model.USERNAME_FIELD: username}
                ).first()
                if raw_user and raw_user.check_password(password) and user_has_inactive_profile(
                    raw_user
                ):
                    raise ValidationError(
                        self.error_messages["inactive_profile"],
                        code="inactive_profile",
                    )
                raise self.get_invalid_login_error()

            self.confirm_login_allowed(self.user_cache)

        return self.cleaned_data
