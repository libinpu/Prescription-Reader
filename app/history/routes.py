from datetime import datetime
from flask import Blueprint, render_template, request
from flask_login import login_required, current_user
from app.models import DoseRecord, Medicine

history_bp = Blueprint('history', __name__, url_prefix='/history')


@history_bp.route('/')
@login_required
def index():
    status_filter = request.args.get('status', '').strip()
    medicine_filter = request.args.get('medicine_id', '').strip()
    date_filter = request.args.get('date', '').strip()
    search_query = request.args.get('q', '').strip()
    page = request.args.get('page', 1, type=int)

    query = DoseRecord.query.join(Medicine).filter(DoseRecord.user_id == current_user.id)

    if status_filter:
        query = query.filter(DoseRecord.status == status_filter)
    if medicine_filter.isdigit():
        query = query.filter(DoseRecord.medicine_id == int(medicine_filter))
    if date_filter:
        try:
            dt = datetime.strptime(date_filter, '%Y-%m-%d').date()
            query = query.filter(DoseRecord.scheduled_date == dt)
        except ValueError:
            pass
    if search_query:
        query = query.filter(Medicine.medicine_name.ilike(f'%{search_query}%'))

    pagination = query.order_by(DoseRecord.scheduled_date.desc(), DoseRecord.scheduled_time.desc()).paginate(
        page=page, per_page=20, error_out=False
    )
    medicines = Medicine.query.filter_by(user_id=current_user.id).order_by(Medicine.medicine_name.asc()).all()

    return render_template(
        'history/index.html',
        records=pagination.items,
        pagination=pagination,
        medicines=medicines,
        status_filter=status_filter,
        medicine_filter=medicine_filter,
        date_filter=date_filter,
        search_query=search_query,
    )
