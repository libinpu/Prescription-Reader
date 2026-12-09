import os
import re
import shutil
from typing import Dict, List, Optional, Tuple

import cv2
import numpy as np
import pytesseract
from PIL import Image


def configure_tesseract(tesseract_cmd: Optional[str] = None) -> Tuple[bool, str]:
    """Locate Tesseract binary and configure pytesseract."""
    if tesseract_cmd and os.path.isfile(tesseract_cmd):
        pytesseract.pytesseract.tesseract_cmd = tesseract_cmd
        return True, tesseract_cmd

    found = shutil.which('tesseract')
    if found:
        pytesseract.pytesseract.tesseract_cmd = found
        return True, found

    common_paths = [
        r'C:\Program Files\Tesseract-OCR\tesseract.exe',
        r'C:\Program Files (x86)\Tesseract-OCR\tesseract.exe',
        '/usr/bin/tesseract',
        '/usr/local/bin/tesseract',
    ]
    for path in common_paths:
        if os.path.isfile(path):
            pytesseract.pytesseract.tesseract_cmd = path
            return True, path

    return False, (
        'Tesseract OCR is not installed or not found. '
        'Install Tesseract OCR and set TESSERACT_CMD in your .env file, '
        'or use Manual Medicine Entry.'
    )


def preprocess_image(image_path: str) -> Tuple[Optional[np.ndarray], Optional[str]]:
    """Load and preprocess prescription image with OpenCV for better OCR accuracy."""
    img = cv2.imread(image_path)
    if img is None:
        return None, 'Unable to read image file. Please upload a valid JPG or PNG image.'

    height, width = img.shape[:2]
    if width < 50 or height < 50:
        return None, 'Image resolution is too small to read. Please upload a clearer photo.'

    # Upscale small images for better OCR
    if width < 1000:
        scale = 1000.0 / width
        img = cv2.resize(img, None, fx=scale, fy=scale, interpolation=cv2.INTER_CUBIC)

    gray = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)

    # Check blurriness via Laplacian variance
    lap_var = cv2.Laplacian(gray, cv2.CV_64F).var()
    blur_warning = None
    if lap_var < 25.0:
        blur_warning = 'The uploaded image appears blurry. Please verify all extracted text carefully.'

    denoised = cv2.fastNlMeansDenoising(gray, None, h=10, templateWindowSize=7, searchWindowSize=21)
    thresh = cv2.adaptiveThreshold(
        denoised, 255, cv2.ADAPTIVE_THRESH_GAUSSIAN_C, cv2.THRESH_BINARY, 31, 10
    )
    return thresh, blur_warning


def extract_text_from_image(image_path: str, tesseract_cmd: Optional[str] = None) -> Dict:
    """Run OpenCV preprocessing + Tesseract OCR on an image."""
    available, info = configure_tesseract(tesseract_cmd)
    if not available:
        return {
            'success': False,
            'text': '',
            'error': info,
            'warning': None,
            'tesseract_missing': True,
        }

    processed, warning = preprocess_image(image_path)
    if processed is None:
        return {
            'success': False,
            'text': '',
            'error': warning,
            'warning': None,
            'tesseract_missing': False,
        }

    try:
        pil_img = Image.fromarray(processed)
        text = pytesseract.image_to_string(pil_img, config='--oem 3 --psm 6')
        cleaned = text.strip()
        if not cleaned:
            return {
                'success': False,
                'text': '',
                'error': 'No readable text could be extracted from this image. Please try a clearer photo or enter medicines manually.',
                'warning': warning,
                'tesseract_missing': False,
            }
        return {
            'success': True,
            'text': cleaned,
            'error': None,
            'warning': warning,
            'tesseract_missing': False,
        }
    except Exception as exc:
        return {
            'success': False,
            'text': '',
            'error': f'OCR processing error: {str(exc)}',
            'warning': warning,
            'tesseract_missing': False,
        }


