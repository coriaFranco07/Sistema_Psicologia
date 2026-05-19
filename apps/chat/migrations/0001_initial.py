import django.db.models.deletion
import django.utils.timezone
from django.conf import settings
from django.db import migrations, models


class Migration(migrations.Migration):
    initial = True

    dependencies = [
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
        ("parametro", "0006_actualizar_ciclos_vida"),
        ("usuario", "0019_pendientes_estado_fk"),
    ]

    operations = [
        migrations.CreateModel(
            name="ChatConversation",
            fields=[
                (
                    "id_chat_conversation",
                    models.AutoField(
                        db_column="id_chat_conversation",
                        primary_key=True,
                        serialize=False,
                    ),
                ),
                (
                    "ultima_interaccion",
                    models.DateTimeField(
                        default=django.utils.timezone.now,
                        verbose_name="Ultima interaccion",
                    ),
                ),
                ("fch_creacion", models.DateTimeField(auto_now_add=True)),
                ("fch_actualizacion", models.DateTimeField(auto_now=True)),
                (
                    "id_estado",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.RESTRICT,
                        related_name="chat_conversations",
                        to="parametro.estado",
                        verbose_name="Estado",
                    ),
                ),
                (
                    "id_paciente",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.CASCADE,
                        related_name="chat_conversations",
                        to="usuario.paciente",
                        verbose_name="Paciente",
                    ),
                ),
                (
                    "id_psicologo",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.CASCADE,
                        related_name="chat_conversations",
                        to="usuario.psicologo",
                        verbose_name="Psicologo",
                    ),
                ),
            ],
            options={
                "verbose_name": "Conversacion",
                "verbose_name_plural": "Conversaciones",
                "ordering": ("-ultima_interaccion", "-id_chat_conversation"),
            },
        ),
        migrations.CreateModel(
            name="ChatMessage",
            fields=[
                (
                    "id_chat_message",
                    models.AutoField(
                        db_column="id_chat_message",
                        primary_key=True,
                        serialize=False,
                    ),
                ),
                ("contenido", models.TextField(max_length=4000, verbose_name="Mensaje")),
                (
                    "enviado_en",
                    models.DateTimeField(auto_now_add=True, verbose_name="Enviado en"),
                ),
                (
                    "id_conversation",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.CASCADE,
                        related_name="messages",
                        to="chat.chatconversation",
                        verbose_name="Conversacion",
                    ),
                ),
                (
                    "sender_user",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.CASCADE,
                        related_name="chat_messages",
                        to=settings.AUTH_USER_MODEL,
                        verbose_name="Usuario emisor",
                    ),
                ),
            ],
            options={
                "verbose_name": "Mensaje",
                "verbose_name_plural": "Mensajes",
                "ordering": ("enviado_en", "id_chat_message"),
            },
        ),
        migrations.AddConstraint(
            model_name="chatconversation",
            constraint=models.UniqueConstraint(
                fields=("id_psicologo", "id_paciente"),
                name="uniq_chat_conversation_psicologo_paciente",
            ),
        ),
    ]
