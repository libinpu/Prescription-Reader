import gc
import logging
import os
import re
import shutil
import subprocess
import tempfile
import threading
import uuid
from typing import Dict, List, Optional, Tuple

import cv2
import numpy as np
import pytesseract
from PIL import Image, ImageOps

logger = logging.getLogger(__name__)

MAX_OCR_IMAGE_PIXELS = 24_000_000
MAX_OCR_IMAGE_DIMENSION = 2400
MAX_RAPIDOCR_IMAGE_DIMENSION = 2200
_rapidocr_engine = None
_rapidocr_engine_lock = threading.Lock()

pytesseract.pytesseract.tesseract_cmd = os.getenv(
    'TESSERACT_CMD',
    shutil.which('tesseract') or 'tesseract',
)


def configure_tesseract(tesseract_cmd: Optional[str] = None) -> Tuple[bool, str]:
    """Locate Tesseract binary and configure pytesseract."""
    env_cmd = os.getenv('TESSERACT_CMD')
    for candidate in (tesseract_cmd, env_cmd):
        if candidate and os.path.isfile(candidate):
            pytesseract.pytesseract.tesseract_cmd = candidate
            return True, candidate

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


def check_tesseract_status(tesseract_cmd: Optional[str] = None) -> Dict:
    """Verify Tesseract executable, version, language data, and test-image OCR."""
    available, info = configure_tesseract(tesseract_cmd)
    if not available:
        return {
            'available': False,
            'path': None,
            'version': None,
            'languages': [],
            'error': info,
        }

    try:
        version = str(pytesseract.get_tesseract_version())
        langs = pytesseract.get_languages(config='')
        with Image.new('RGB', (120, 40), color='white') as test_img:
            pytesseract.image_to_string(test_img, config='--oem 3 --psm 6', timeout=5)
        return {
            'available': True,
            'path': info,
            'version': version,
            'languages': langs,
            'error': None,
        }
    except (subprocess.SubprocessError, OSError, pytesseract.TesseractError) as exc:
        return {
            'available': False,
            'path': info,
            'version': None,
            'languages': [],
            'error': f'Tesseract check failed: {str(exc)}',
        }


def check_handwriting_engine_status() -> Dict:
    """Check if local neural handwriting OCR (RapidOCR / ONNXRuntime) is available and permitted."""
    try:
        from rapidocr_onnxruntime import RapidOCR
        if not callable(RapidOCR):
            raise ImportError('RapidOCR engine is not callable.')
        return {
            'available': True,
            'provider': 'RapidOCR (ONNXRuntime)',
            'error': None,
        }
    except MemoryError:
        raise
    except Exception as exc:
        return {
            'available': False,
            'provider': 'RapidOCR (ONNXRuntime)',
            'error': str(exc),
        }


