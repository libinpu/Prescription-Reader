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

## Prescription OCR Review

After uploading a prescription, open **Verify** to compare the protected image beside editable medicine fields. OCR readings remain suggestions until you confirm; catalogue name alternatives require an explicit selection. Low-confidence OCR lines (below 80%), uncertain medicine names, and missing values are highlighted. Dosage text is not automatically corrected, and name, dosage, and frequency must be supplied before saving. You may add a missed medicine row or remove an incorrect row. **As directed** must be selected or typed as the frequency. Duration is optional: an entered duration such as `2 weeks` sets the medicine end date, while a blank duration creates no assumed end date. An unparseable nonblank duration is kept in the form and requires correction before saving. Reconfirming an already verified prescription does not create duplicate medicines.
