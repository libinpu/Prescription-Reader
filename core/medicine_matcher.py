import difflib
import re
from typing import Dict, List

# Conservative reference catalogue of common medicines (generic + brand + typical strengths).
# Used ONLY to suggest candidates for human review; never auto-approves or rewrites OCR output.
MEDICINE_CATALOGUE: List[Dict] = [
    {'generic': 'Metoprolol', 'brands': ['Betaloc', 'Lopressor', 'Toprol'], 'strengths': ['25mg', '50mg', '100mg'], 'description': 'Beta-blocker used to treat high blood pressure, chest pain, and heart conditions.'},
    {'generic': 'Dorzolamide', 'brands': ['Dorzolamidum', 'Trusopt'], 'strengths': ['10mg', '20mg', '2%'], 'description': 'Carbonic anhydrase inhibitor used to lower pressure inside the eye (glaucoma).'},
    {'generic': 'Cimetidine', 'brands': ['Tagamet'], 'strengths': ['50mg', '200mg', '400mg'], 'description': 'H2 blocker used to reduce stomach acid and treat ulcers or acid reflux.'},
    {'generic': 'Oxprenolol', 'brands': ['Oxprelol', 'Trasicor'], 'strengths': ['20mg', '40mg', '50mg', '80mg'], 'description': 'Beta-blocker used for high blood pressure and heart rhythm management.'},
    {'generic': 'Metformin', 'brands': ['Glucophage', 'Glycomet'], 'strengths': ['500mg', '850mg', '1000mg'], 'description': 'First-line oral medicine used to control blood sugar in type 2 diabetes.'},
    {'generic': 'Atorvastatin', 'brands': ['Lipitor', 'Atorva'], 'strengths': ['10mg', '20mg', '40mg'], 'description': 'Statin used to lower cholesterol and reduce cardiovascular risk.'},
    {'generic': 'Amlodipine', 'brands': ['Norvasc', 'Amlong'], 'strengths': ['2.5mg', '5mg', '10mg'], 'description': 'Calcium channel blocker used to treat high blood pressure and angina.'},
    {'generic': 'Paracetamol', 'brands': ['Dolo', 'Crocin', 'Tylenol'], 'strengths': ['500mg', '650mg'], 'description': 'Pain reliever and fever reducer.'},
    {'generic': 'Pantoprazole', 'brands': ['Pan', 'Pantocid', 'Protonix'], 'strengths': ['20mg', '40mg'], 'description': 'Proton pump inhibitor (PPI) used to reduce stomach acid and treat GERD.'},
    {'generic': 'Aspirin', 'brands': ['Ecosprin', 'Disprin'], 'strengths': ['75mg', '150mg', '325mg'], 'description': 'Antiplatelet / pain reliever; low doses help prevent blood clots.'},
    {'generic': 'Losartan', 'brands': ['Cozaar', 'Losar'], 'strengths': ['25mg', '50mg', '100mg'], 'description': 'ARB medicine used to treat high blood pressure and protect kidneys.'},
    {'generic': 'Glimepiride', 'brands': ['Amaryl', 'Glimy'], 'strengths': ['1mg', '2mg', '4mg'], 'description': 'Sulfonylurea used to lower blood sugar in type 2 diabetes.'},
    {'generic': 'Levothyroxine', 'brands': ['Thyronorm', 'Eltroxin', 'Synthroid'], 'strengths': ['25mcg', '50mcg', '100mcg'], 'description': 'Thyroid hormone replacement for hypothyroidism.'},
    {'generic': 'Clopidogrel', 'brands': ['Plavix', 'Clopilet'], 'strengths': ['75mg'], 'description': 'Antiplatelet medicine used to prevent blood clots and stroke.'},
]


def _normalize_strength(val: str) -> str:
    return re.sub(r'\s+', '', (val or '').lower())


def match_medicine_candidates(ocr_name: str, ocr_dosage: str = '', top_k: int = 3) -> Dict:
    """
    Compare an OCR-extracted medicine name against the reference catalogue.
    Returns conservative suggestions for human review without modifying the original OCR text.
    """
    cleaned = re.sub(r'[^A-Za-z0-9\s\-]', '', (ocr_name or '')).strip()
    if not cleaned:
        return {'suggestions': [], 'verification_status': 'NEEDS MANUAL REVIEW'}

    norm_query = cleaned.lower()
    norm_dosage = _normalize_strength(ocr_dosage)
    scored: List[Dict] = []

    for entry in MEDICINE_CATALOGUE:
        terms = [entry['generic']] + entry['brands']
        best_term = ''
        best_ratio = 0.0
        for term in terms:
            ratio = difflib.SequenceMatcher(None, norm_query, term.lower()).ratio()
            if ratio > best_ratio:
                best_ratio = ratio
                best_term = term

        if best_ratio >= 0.62:
            strength_match = any(_normalize_strength(s) == norm_dosage for s in entry['strengths']) if norm_dosage else False
            scored.append({
                'matched_name': best_term,
                'generic_name': entry['generic'],
                'dosage_form': entry.get('form', 'Tablet'),
                'description': entry.get('description', ''),
                'similarity': round(best_ratio * 100, 1),
                'strength_match': strength_match,
                'reason': (
                    f"Matched '{best_term}' (generic: {entry['generic']}, "
                    f"{round(best_ratio * 100, 1)}% similarity"
                    + (", strength confirmed)" if strength_match else ")")
                ),
            })

    scored.sort(key=lambda x: (x['similarity'], x['strength_match']), reverse=True)
    top_matches = scored[:top_k]

    if top_matches and top_matches[0]['similarity'] >= 85.0:
        status = 'READY FOR REVIEW'
    else:
        status = 'NEEDS MANUAL REVIEW'

    return {
        'suggestions': top_matches,
        'verification_status': status,
    }
