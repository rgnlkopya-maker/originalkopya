"""Start the MoliApp-only timed workshop check in the serving worker."""
import os
from threading import Event, Thread


def post_worker_init(worker):
    if os.environ.get("RENDER_SERVICE_ID") != "srv-d4vghsmmcj7s73dn6fdg":
        return
    from core.workshop_duration_alerts import run_alert_loop

    stop = Event()
    worker.moli_workshop_alert_stop = stop
    Thread(target=run_alert_loop, args=(stop,), name="moli-workshop-alerts", daemon=True).start()


def worker_exit(server, worker):
    stop = getattr(worker, "moli_workshop_alert_stop", None)
    if stop is not None:
        stop.set()
