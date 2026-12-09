from django.conf import settings
from django.core.management.base import BaseCommand
from core.ocr_service import check_tesseract_status


class Command(BaseCommand):
    help = 'Check Tesseract OCR installation, version, language data, and test-image OCR.'

    def handle(self, *args, **options):
        status = check_tesseract_status(settings.TESSERACT_CMD)
        if status['available']:
            self.stdout.write(self.style.SUCCESS(f"Tesseract OCR is available at: {status['path']}"))
            self.stdout.write(f"Version: {status['version']}")
            self.stdout.write(f"Languages: {', '.join(status['languages'])}")
        else:
            self.stdout.write(self.style.ERROR(f"Tesseract OCR unavailable: {status['error']}"))
            self.stdout.write(
                "Install UB-Mannheim Tesseract OCR to C:\\Program Files\\Tesseract-OCR\\tesseract.exe "
                "and set TESSERACT_CMD in .env."
            )
