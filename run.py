import os
from app import create_app
from app.reminders.scheduler import start_scheduler

app = create_app()

if os.environ.get('WERKZEUG_RUN_MAIN') == 'true' or not app.debug:
    start_scheduler(app)

if __name__ == '__main__':
    app.run(host='127.0.0.1', port=5000, debug=True)