def _deskew(gray: np.ndarray) -> np.ndarray:
    """Deskew a grayscale image if a clear text angle is detected."""
    coords = np.column_stack(np.where(gray[::4, ::4] < 200))
    if len(coords) < 50:
        return gray
    angle = cv2.minAreaRect(coords)[-1]
    if angle < -45:
        angle = -(90 + angle)
    else:
        angle = -angle
    if abs(angle) < 0.5 or abs(angle) > 15:
        return gray
    h, w = gray.shape[:2]
    center = (w // 2, h // 2)
    matrix = cv2.getRotationMatrix2D(center, angle, 1.0)
    return cv2.warpAffine(gray, matrix, (w, h), flags=cv2.INTER_CUBIC, borderMode=cv2.BORDER_REPLICATE)


def preprocess_image_variants(
    image_path: str,
    lightweight: bool = False,
) -> Tuple[List[Tuple[str, np.ndarray]], Optional[str]]:
    """
    Load image, fix EXIF orientation, validate resolution, and generate
    OCR-ready variants while bounding intermediate image sizes.
    """
    max_dimension = 1800 if lightweight else MAX_OCR_IMAGE_DIMENSION
    if lightweight:
        cv2.setNumThreads(1)

    try:
        with Image.open(image_path) as pil_img:
            if pil_img.width * pil_img.height > MAX_OCR_IMAGE_PIXELS:
                return [], 'Image resolution is too large to process. Please upload an image with fewer pixels.'
            pil_img = ImageOps.exif_transpose(pil_img)
            pil_img.thumbnail((max_dimension, max_dimension), Image.Resampling.LANCZOS)
            pil_img = pil_img.convert('RGB')
            img = cv2.cvtColor(np.array(pil_img), cv2.COLOR_RGB2BGR)
    except (OSError, ValueError):
        img = cv2.imread(image_path)

    if img is None:
        return [], 'Unable to read image file. Please upload a valid JPG or PNG image.'

    height, width = img.shape[:2]
    if width * height > MAX_OCR_IMAGE_PIXELS:
        return [], 'Image resolution is too large to process. Please upload an image with fewer pixels.'
    if width < 50 or height < 50:
        return [], 'Image resolution is too small to read. Please upload a clearer photo.'

    if max(width, height) > max_dimension:
        scale = max_dimension / max(width, height)
        img = cv2.resize(img, None, fx=scale, fy=scale, interpolation=cv2.INTER_AREA)
        height, width = img.shape[:2]

    if width < 1000:
        scale = min(1000.0 / width, max_dimension / max(width, height))
        if scale > 1:
            img = cv2.resize(img, None, fx=scale, fy=scale, interpolation=cv2.INTER_CUBIC)

    gray = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)
    lap_var = cv2.Laplacian(gray, cv2.CV_32F).var()
    blur_warning = None
    if lap_var < 25.0:
        blur_warning = 'The uploaded image appears blurry. Please verify all extracted text carefully.'

    gray = _deskew(gray)
    clahe = cv2.createCLAHE(clipLimit=2.0, tileGridSize=(8, 8))
    if lightweight:
        contrast = clahe.apply(gray)
        adaptive = cv2.adaptiveThreshold(
            contrast, 255, cv2.ADAPTIVE_THRESH_GAUSSIAN_C, cv2.THRESH_BINARY, 31, 10
        )
        _, otsu = cv2.threshold(contrast, 0, 255, cv2.THRESH_BINARY + cv2.THRESH_OTSU)
        return [('adaptive', adaptive), ('otsu', otsu)], blur_warning

    denoised = cv2.fastNlMeansDenoising(gray, None, h=10, templateWindowSize=7, searchWindowSize=21)
    contrast = clahe.apply(denoised)
    adaptive = cv2.adaptiveThreshold(
        contrast, 255, cv2.ADAPTIVE_THRESH_GAUSSIAN_C, cv2.THRESH_BINARY, 31, 10
    )
    _, otsu = cv2.threshold(contrast, 0, 255, cv2.THRESH_BINARY + cv2.THRESH_OTSU)
    kernel = np.array([[0, -1, 0], [-1, 5, -1], [0, -1, 0]])
    sharpened = cv2.filter2D(contrast, -1, kernel)
    bilateral = cv2.bilateralFilter(contrast, 9, 75, 75)

    variants = [
        ('adaptive', adaptive),
        ('otsu', otsu),
        ('sharpened', sharpened),
        ('bilateral', bilateral),
    ]
    return variants, blur_warning


def run_handwriting_ocr(image_path: str) -> Dict:
    """
    Run local neural handwriting/scene OCR (RapidOCR) when available.
    Returns line-level text, bounding boxes, and confidence scores.
    """
    global _rapidocr_engine

    status = check_handwriting_engine_status()
    if not status['available']:
        return {
            'available': False,
            'provider': status['provider'],
            'text': '',
            'lines': [],
            'error': status['error'],
        }

    try:
        with Image.open(image_path) as source:
            original_width, original_height = source.size
            if original_width * original_height > MAX_OCR_IMAGE_PIXELS:
                return {
                    'available': False,
                    'provider': status['provider'],
                    'text': '',
                    'lines': [],
                    'error': 'Image resolution is too large to process.',
                }
            image = source.convert('RGB')
            image.thumbnail((MAX_RAPIDOCR_IMAGE_DIMENSION, MAX_RAPIDOCR_IMAGE_DIMENSION), Image.Resampling.LANCZOS)
            scale_x = original_width / image.width
            scale_y = original_height / image.height
            with tempfile.TemporaryDirectory() as temp_dir:
                resized_path = os.path.join(temp_dir, 'ocr_input.png')
                image.save(resized_path, format='PNG')
                with _rapidocr_engine_lock:
                    if _rapidocr_engine is None:
                        from rapidocr_onnxruntime import RapidOCR
                        _rapidocr_engine = RapidOCR()
                    result, _ = _rapidocr_engine(resized_path)
        if not result:
            return {
                'available': True,
                'provider': status['provider'],
                'text': '',
                'lines': [],
                'error': None,
            }
        lines = []
        for item in result:
            box, text, conf = item[0], item[1].strip(), float(item[2])
            if text:
                lines.append({
                    'text': text,
                    'confidence': round(conf * 100.0, 1),
                    'box': [[float(point[0]) * scale_x, float(point[1]) * scale_y] for point in box],
                })
        full_text = '\n'.join(l['text'] for l in lines)
        return {
            'available': True,
            'provider': status['provider'],
            'text': full_text,
            'lines': lines,
            'error': None,
        }
    except MemoryError:
        raise
    except Exception as exc:
        logger.exception('RapidOCR failed (exception_type=%s)', type(exc).__name__)
        return {
            'available': False,
            'provider': status['provider'],
            'text': '',
            'lines': [],
            'error': 'Handwriting OCR could not process this image.',
        }


