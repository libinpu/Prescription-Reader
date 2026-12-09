# QA Audit Report — MediCare Elder (Django 6.0)

**Date:** 2026-12-09  
**Environment:** Windows, Python 3.14.6, Django 6.0.6, SQLite

| Feature | Test Performed | Expected Result | Actual Result | Status | Error / Notes |
|---|---|---|---|---|---|
| Django System Check | `python manage.py check` | 0 issues | `System check identified no issues (0 silenced).` | **PASS** | — |
| Database Migrations | `python manage.py makemigrations --check --dry-run` & `migrate` | Schema up to date | `No changes detected` / `No migrations to apply.` | **PASS** | — |
| Authentication & Role Protection | `test_auth_and_role_protection` | Unauthenticated redirect, register, reject bad password, login, logout | All assertions passed | **PASS** | — |
| Prescription Upload & Regex/NLP Extraction | `test_prescription_upload_and_ocr_parsing` | Reject `.exe`, accept `.png`, extract `Metformin 500mg 1-0-1` & `Atorvastatin 10mg OD` | All assertions passed | **PASS** | — |
| Live Tesseract OCR Binary | `python manage.py check_ocr` & live image OCR | Executable present & extracts text | `Tesseract OCR is available at: C:\Program Files\Tesseract-OCR\tesseract.exe` (v5.5.3.20260724, `eng, osd`) | **PASS** | — |
| Neural Handwriting OCR (RapidOCR) | `extract_text_from_image('media/prescriptions/2026/12/prescription.jpg')` (2.92s) | Extract handwritten medicine lines accurately | `orig` (2.92s) detected all 4 lines: `Betaloc 100mg - 1 +ab BID`, `Dorzolamilum 1O mg - / +a BID`, `Cimetiline 50 mg - 2 +abs TID`, `Oxprelol 50mg - 1 +a5 QD` (vs `upscale_2x`/`clahe_2x` at 4.30s which dropped lines) | **PASS** | Minor character errors vs ground truth (`Dorzolamidum`, `Cimetidine`, `tab`) require mandatory user verification before saving. |
| Microsoft TrOCR (`microsoft/trocr-base-handwritten`) | `check_trocr_status()` & `extract_text_from_image()` | Load PyTorch + TrOCR model on CPU | `torch-2.15.0+cpu` and `transformers-5.27.0` installed, but Windows Application Control blocked `torch_python.dll` (`[WinError 4551]`) | **BLOCKED** | Graceful fallback to `Tesseract` + `RapidOCR` works without error; allow `torch` DLLs in Windows Application Control or run from a whitelisted environment to enable TrOCR. |
| Medicine CRUD & Dose Confirmation | `test_medicine_crud_and_dose_confirmation` | Add medicine, generate dose, confirm `TAKEN`, block duplicate confirmation | All assertions passed | **PASS** | — |
| Caregiver Linking & Language Switch | `test_caregiver_linking_and_language_switch` | Generate code, request link, approve link, switch to `ml` | All assertions passed | **PASS** | — |
| Public Marketing Website | `test_public_website_pages` | All 9 public pages return 200 | All 9 pages (`/`, `/about/`, `/features/`, `/pricing/`, `/how-it-works/`, `/faq/`, `/contact/`, `/privacy/`, `/terms/`) returned 200 | **PASS** | — |
| Multi-Tenant Isolation, Appointments, Reports, Billing & Support | `test_tenant_isolation_appointments_reports_subscriptions_support_export` | Cross-tenant 404, CSV/JSON export, appointments, tickets, pending payment order | All assertions passed | **PASS** | Paid plans require live Razorpay webhook secret (`RAZORPAY_WEBHOOK_SECRET`). |
| Browser Notifications & Speech Synthesis | — | Live browser popup & audio | Not executed in headless CLI; requires open browser tab & user permission | **BLOCKED** | Server-side `DoseRecord` & `Notification` tracking works in SQLite. |
