from django.contrib import admin

from .models import BajaWhatsApp, Cobro, ConfiguracionAgenda, FranjaHoraria, MensajeWhatsApp, Turno


@admin.register(Turno)
class TurnoAdmin(admin.ModelAdmin):
    list_display = ("inicio", "psicologo", "paciente", "estado", "pago_estado", "modalidad")
    list_filter = ("estado", "pago_estado", "modalidad")
    search_fields = ("psicologo__nombres", "paciente__nombres", "paciente__dni")
    date_hierarchy = "inicio"
    raw_id_fields = ("psicologo", "paciente")
    readonly_fields = ("mp_preference_id", "mp_init_point", "mp_payment_id", "creado_en", "actualizado_en")


@admin.register(Cobro)
class CobroAdmin(admin.ModelAdmin):
    list_display = ("fecha", "turno", "monto", "medio", "devuelto_en")
    list_filter = ("medio",)
    raw_id_fields = ("turno",)


@admin.register(MensajeWhatsApp)
class MensajeWhatsAppAdmin(admin.ModelAdmin):
    list_display = ("creado_en", "psicologo", "turno", "estado")
    list_filter = ("estado",)
    raw_id_fields = ("psicologo", "turno")


@admin.register(BajaWhatsApp)
class BajaWhatsAppAdmin(admin.ModelAdmin):
    list_display = ("telefono", "creada_en")
    search_fields = ("telefono",)


@admin.register(FranjaHoraria)
class FranjaHorariaAdmin(admin.ModelAdmin):
    list_display = ("psicologo", "dia_semana", "hora_inicio", "hora_fin", "modalidad", "activa")
    list_filter = ("dia_semana", "modalidad", "activa")
    raw_id_fields = ("psicologo",)


@admin.register(ConfiguracionAgenda)
class ConfiguracionAgendaAdmin(admin.ModelAdmin):
    list_display = ("psicologo", "duracion_minutos", "modo_cobro", "mp_conectado")
    raw_id_fields = ("psicologo",)
    # Los tokens cifrados no se muestran ni se editan desde el admin.
    exclude = ("mp_access_token_cifrado", "mp_refresh_token_cifrado")
    readonly_fields = ("mp_user_id", "mp_token_expira", "mp_conectado_en")

    @admin.display(boolean=True, description="Mercado Pago")
    def mp_conectado(self, obj):
        return obj.mp_conectado
