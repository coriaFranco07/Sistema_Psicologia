import django.db.models.deletion
from django.db import migrations, models


class Migration(migrations.Migration):
    """Aparte de la 0002 porque PostgreSQL no cambia una tabla con datos recien tocados."""

    dependencies = [
        ("clinica", "0002_historias_conjuntas"),
    ]

    operations = [
        migrations.AlterField(
            model_name="solicitudcopia",
            name="pedida_por",
            field=models.ForeignKey(
                on_delete=django.db.models.deletion.PROTECT, related_name="copias_pedidas", to="usuario.paciente"
            ),
        ),
    ]
