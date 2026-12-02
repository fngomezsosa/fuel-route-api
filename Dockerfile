FROM python:3.13-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1

WORKDIR /app

COPY requirements.txt requirements-dev.txt ./
RUN pip install -r requirements-dev.txt

COPY . .

EXPOSE 8000

# Migrate, load the committed datasets (idempotent), then serve.
CMD ["sh", "-c", "python manage.py migrate --noinput && python manage.py load_places && python manage.py load_stations && gunicorn config.wsgi:application --bind 0.0.0.0:8000 --workers 2 --timeout 60"]