def crop_line_from_box(
    image_path: str,
    box: List[List[float]],
    crop_dir: str,
    image: Optional[np.ndarray] = None,
) -> Optional[str]:
    """Crop a single detected line from the original image and save it for verification UI."""
    img = image if image is not None else cv2.imread(image_path)
    if img is None or not box:
        return None
    xs = [int(pt[0]) for pt in box]
    ys = [int(pt[1]) for pt in box]
    h, w = img.shape[:2]
    pad = 8
    x1 = max(0, min(xs) - pad)
    y1 = max(0, min(ys) - pad)
    x2 = min(w, max(xs) + pad)
    y2 = min(h, max(ys) + pad)
    if x2 <= x1 or y2 <= y1:
        return None
    os.makedirs(crop_dir, exist_ok=True)
    filename = f'crop_{uuid.uuid4().hex[:10]}.png'
    crop_path = os.path.join(crop_dir, filename)
    cv2.imwrite(crop_path, img[y1:y2, x1:x2])
    return filename


def extract_text_from_image(
    image_path: str,
    tesseract_cmd: Optional[str] = None,
    crop_dir: Optional[str] = None,
    ocr_engine: Optional[str] = None,
) -> Dict:
    """
    Run Tesseract only in low-memory mode, or combine it with local RapidOCR in hybrid mode.
    """
    engine = (ocr_engine or 'hybrid').strip().lower()
    if engine not in {'hybrid', 'tesseract'}:
        return {
            'success': False,
            'text': '',
            'tesseract_text': '',
            'handwriting_text': '',
            'error': 'Invalid OCR engine configuration. Choose "tesseract" or "hybrid".',
            'warning': None,
            'tesseract_missing': False,
            'quality_indicator': 'unavailable',
            'psm_used': None,
            'providers': [],
            'line_crops': [],
        }

    hw_res = run_handwriting_ocr(image_path) if engine == 'hybrid' else {
        'available': False,
        'provider': None,
        'text': '',
        'lines': [],
        'error': None,
    }

    status = check_tesseract_status(tesseract_cmd)
    if not status['available'] and not hw_res['available']:
        return {
            'success': False,
            'text': '',
            'tesseract_text': '',
            'handwriting_text': '',
            'error': status['error'],
            'warning': None,
            'tesseract_missing': True,
            'quality_indicator': 'unavailable',
            'psm_used': None,
            'providers': [],
            'line_crops': [],
        }

    tesseract_text = ''
    best_variant = 'none'
    best_score = -1.0
    warning = None
    line_confidences = {}

    if status['available']:
        variants, warning = preprocess_image_variants(
            image_path,
            lightweight=engine == 'tesseract',
        )
        if not variants and not hw_res['available']:
            return {
                'success': False,
                'text': '',
                'tesseract_text': '',
                'handwriting_text': '',
                'error': warning,
                'warning': None,
                'tesseract_missing': False,
                'quality_indicator': 'invalid_image',
                'psm_used': None,
                'providers': [],
                'line_crops': [],
            }

        tesseract_errors = []
        variant_image = None
        pil_img = None
        try:
            for name, variant_image in variants:
                try:
                    with Image.fromarray(variant_image) as pil_img:
                        text = pytesseract.image_to_string(
                            pil_img,
                            config='--oem 3 --psm 6',
                            timeout=20,
                        ).strip()
                except MemoryError:
                    raise
                except Exception as exc:
                    tesseract_errors.append(type(exc).__name__)
                    logger.exception(
                        'Tesseract failed for an OCR variant (variant=%s, exception_type=%s)',
                        name,
                        type(exc).__name__,
                    )
                    continue
                if not text:
                    continue
                alnum_count = sum(1 for c in text if c.isalnum())
                score = alnum_count + (len(text.splitlines()) * 2)
                if score > best_score:
                    best_score = score
                    tesseract_text = text
                    best_variant = name
                if engine == 'tesseract' and alnum_count >= 8:
                    break
        except MemoryError:
            raise
        except Exception as exc:
            logger.exception('Tesseract image processing failed (exception_type=%s)', type(exc).__name__)
            return {
                'success': False,
                'text': '',
                'tesseract_text': '',
                'handwriting_text': '',
                'error': 'Image processing failed. Please try another image or enter medicines manually.',
                'warning': warning,
                'tesseract_missing': False,
                'quality_indicator': 'error',
                'psm_used': None,
                'providers': [],
                'line_crops': [],
            }
        finally:
            variant_image = None
            pil_img = None
            variants.clear()
            gc.collect()

        if not tesseract_text and tesseract_errors and not hw_res['text']:
            return {
                'success': False,
                'text': '',
                'tesseract_text': '',
                'handwriting_text': '',
                'error': 'OCR processing could not complete. Please try another image or enter medicines manually.',
                'warning': warning,
                'tesseract_missing': False,
                'quality_indicator': 'error',
                'psm_used': None,
                'providers': [],
                'line_crops': [],
            }

    # Prefer handwriting OCR text when available & non-empty, while keeping Tesseract text
    hw_text = hw_res.get('text', '')
    combined_text = hw_text if hw_text else tesseract_text

    if not combined_text:
        return {
            'success': False,
            'text': '',
            'tesseract_text': tesseract_text,
            'handwriting_text': hw_text,
            'error': 'No readable text could be extracted from this image. Please try a clearer photo or enter medicines manually.',
            'warning': warning,
            'tesseract_missing': not status['available'],
            'quality_indicator': 'empty',
            'psm_used': f'--oem 3 --psm 6 ({best_variant})' if status['available'] else None,
            'providers': [],
            'line_crops': [],
        }

    line_crops = []
    trocr_lines = []
    if hw_res.get('lines'):
        from core.trocr_service import check_trocr_status, recognize_line
        trocr_ready = check_trocr_status().get('available', False)
        img_orig = cv2.imread(image_path) if crop_dir or trocr_ready else None

        for line_info in hw_res['lines']:
            fname = crop_line_from_box(image_path, line_info.get('box', []), crop_dir, img_orig) if crop_dir else None
            trocr_line_text = ''
            if trocr_ready and img_orig is not None and line_info.get('box'):
                xs = [int(pt[0]) for pt in line_info['box']]
                ys = [int(pt[1]) for pt in line_info['box']]
                h_im, w_im = img_orig.shape[:2]
                x1, y1 = max(0, min(xs) - 8), max(0, min(ys) - 8)
                x2, y2 = min(w_im, max(xs) + 8), min(h_im, max(ys) + 8)
                if x2 > x1 and y2 > y1:
                    crop_rgb = Image.fromarray(cv2.cvtColor(img_orig[y1:y2, x1:x2], cv2.COLOR_BGR2RGB))
                    tr_res = recognize_line(crop_rgb)
                    if tr_res.get('success'):
                        trocr_line_text = tr_res.get('text', '')
                        if trocr_line_text:
                            trocr_lines.append(trocr_line_text)
            line_crops.append({
                'text': line_info['text'],
                'trocr_text': trocr_line_text,
                'confidence': line_info['confidence'],
                'crop_filename': fname,
            })

    trocr_text = '\n'.join(trocr_lines)
    providers = []
    if status['available']:
        providers.append(f'Tesseract ({best_variant})')
    if hw_res['available']:
        providers.append(hw_res['provider'])
    if trocr_text:
        providers.append('Microsoft TrOCR')

    quality = 'good' if (len(combined_text) >= 40 and not warning) else 'fair'
    return {
        'success': True,
        'text': combined_text,
        'tesseract_text': tesseract_text,
        'handwriting_text': hw_text,
        'trocr_text': trocr_text,
        'error': None,
        'warning': warning,
        'tesseract_missing': not status['available'],
        'quality_indicator': quality,
        'psm_used': f'--oem 3 --psm 6 ({best_variant})' if status['available'] else 'RapidOCR',
        'providers': providers,
        'line_confidences': line_confidences,
        'line_crops': line_crops,
    }


