import os
from flask import Flask, session
from flask_login import current_user
from config import Config
from app.extensions import db, login_manager, csrf
from app.models import User, Notification
from app.translations import get_translator


def create_app(config_class=Config):
    app = Flask(__name__)
    app.config.from_object(config_class)

    os.makedirs(app.config['UPLOAD_FOLDER'], exist_ok=True)
    os.makedirs(os.path.join(app.root_path, '..', 'instance'), exist_ok=True)

    db.init_app(app)
    login_manager.init_app(app)
    csrf.init_app(app)

    @login_manager.user_loader
    def load_user(user_id):
        return db.session.get(User, int(user_id))

    @app.context_processor
    def inject_globals():
        lang = 'en'
        if current_user.is_authenticated:
            lang = current_user.language or 'en'
        elif 'lang' in session:
            lang = session['lang']

        unread_count = 0
        if current_user.is_authenticated:
            unread_count = Notification.query.filter_by(
                recipient_id=current_user.id, is_read=False
            ).count()

        return {
            't': get_translator(lang),
            'current_lang': lang,
            'unread_notifications_count': unread_count,
        }

    from app.auth.routes import auth_bp
    from app.dashboard.routes import dashboard_bp
    from app.prescriptions.routes import prescriptions_bp
    from app.medicines.routes import medicines_bp
    from app.reminders.routes import reminders_bp
    from app.caregivers.routes import caregivers_bp
    from app.history.routes import history_bp

    app.register_blueprint(auth_bp)
    app.register_blueprint(dashboard_bp)
    app.register_blueprint(prescriptions_bp)
    app.register_blueprint(medicines_bp)
    app.register_blueprint(reminders_bp)
    app.register_blueprint(caregivers_bp)
    app.register_blueprint(history_bp)

    with app.app_context():
        db.create_all()

    return app
