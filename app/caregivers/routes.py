import secrets
from flask import Blueprint, render_template, redirect, url_for, flash, request
from flask_login import login_required, current_user
from app.extensions import db
from app.models import CaregiverLink, Notification, User

caregivers_bp = Blueprint('caregivers', __name__, url_prefix='/caregivers')


@caregivers_bp.route('/')
@login_required
def index():
    if current_user.is_elderly:
        links = CaregiverLink.query.filter_by(elderly_user_id=current_user.id).order_by(CaregiverLink.created_at.desc()).all()
        return render_template('caregivers/index.html', links=links)
    else:
        links = CaregiverLink.query.filter_by(caregiver_user_id=current_user.id).order_by(CaregiverLink.created_at.desc()).all()
        return render_template('caregivers/index.html', links=links)


@caregivers_bp.route('/generate-code', methods=['POST'])
@login_required
def generate_code():
    if not current_user.is_elderly:
        flash('Only elderly users can generate caregiver invitation codes.', 'warning')
        return redirect(url_for('caregivers.index'))

    code = secrets.token_hex(4).upper()
    link = CaregiverLink(
        elderly_user_id=current_user.id,
        invitation_code=code,
        status='pending_code'
    )
    db.session.add(link)
    db.session.commit()
    flash(f'Invitation code generated: {code}', 'success')
    return redirect(url_for('caregivers.index'))


@caregivers_bp.route('/request-link', methods=['POST'])
@login_required
def request_link():
    if not current_user.is_caregiver:
        flash('Only caregivers can enter an invitation code.', 'warning')
        return redirect(url_for('caregivers.index'))

    code = request.form.get('invitation_code', '').strip().upper()
    if not code:
        flash('Please enter an invitation code.', 'danger')
        return redirect(url_for('caregivers.index'))

    link = CaregiverLink.query.filter_by(invitation_code=code, status='pending_code').first()
    if not link:
        flash('Invalid or already used invitation code.', 'danger')
        return redirect(url_for('caregivers.index'))

    existing = CaregiverLink.query.filter_by(
        elderly_user_id=link.elderly_user_id,
        caregiver_user_id=current_user.id
    ).filter(CaregiverLink.status.in_(['pending_approval', 'approved'])).first()
    if existing:
        flash('You already have an active or pending link with this user.', 'info')
        return redirect(url_for('caregivers.index'))

    link.caregiver_user_id = current_user.id
    link.status = 'pending_approval'
    notif = Notification(
        recipient_id=link.elderly_user_id,
        related_user_id=current_user.id,
        notification_type='caregiver_request',
        message=f'Caregiver {current_user.name} ({current_user.email}) requested to link with your account.'
    )
    db.session.add(notif)
    db.session.commit()
    flash('Link request sent. Waiting for the elderly user to approve.', 'success')
    return redirect(url_for('caregivers.index'))


@caregivers_bp.route('/approve/<int:link_id>', methods=['POST'])
@login_required
def approve_link(link_id):
    link = CaregiverLink.query.get_or_404(link_id)
    if link.elderly_user_id != current_user.id:
        flash('Unauthorized action.', 'danger')
        return redirect(url_for('caregivers.index'))

    if link.status != 'pending_approval':
        flash('This request is not awaiting approval.', 'warning')
        return redirect(url_for('caregivers.index'))

    link.status = 'approved'
    if link.caregiver_user_id:
        notif = Notification(
            recipient_id=link.caregiver_user_id,
            related_user_id=current_user.id,
            notification_type='caregiver_request',
            message=f'{current_user.name} approved your caregiver link request.'
        )
        db.session.add(notif)
    db.session.commit()
    flash('Caregiver access approved.', 'success')
    return redirect(url_for('caregivers.index'))


@caregivers_bp.route('/revoke/<int:link_id>', methods=['POST'])
@login_required
def revoke_link(link_id):
    link = CaregiverLink.query.get_or_404(link_id)
    if link.elderly_user_id != current_user.id and link.caregiver_user_id != current_user.id:
        flash('Unauthorized action.', 'danger')
        return redirect(url_for('caregivers.index'))

    link.status = 'revoked'
    db.session.commit()
    flash('Caregiver link removed.', 'info')
    return redirect(url_for('caregivers.index'))


@caregivers_bp.route('/notifications')
@login_required
def notifications():
    notifs = Notification.query.filter_by(recipient_id=current_user.id).order_by(Notification.created_at.desc()).limit(100).all()
    return render_template('caregivers/notifications.html', notifications=notifs)


@caregivers_bp.route('/notifications/mark-read', methods=['POST'])
@login_required
def mark_notifications_read():
    Notification.query.filter_by(recipient_id=current_user.id, is_read=False).update({'is_read': True})
    db.session.commit()
    flash('All notifications marked as read.', 'success')
    return redirect(url_for('caregivers.notifications'))