DOSAGE_RE = re.compile(r'\b([0-9Oo]+(?:\.[0-9Oo]+)?\s*(?:mg|mcg|g|ml|iu|units|tab|tabs|cap|caps))\b', re.IGNORECASE)
FREQ_PATTERN_RE = re.compile(r'\b([01]\s*[-–/]\s*[01]\s*[-–/]\s*[01])\b')
TEXT_FREQ_RE = re.compile(
    r'\b(once\s+daily|twice\s+daily|thrice\s+daily|three\s+times\s+a\s+day|two\s+times\s+a\s+day|'
    r'od|bd|bid|tds|tid|qid|qd|hs|sos|daily)\b',
    re.IGNORECASE,
)
DURATION_RE = re.compile(r'\b(?:for\s+)?(\d+\s*(?:days?|weeks?|months?))\b', re.IGNORECASE)
FOOD_BEFORE_RE = re.compile(r'\b(before\s+food|before\s+meal|empty\s+stomach|ac)\b', re.IGNORECASE)
FOOD_AFTER_RE = re.compile(r'\b(after\s+food|after\s+meal|pc)\b', re.IGNORECASE)
FOOD_WITH_RE = re.compile(r'\b(with\s+food|with\s+meal)\b', re.IGNORECASE)
MED_PREFIX_RE = re.compile(r'^(?:tab\.?|cap\.?|syr\.?|inj\.?|rx\.?|\d+[\.\)])\s*', re.IGNORECASE)


