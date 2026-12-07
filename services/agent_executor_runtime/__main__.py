"""Fixed installed root entrypoint; no environment switch or plugin factories."""
import json
import os
import signal
import sys
import threading
from .configuration import load,need,CONFIG,REVIEWER_CONFIG
from .factory import compose_controller,compose_watchdog,separate,validate


def main():
    need(sys.platform=='linux' and os.geteuid()==0 and len(sys.argv) in (2,3)
         and (sys.argv[1] in ('controller','watchdog','validate') and sys.argv[2:] in ([],['reviewer']) or sys.argv[1:]==['admissions']))
    if sys.argv[1]=='admissions':
        from .admissions import run as admit
        stopped=threading.Event()
        for sig in (signal.SIGTERM,signal.SIGINT):signal.signal(sig,lambda *_:stopped.set())
        admit(stopped);return 0
    config=load(REVIEWER_CONFIG if sys.argv[2:] else CONFIG);mode=sys.argv[1]
    # Never for the watchdog: containment must not wait on the other installation.
    if sys.argv[2:] and mode!='watchdog':separate(load(CONFIG),config)
    if mode=='validate':
        validate(config);print(json.dumps({'state':'installed_configuration_valid','qualified':False}));return 0
    if mode=='watchdog':
        from services.agent_executor_operator.watchdog import run
        stopped=threading.Event()
        for sig in (signal.SIGTERM,signal.SIGINT):signal.signal(sig,lambda *_:stopped.set())
        run(compose_watchdog(config),stopped);return 0
    from core.mc_delegation_runner.runner import run_once
    controller=compose_controller(config);runtime=controller.runtime
    for sig in (signal.SIGTERM,signal.SIGINT):signal.signal(sig,runtime.request_stop)
    try:
        runtime.freeze_left_children();runtime.contact(announced='online');runtime.start_contact()
        while not runtime.stop_requested.is_set():
            try:
                result=run_once(runtime.dispatcher,runtime.cfg)
                print(json.dumps({k:result.get(k) for k in ('state','request_id','code')}),flush=True)
            except Exception:
                # No request, credential, database error or provider body in logs.
                print('{"state":"pass_failed","code":"enrolled_runtime_unavailable"}',flush=True)
            runtime.stop_requested.wait(runtime.values.contact_interval_s)
        return 0
    finally:
        try:runtime.request_stop();runtime.graceful_stop()
        finally:controller.close()

if __name__=='__main__':
    try:raise SystemExit(main())
    except Exception:
        print('{"state":"refused","code":"enrolled_runtime_unavailable"}',file=sys.stderr)
        raise SystemExit(1)
