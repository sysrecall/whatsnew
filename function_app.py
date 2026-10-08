"""Azure Functions (Python v2 programming model) entry point.

One Function App, five independently-triggered functions. Each is a Blueprint so it
can scale (and be disabled) on its own.
"""

import azure.functions as func

from functions.evaluate_job import bp as evaluate_bp
from functions.maintenance import bp as maintenance_bp
from functions.scrape_job import bp as scrape_bp
from functions.search_jobs import bp as search_bp
from functions.send_notification import bp as notify_bp

app = func.FunctionApp()
for _bp in (search_bp, scrape_bp, evaluate_bp, notify_bp, maintenance_bp):
    app.register_functions(_bp)