def parse_prescription_text(raw_text: str) -> List[Dict]:
    """
    Extract structured medicine candidates from OCR text using conservative regex/NLP rules.
    Never invents medicine names or dosages; flags uncertain fields for manual verification.
    """
    if not raw_text or not raw_text.strip():
        return []

    candidates: List[Dict] = []
    lines = [line.strip() for line in raw_text.splitlines() if line.strip()]

    for line in lines:
        lower = line.lower()
        if any(skip in lower for skip in ('dr.', 'doctor', 'hospital', 'clinic', 'date:', 'patient', 'age:', 'signature', 'dea#', 'lic #', 'address', 'refill')):
            if not DOSAGE_RE.search(line) and not FREQ_PATTERN_RE.search(line):
                continue

        dosage_match = DOSAGE_RE.search(line)
        freq_num_match = FREQ_PATTERN_RE.search(line)
        freq_text_match = TEXT_FREQ_RE.search(line)
        duration_match = DURATION_RE.search(line)

        if not (dosage_match or freq_num_match or freq_text_match):
            continue

        dosage = ''
        if dosage_match:
            raw_dosage = dosage_match.group(1)
            # Fix common OCR O/0 confusion inside numeric dosage prefix only
            m_num = re.match(r'^([0-9Oo\.]+)(\s*.*)$', raw_dosage)
            if m_num:
                num_fixed = m_num.group(1).replace('O', '0').replace('o', '0')
                if any(ch.isdigit() for ch in num_fixed):
                    dosage = num_fixed + m_num.group(2)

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
            if ft in ('od', 'qd', 'once daily', 'daily'):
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

        name_part = MED_PREFIX_RE.sub('', line)
        cut_positions = [
            m.start() for m in (dosage_match, freq_num_match, freq_text_match) if m is not None
        ]
        if cut_positions:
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

        from core.medicine_matcher import match_medicine_candidates
        match_info = match_medicine_candidates(medicine_name, dosage)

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
            'suggestions': match_info['suggestions'],
            'verification_status': match_info['verification_status'],
        })

    return candidates
