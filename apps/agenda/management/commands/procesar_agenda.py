from django.core.management.base import BaseCommand

from apps.agenda.precios import aplicar_aumentos
from apps.agenda import whatsapp
from apps.agenda.services import enviar_recordatorios, liberar_reservas_vencidas


class Command(BaseCommand):
    help = (
        "Libera los turnos que no se pagaron a tiempo, aplica los aumentos de precio y envia los recordatorios. "
        "Programarlo cada 10 minutos (cron en Linux o Programador de tareas en Windows)."
    )

    def handle(self, *args, **options):
        liberados = liberar_reservas_vencidas()
        aplicar_aumentos()
        enviados = enviar_recordatorios()
        por_whatsapp = whatsapp.enviar_recordatorios()
        self.stdout.write(f"Turnos liberados: {liberados}. Recordatorios enviados: {enviados}. Por WhatsApp: {por_whatsapp}.")