DOSAGE_RE = re.compile(r'\b(\d+(?:\.\d+)?\s*(?:mg|mcg|g|ml|iu|units|tab|tabs|cap|caps))\b', re.IGNORECASE)
FREQ_PATTERN_RE = re.compile(r'\b([01]\s*[-–/]\s*[01]\s*[-–/]\s*[01])\b')
TEXT_FREQ_RE = re.compile(
    r'\b(once\s+daily|twice\s+daily|thrice\s+daily|three\s+times\s+a\s+day|two\s+times\s+a\s+day|'
    r'od|bd|bid|tds|tid|qid|hs|sos|daily)\b',
    re.IGNORECASE,
)
DURATION_RE = re.compile(r'\b(?:for\s+)?(\d+\s*(?:days?|weeks?|months?))\b', re.IGNORECASE)
FOOD_BEFORE_RE = re.compile(r'\b(before\s+food|before\s+meal|empty\s+stomach|ac)\b', re.IGNORECASE)
FOOD_AFTER_RE = re.compile(r'\b(after\s+food|after\s+meal|pc)\b', re.IGNORECASE)
FOOD_WITH_RE = re.compile(r'\b(with\s+food|with\s+meal)\b', re.IGNORECASE)
MED_PREFIX_RE = re.compile(r'^(?:tab\.?|cap\.?|syr\.?|inj\.?|rx\.?|\d+[\.\)])\s*', re.IGNORECASE)


def parse_prescription_text(raw_text: str) -> List[Dict]:
    """
    Extract structured medicine candidates from OCR text using regex and NLP heuristics.
    Never invents medicine names or dosages; flags uncertain fields for manual verification.
    """
    if not raw_text or not raw_text.strip():
        return []

    candidates: List[Dict] = []
    lines = [line.strip() for line in raw_text.splitlines() if line.strip()]

    for line in lines:
        # Skip obvious header/footer lines
        lower = line.lower()
        if any(skip in lower for skip in ('dr.', 'doctor', 'hospital', 'clinic', 'date:', 'patient', 'age:', 'signature')):
            if not DOSAGE_RE.search(line) and not FREQ_PATTERN_RE.search(line):
                continue

        dosage_match = DOSAGE_RE.search(line)
        freq_num_match = FREQ_PATTERN_RE.search(line)
        freq_text_match = TEXT_FREQ_RE.search(line)
        duration_match = DURATION_RE.search(line)

        # Only treat a line as a medicine candidate if it has at least a dosage or frequency cue
        if not (dosage_match or freq_num_match or freq_text_match):
            continue

        dosage = dosage_match.group(1) if dosage_match else ''

        morning = False
        afternoon = False
        night = False
        frequency = ''

        if freq_num_match:
            parts = re.split(r'\s*[-–/]\s*', freq_num_match.group(1))
            if len(parts) == 3:
                morning = parts[0] == '1'
                afternoon = parts[1] == '1'
                night = parts[2] == '1'
                frequency = f'{parts[0]}-{parts[1]}-{parts[2]}'
        elif freq_text_match:
            ft = freq_text_match.group(1).lower()
            frequency = freq_text_match.group(1)
            if ft in ('od', 'once daily', 'daily'):
                morning = True
            elif ft in ('bd', 'bid', 'twice daily', 'two times a day'):
                morning = True
                night = True
            elif ft in ('tds', 'tid', 'thrice daily', 'three times a day'):
                morning = True
                afternoon = True
                night = True
            elif ft == 'hs':
                night = True

        food_instruction = 'after_food'
        if FOOD_BEFORE_RE.search(line):
            food_instruction = 'before_food'
        elif FOOD_WITH_RE.search(line):
            food_instruction = 'with_food'
        elif FOOD_AFTER_RE.search(line):
            food_instruction = 'after_food'

        duration = duration_match.group(1) if duration_match else ''

        # Extract medicine name by stripping prefix and everything after dosage/frequency
        name_part = MED_PREFIX_RE.sub('', line)
        cut_positions = [
            m.start() for m in (dosage_match, freq_num_match, freq_text_match) if m is not None
        ]
        if cut_positions:
            # Adjust for prefix length
            prefix_len = len(line) - len(name_part)
            first_cut = min(cut_positions) - prefix_len
            if first_cut > 0:
                name_part = name_part[:first_cut]

        medicine_name = re.sub(r'[^A-Za-z0-9\s\-\+\(\)]', '', name_part).strip()

        uncertain_fields = []
        if not medicine_name:
            uncertain_fields.append('medicine_name')
        if not dosage:
            uncertain_fields.append('dosage')
        if not frequency:
            uncertain_fields.append('frequency')

        candidates.append({
            'medicine_name': medicine_name,
            'dosage': dosage,
            'frequency': frequency,
            'morning': morning,
            'afternoon': afternoon,
            'night': night,
            'food_instruction': food_instruction,
            'duration': duration,
            'raw_line': line,
            'uncertain_fields': uncertain_fields,
        })

    return candidates
