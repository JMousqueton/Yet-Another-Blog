"""Entry point. Application setup lives in core.py, routes in routes/.

Run with ``python app.py``. Importing this module wires everything together and
re-exports core's public names so ``import app`` keeps working for tests/tools.
"""
import os

from apscheduler.schedulers.background import BackgroundScheduler

from core import *  # noqa: F401,F403  (re-export for `import app`)
from core import (  # noqa: F401
    LANGUAGES, SCHEDULER_INTERVAL, app, limiter, purge_old_views, update_scheduled_posts,
)
import routes  # noqa: F401  (registers all routes)

# Initialize scheduler for auto-publishing scheduled posts
scheduler = BackgroundScheduler()
app.extensions['scheduler'] = scheduler  # read by /healthz
scheduler.add_job(func=update_scheduled_posts, trigger="interval", minutes=SCHEDULER_INTERVAL)
scheduler.add_job(func=purge_old_views, trigger="interval", hours=24)  # Run daily
# Set SCHEDULER_ENABLED=false on processes that must not run the jobs (e.g. extra web workers).
if os.getenv('SCHEDULER_ENABLED', 'true').lower() in ('true', '1', 't', 'yes'):
    scheduler.start()


if __name__ == '__main__':
    # Run update once at startup
    update_scheduled_posts()
    
    # Get configuration from environment
    host = os.getenv('HOST', '0.0.0.0')
    port = int(os.getenv('PORT', '5000'))
    debug = os.getenv('DEBUG', 'False').lower() in ('true', '1', 't')
    
    print(f"🚀 Starting {app.config['APP_NAME']} (ID: {app.config['APP_ID']})")
    print(f"📍 Server: http://{host}:{port}")
    print(f"🌍 Languages: {', '.join(LANGUAGES.keys())}")
    print(f"⏰ Auto-publish interval: {SCHEDULER_INTERVAL} minutes")
    
    # Start the app
    app.run(debug=debug, host=host, port=port)
