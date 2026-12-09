import logging
import threading
from typing import Dict, List, Optional, Union

from PIL import Image

logger = logging.getLogger(__name__)

MODEL_ID = 'microsoft/trocr-base-handwritten'
_lock = threading.Lock()
_processor = None
_model = None
_load_error: Optional[str] = None


def check_trocr_status() -> Dict:
    """Check whether PyTorch and Transformers are installed and importable."""
    try:
        import torch  # noqa: F401
        import transformers  # noqa: F401
        return {
            'available': True,
            'model_id': MODEL_ID,
            'loaded': _model is not None,
            'error': None,
        }
    except Exception as exc:
        return {
            'available': False,
            'model_id': MODEL_ID,
            'loaded': False,
            'error': str(exc),
        }


def _get_model():
    """Lazily load and cache microsoft/trocr-base-handwritten on CPU."""
    global _processor, _model, _load_error
    if _model is not None and _processor is not None:
        return _processor, _model

    with _lock:
        if _model is not None and _processor is not None:
            return _processor, _model
        try:
            import torch
            from transformers import TrOCRProcessor, VisionEncoderDecoderModel

            logger.info('Loading TrOCR model %s on CPU...', MODEL_ID)
            _processor = TrOCRProcessor.from_pretrained(MODEL_ID)
            _model = VisionEncoderDecoderModel.from_pretrained(MODEL_ID)
            _model.to(torch.device('cpu'))
            _model.eval()
            _load_error = None
            return _processor, _model
        except Exception as exc:
            _load_error = str(exc)
            logger.exception('Failed to load TrOCR model: %s', exc)
            return None, None


def recognize_line(image_input: Union[str, Image.Image]) -> Dict:
    """Run Microsoft TrOCR on a single cropped line image."""
    status = check_trocr_status()
    if not status['available']:
        return {'success': False, 'text': '', 'error': status['error']}

    processor, model = _get_model()
    if processor is None or model is None:
        return {'success': False, 'text': '', 'error': _load_error or 'TrOCR model unavailable.'}

    try:
        import torch

        if isinstance(image_input, str):
            with Image.open(image_input) as img:
                rgb_img = img.convert('RGB')
        else:
            rgb_img = image_input.convert('RGB')

        pixel_values = processor(images=rgb_img, return_tensors='pt').pixel_values
        with torch.no_grad():
            generated_ids = model.generate(pixel_values, max_new_tokens=64)
        text = processor.batch_decode(generated_ids, skip_special_tokens=True)[0].strip()
        return {'success': True, 'text': text, 'error': None}
    except Exception as exc:
        logger.exception('TrOCR inference failed: %s', exc)
        return {'success': False, 'text': '', 'error': str(exc)}


def recognize_lines(line_images: List[Union[str, Image.Image]]) -> Dict:
    """Run TrOCR over a list of cropped line images and return combined & per-line text."""
    results = []
    texts = []
    for img in line_images:
        res = recognize_line(img)
        results.append(res)
        if res['success'] and res['text']:
            texts.append(res['text'])
    return {
        'available': check_trocr_status()['available'],
        'lines': results,
        'text': '\n'.join(texts),
        'error': _load_error,
    }
