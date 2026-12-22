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
python manage.py seed_obras_sociales  # lista inicial de obras sociales y prepagas (editable desde el catalogo)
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
