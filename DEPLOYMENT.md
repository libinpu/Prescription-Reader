# MediCare Elder — Production Deployment Guide

## Render Deployment

Use the existing GitHub repository and the `main` branch.

- Build command: `pip install -r requirements.txt && python manage.py migrate --noinput && python manage.py collectstatic --noinput`
- Start command: `gunicorn medicare_project.wsgi:application`

Set these environment variables in Render:

- `SECRET_KEY`: add a long random value in the service Environment tab. For Blueprint deployments, `render.yaml` generates this value automatically.
- `DATABASE_URL`: paste the pooled connection string for the Neon `production` branch. Use it for app traffic; keep the URL private.
- `DATABASE_URL_UNPOOLED`: paste the direct (non-pooled) connection string for the same Neon branch. Django uses it for `manage.py migrate`; keep the URL private.
- `DEBUG`: `False`
- `USE_NEON_OBJECT_STORAGE`: `True` after deploying the private `prescriptions` bucket and adding the storage credentials below.
- `AWS_STORAGE_BUCKET_NAME`: `prescriptions`
- `AWS_ENDPOINT_URL_S3`: the S3 endpoint for the Neon production branch.
- `AWS_ACCESS_KEY_ID` and `AWS_SECRET_ACCESS_KEY`: Neon Object Storage credentials. Add them through Render's Environment settings; never commit them.
- `AWS_REGION`: `us-east-2` for the current Neon project.
- `ALLOWED_HOSTS`: the Render hostname (or rely on `RENDER_EXTERNAL_HOSTNAME`, which Django also accepts).
- `TESSERACT_CMD`: `/usr/bin/tesseract` when the Tesseract executable is installed.

When both URLs are configured and `DEBUG=False`, Django uses the pooled `DATABASE_URL` for app traffic. If only `DATABASE_URL_UNPOOLED` is configured, it is used as a fallback; configuring both is recommended. `manage.py migrate` selects `DATABASE_URL_UNPOOLED` and fails clearly if only a pooled URL is configured. Production startup fails clearly if neither URL is configured rather than silently using ephemeral SQLite. In local `DEBUG=True` mode, Django defaults to SQLite even if `.env` contains Neon credentials, avoiding PostgreSQL driver issues on restricted Windows machines. Set `USE_NEON_DATABASE=True` to opt into Neon locally. The older `POSTGRES_*` variables remain supported; Render's local filesystem is not a durable media store, so use persistent storage or private object storage for uploaded prescriptions.

`STATIC_ROOT` is configured as `staticfiles/`, and WhiteNoise serves collected static files from Gunicorn. Run `python manage.py collectstatic --noinput` as part of the Render build.

The Neon bucket is declared as private in `neon.ts`. After rotating any storage credentials exposed in chat, run `neon deploy` from the linked project to provision the bucket, then set the replacement S3 credentials in Render. Prescription images are uploaded to object storage; OCR reads a temporary local copy, and image viewing/deletion remains behind the authenticated Django routes.

## OCR on Render

`pytesseract` is a Python wrapper and does not install the Tesseract executable. The app also uses RapidOCR, but Tesseract is an active OCR provider and fallback. Render's native Python runtime does not include Tesseract; use a Docker-based Render service with `tesseract-ocr` and `tesseract-ocr-eng` installed, and set `TESSERACT_CMD=/usr/bin/tesseract`, to enable the full OCR pipeline. The native service can use RapidOCR when that engine is available, but Tesseract-specific OCR will be unavailable.

## Other Production Deployments

### 1. Server Prerequisites
- Python 3.12+ / 3.14
- PostgreSQL 15+
- Tesseract OCR (`apt install tesseract-ocr tesseract-ocr-eng`)
- Nginx (reverse proxy + HTTPS via Let's Encrypt)

## 2. Environment Configuration
Copy `.env.example` to `.env` and set `DEBUG=False`, a strong `SECRET_KEY`, `ALLOWED_HOSTS`, `DATABASE_URL` (or `POSTGRES_*`), and `RAZORPAY_WEBHOOK_SECRET`.

## 3. Database & Static Files
```bash
python manage.py check --deploy
python manage.py migrate
python manage.py collectstatic --noinput
```

## 4. Application Server (Gunicorn)
```bash
gunicorn medicare_project.wsgi:application --bind 127.0.0.1:8000 --workers 3
```
Configure Nginx to proxy HTTPS traffic to `127.0.0.1:8000` and keep `media/` private (served only via Django authenticated views).
