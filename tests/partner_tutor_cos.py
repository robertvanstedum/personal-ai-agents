"""Chief of Staff's own app with two test routes, for her image's own start command. All data is made up."""
import time

import partner_tutor_processes

partner_tutor_processes.isolate()

import domains.cos.chief_of_staff as cos  # noqa: E402  loading it runs the scheduler's own start-up

assert cos._bindings is not None and cos._bindings.on_stop is not None
app = cos.app


@app.post('/internal/test/stop/<turn>')
def stop(turn):
    cos._stop_history_turn(turn)
    return {}


@app.post('/internal/test/spoken/<int:seconds>')
def spoken(seconds):
    time.sleep(seconds)
    return {}


print('READY', flush=True)
