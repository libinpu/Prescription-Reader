# MediCare Elder — Production Deployment Guide

## Render Deployment

Use the existing GitHub repository and the `main` branch. Configure the Render Web Service to use the Docker runtime, with `Dockerfile` and the repository root as the Docker context. The Dockerfile installs Tesseract, runs migrations and `collectstatic`, then starts Gunicorn; do not set separate Render build or start commands.

The Blueprint in `render.yaml` declares the Docker runtime and root `Dockerfile`.

Set these environment variables in Render:

- `SECRET_KEY`: add a long random value in the service Environment tab. For Blueprint deployments, `render.yaml` generates this value automatically.
- `DATABASE_URL`: paste the pooled connection string for the Neon `production` branch. Use it for app traffic; keep the URL private.
- `DATABASE_URL_UNPOOLED`: paste the direct (non-pooled) connection string for the same Neon branch. Django uses it for `manage.py migrate`; keep the URL private.
- `DEBUG`: `False`
- `OCR_ENGINE`: `tesseract` (skips RapidOCR/ONNX for the 512 MB Render instance).
- `ALLOWED_HOSTS`: `prescription-reader-xtma.onrender.com` (host only; no scheme).
- `CSRF_TRUSTED_ORIGINS`: `https://prescription-reader-xtma.onrender.com` (include the HTTPS scheme).
- `USE_NEON_OBJECT_STORAGE`: `True` after deploying the private `prescriptions` bucket and adding the storage credentials below.
- `AWS_STORAGE_BUCKET_NAME`: `prescriptions`
- `AWS_ENDPOINT_URL_S3`: the S3 endpoint for the Neon production branch.
- `AWS_ACCESS_KEY_ID` and `AWS_SECRET_ACCESS_KEY`: Neon Object Storage credentials. Add them through Render's Environment settings; never commit them.
- `AWS_REGION`: `us-east-2` for the current Neon project.
- `ALLOWED_HOSTS`: the Render hostname (or rely on `RENDER_EXTERNAL_HOSTNAME`, which Django also accepts).
- `TESSERACT_CMD`: `/usr/bin/tesseract` (also set by the Dockerfile).

The settings also derive the Render host and HTTPS CSRF origin from `RENDER_EXTERNAL_HOSTNAME`. Production trusts Render's `X-Forwarded-Proto` header and marks session and CSRF cookies `Secure` with `SameSite=Lax`; local `DEBUG=True` defaults to `OCR_ENGINE=hybrid` and keeps local HTTP cookies and host settings. Use `OCR_ENGINE=tesseract` for low-memory production deployments.

When both URLs are configured and `DEBUG=False`, Django uses the pooled `DATABASE_URL` for app traffic. If only `DATABASE_URL_UNPOOLED` is configured, it is used as a fallback; configuring both is recommended. `manage.py migrate` selects `DATABASE_URL_UNPOOLED` and fails clearly if only a pooled URL is configured. Production startup fails clearly if neither URL is configured rather than silently using ephemeral SQLite. In local `DEBUG=True` mode, Django defaults to SQLite even if `.env` contains Neon credentials, avoiding PostgreSQL driver issues on restricted Windows machines. Set `USE_NEON_DATABASE=True` to opt into Neon locally. The older `POSTGRES_*` variables remain supported; Render's local filesystem is not a durable media store, so use persistent storage or private object storage for uploaded prescriptions.

`STATIC_ROOT` is configured as `staticfiles/`, and WhiteNoise serves collected static files from Gunicorn. The Docker startup command runs `collectstatic` before starting the web server.

The Neon bucket is declared as private in `neon.ts`. After rotating any storage credentials exposed in chat, run `neon deploy` from the linked project to provision the bucket, then set the replacement S3 credentials in Render. Prescription images are uploaded to object storage; OCR reads a temporary local copy, and image viewing/deletion remains behind the authenticated Django routes.

Uploads are limited to 10 MB and 24 megapixels. The Docker service uses one Gunicorn worker and a 90-second worker timeout to limit concurrent OCR memory use while allowing time for image processing. Keep these limits unless the service is moved to a worker/queue architecture or given more memory.

## OCR on Windows

Install Tesseract OCR for Windows. The `.env.example` uses the common UB-Mannheim install path; override `TESSERACT_CMD` if installed elsewhere. If unset, the app checks `PATH` and common Windows install paths.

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
gunicorn medicare_project.wsgi:application --bind 127.0.0.1:8000 --workers 1 --threads 1 --timeout 90 --graceful-timeout 30
```
Increase concurrency only after measuring available memory. Configure Nginx to proxy HTTPS traffic to `127.0.0.1:8000` and keep `media/` private (served only via Django authenticated views).
