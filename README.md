# Sistema Psicología (MenteClara)

Plataforma web Django que conecta psicólogos y pacientes: alta por solicitud o invitación, perfil profesional, chat en tiempo real y notificaciones por email.

## Puesta en marcha (desarrollo)

```bash
python -m venv venv && source venv/bin/activate     # en Windows: venv\Scripts\activate
pip install -r requirements.txt
cp .env.example .env                                  # y completá los valores
```

En `.env` para desarrollo local alcanza con:

```
DJANGO_DEBUG=true
DJANGO_SECRET_KEY=cualquier-valor-largo-para-desarrollo
```

> Sin `DJANGO_DEBUG=true` el proyecto arranca en modo producción: exige `DJANGO_SECRET_KEY`, HTTPS y cookies seguras.

```bash
python manage.py migrate
python manage.py seed_estados        # crea ACTIVO / INACTIVO / PENDIENTE / APROBADO / RECHAZADO
python manage.py createsuperuser     # el admin es is_staff / is_superuser
uvicorn principal.asgi:application --reload   # ASGI: necesario para el chat (/ws/chat/...)
```

`python manage.py runserver` sirve todo **menos** el chat en tiempo real.

## Tests

```bash
python manage.py test
```

## Producción (resumen)

- Variables obligatorias: `DJANGO_SECRET_KEY`, `DJANGO_ALLOWED_HOSTS`, `DJANGO_CSRF_TRUSTED_ORIGINS`, `WEBSOCKET_ALLOWED_ORIGINS`, `SITE_URL`.
- Detrás de un proxy que termina HTTPS: `DJANGO_BEHIND_PROXY=true`.
- Base de datos: `DATABASE_URL=postgres://usuario:clave@host:5432/base` (SQLite solo para desarrollo).
- El registro de conexiones del chat es en memoria: correr **un solo proceso** ASGI hasta migrar a Redis.
- Los archivos de `media/` (fotos y títulos) solo se sirven con `DEBUG=true`; en producción hay que servirlos desde el proxy o un storage con acceso restringido.

## Agenda, obras sociales y pagos

- **Obras sociales**: cada psicólogo indica en su perfil si atiende particular, si da factura para reintegro y qué obras sociales o prepagas acepta. El paciente puede filtrar por cobertura en "Encontrar psicólogo". Por paciente se carga la modalidad de pago, el afiliado, el coseguro y las sesiones autorizadas.
- **Turnos** (`/agenda/`): el psicólogo arma sus horarios semanales y el paciente vinculado reserva solo. Desde la agenda se marca la asistencia, se cancelan turnos y se registran pagos por fuera del sistema. También genera un resumen mensual por obra social (CSV) y una constancia de sesiones para reintegros.
- **Recordatorios**: `python manage.py procesar_agenda` manda los recordatorios por mail y libera las reservas que no se pagaron. En producción va en cron cada 10 minutos.
- **Mercado Pago** (opcional): cada psicólogo conecta su propia cuenta y la plata le llega directo a él. Puede cobrar una seña o la sesión completa al reservar. Requiere `MP_CLIENT_ID`, `MP_CLIENT_SECRET` y `MP_WEBHOOK_SECRET`.

## Producción

Ver [deploy/GUIA_PRODUCCION.md](deploy/GUIA_PRODUCCION.md). Incluye configuración de nginx, el servicio systemd, el cron y los backups.

Las fotos y los títulos no se sirven como archivos públicos: pasan siempre por un control de permisos (`principal/media.py`).
