# MediCare Elder — Production Deployment Guide

## 1. Server Prerequisites
- Python 3.12+ / 3.14
- PostgreSQL 15+
- Tesseract OCR (`apt install tesseract-ocr tesseract-ocr-eng`)
- Nginx (reverse proxy + HTTPS via Let's Encrypt)

## 2. Environment Configuration
Copy `.env.example` to `.env` and set `DEBUG=False`, a strong `SECRET_KEY`, `ALLOWED_HOSTS`, `POSTGRES_*`, and `RAZORPAY_WEBHOOK_SECRET`.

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
