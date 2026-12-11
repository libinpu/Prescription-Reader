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

## Medicine Stock Inventory

The authenticated inventory page tracks stock as separate batches, including purchase and expiry dates. Add, use, or adjust quantities from a batch's history page; reminder scheduling never changes inventory. Expired batches are excluded from usable stock, and stock transactions remain available after a batch is archived. Low-stock and expiry alerts are refreshed when a user opens either dashboard or the inventory page; no extra worker or environment variable is required.

The additive `core` migration creates inventory batches, stock transactions, and deduplicated inventory alerts. Existing reminder medicines, prescriptions, and Neon database data are not reset. Docker startup applies the migration using the existing direct `DATABASE_URL_UNPOOLED` connection.

## Optional Twilio Medicine Notifications

The existing in-app reminders remain available. Automatic SMS/WhatsApp reminders are an optional, separate feature; the rest of the application works when Twilio is not configured.

Set reminder-delivery variables on both the Render web service and its Cron Job. The phone-verification service variable is needed on the web service:

- `TWILIO_ACCOUNT_SID` and `TWILIO_AUTH_TOKEN`: Twilio account credentials; store the auth token as a secret.
- `TWILIO_MESSAGING_SERVICE_SID`: optional Messaging Service SID (starts with `MG`); when set, SMS uses this service and omits `from_`.
- `TWILIO_PHONE_NUMBER`: fallback SMS-capable Twilio sender in E.164 format. Used only when `TWILIO_MESSAGING_SERVICE_SID` is empty.
- `TWILIO_WHATSAPP_NUMBER`: a WhatsApp-enabled Twilio sender; include the `whatsapp:` prefix or the app adds it.
- `TWILIO_VERIFY_SERVICE_SID`: create a Verify service in Twilio Console under **Verify → Services**, then use its Service SID (starts with `VA`). This is required on the web service for production OTP verification; verification codes are sent and checked through Twilio Verify, not generated by the app.
- `TWILIO_WHATSAPP_CONTENT_SID`: recommended for approved WhatsApp Content Templates. Proactive WhatsApp reminders outside the customer-service window require an approved template. Create a template with four placeholders for medicine, dosage, time, and instructions.
- `TWILIO_STATUS_CALLBACK_URL`: optional public URL ending in `/twilio/status/`; if omitted on Render, the app derives it from `RENDER_EXTERNAL_HOSTNAME`.
- `TWILIO_TEST_MODE`: defaults to `False`. Set `True` explicitly for local simulation (no provider calls); keep `False` to use Twilio Verify and send real reminder messages.

Users must verify their own international-format phone number (for India, use `+91...`) with Twilio Verify and separately consent to SMS and/or WhatsApp before delivery. The app limits verification sends to three per user and per phone number per hour, enforces a one-minute resend delay, and allows at most five code checks per request; Twilio Verify's own fraud and rate controls also apply. SMS uses `TWILIO_MESSAGING_SERVICE_SID` when configured, otherwise it falls back to `TWILIO_PHONE_NUMBER`. Verification and reminder messages may incur Twilio/carrier charges; check current Twilio pricing and set account spend limits before enabling live sends. A Twilio trial account can only message verified recipient numbers. WhatsApp sender/template access and message fees are controlled by Twilio/Meta. Do not put credentials in source control.

SMS reminders contain only generic wording and do not include medicine names or dosage details. For automatic execution, create a Render **Cron Job** using the same repository/branch and Dockerfile. Override the Docker command with `python manage.py send_medicine_reminders`, schedule it every minute (`* * * * *`, expressed in UTC), and configure `SECRET_KEY`, `DEBUG=False`, and the same Neon `DATABASE_URL` used by the web service. Add the Twilio variables above as needed. The command exits after each run and does not start APScheduler or load OCR models. It sends reminders within a five-minute due window; a minute-based cron cannot guarantee exact-to-the-second delivery. A database uniqueness constraint allows only one logical delivery per reminder occurrence and channel, while retryable attempt logs are retained; ambiguous outcomes are not retried automatically to avoid duplicate messages. Render Cron Jobs have a minimum monthly charge (currently $1 per service); Twilio/message charges are separate. The web app remains usable without the Cron Job or Twilio.

### Windows Task Scheduler

On the Windows machine that should send reminders, first install the project dependencies and apply database migrations with the same settings/database the web app uses. In **Task Scheduler**, choose **Create Task**:

1. On **Triggers**, add a daily trigger and select **Repeat task every: 1 minute** for **Indefinitely**.
2. On **Actions**, choose **Start a program**. Set **Program/script** to the project's Python interpreter (for example, `C:\path\to\Prescription Reader\.venv\Scripts\python.exe`), **Add arguments** to `manage.py send_medicine_reminders`, and **Start in** to the project root (for example, `C:\path\to\Prescription Reader`).
3. In the task's **Settings**, choose **Do not start a new instance** if the task is already running.
4. Run the task under the Windows account that has access to the project and its environment variables. Django loads `.env.local` and `.env` from the project root; keep those files private and out of source control. Configure the same database URL and Twilio settings as the web app.

For a local no-SMS smoke test, set `DEBUG=True` and `TWILIO_TEST_MODE=True` in the task's environment; the command then records simulated attempts. Keep `TWILIO_TEST_MODE=False` only when intentionally enabling live Twilio sends. The command checks due reminders on each run and uses the same five-minute due window and database-backed delivery uniqueness described above.

Create a separate task with the same trigger, interpreter, **Start in** directory, overlap setting, and database environment for missed-dose processing. Set **Add arguments** to `manage.py process_missed_doses`. This command only updates dose records and creates in-app caregiver notifications when the user has enabled missed-dose consent; it does not send SMS. It runs as a standalone management command and is not started by the Django web server.

Missed-dose caregiver notifications are opt-in. The migration disables the former default-on preference for existing accounts because the stored value does not show whether a user explicitly consented. Users can opt in again in **Settings**.

The web service applies the additive reminder migrations during its normal Docker startup. The Cron Job should use the deployed image after those migrations have completed. To simulate locally without provider calls, set `DEBUG=True` and explicitly set `TWILIO_TEST_MODE=True`; the test-only code is shown in the page. Automated tests mock the Twilio API and never send SMS. For a live OTP or SMS test, configure valid Twilio credentials, the Verify Service SID, and the Messaging Service SID (or fallback phone number), verify your number, enable SMS consent, and set `TWILIO_TEST_MODE=False`; real Twilio/carrier charges may apply.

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
