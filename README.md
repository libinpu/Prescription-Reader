# AI-Based Prescription Reader and Medicine Reminder for Elders (Django 6.0)

A full-stack healthcare web application built with **Django 6.0**, **Django ORM**, **SQLite**, **OpenCV**, **Tesseract OCR**, **APScheduler**, **Bootstrap 5**, and **Web Speech Synthesis** (English & Malayalam).

## Installation & Setup

### 1. Install Dependencies
```powershell
python -m pip install -r requirements.txt
```

### 2. Tesseract OCR Installation (Windows)
1. Download the Tesseract OCR Windows installer from UB-Mannheim: https://github.com/UB-Mannheim/tesseract/wiki
2. Install it to `C:\Program Files\Tesseract-OCR\tesseract.exe`.
3. Copy `.env.example` to `.env` and verify `TESSERACT_CMD`.

### 3. Database Migrations & System Check
```powershell
python manage.py check
python manage.py makemigrations core
python manage.py migrate
```

### 4. Run Automated Tests
```powershell
python manage.py test core -v 2
```

### 5. Run the Development Server
```powershell
python manage.py runserver
```
Open `http://127.0.0.1:8000` in your browser.
