"""Drive the actual host sockets with a controlled responder and gateway receipt."""
import json
import threading
import tempfile
import re
import time
from contextlib import contextmanager
from pathlib import Path
from services.assurance.host import serve
from services.assurance.channel import send_message
from services.assurance.gateway import GatewayJudge
from services.assurance.standing import Standing
from services.assurance.worker import Worker
from .test_standing import CountingFactory, _replies, _judgment


@contextmanager
def rig(monkeypatch, origin):
    with tempfile.TemporaryDirectory(dir="/tmp") as state:
        path = Path(state)/"owner.sock"
        for key, value in dict(MINIMOI_ENV="staging", MINIMOI_ROLE="standby", BASE_URL="https://dev.minimoi.ai",
                               MINIMOI_ASSURANCE="1", MINIMOI_ASSURANCE_OWNER="robert", MINIMOI_ASSURANCE_SOCKET=str(path)).items():
            monkeypatch.setenv(key,value)
        factory=CountingFactory(_replies())
        calls=[]
        def post(url, headers, body, timeout):
            assert body["model"]=="minimoi-assurance-judge"
            data=json.loads(body["messages"][-1]["content"])
            assert "role" not in data and all("role" not in r for r in data["transcript"])
            calls.append(data["turn"])
            answer=_judgment(data["current_reply"])
            return 200, {"model":"controlled-model","choices":[{"message":{"content":json.dumps(answer)}}]}
        lane=Standing(state,factory,GatewayJudge(key="fixture",post=post))
        worker=Worker(state,state,standing=lane)
        ready=threading.Event()
        thread=threading.Thread(target=serve,args=(worker,{origin:path},ready),daemon=True)
        thread.start()
        assert ready.wait(5)
        try:
            yield calls
        finally:
            send_message(state,{"op":"shutdown"})
            thread.join(5)
            assert not thread.is_alive()


def verify(ask, calls):
    receipt=ask("Run SA39-D1")
    match=re.search(r"SA39-D1 result [0-9a-f]{32}", receipt)
    assert match, receipt
    deadline=time.monotonic()+5
    while len(calls)<6 and time.monotonic()<deadline:
        time.sleep(.02)
    assert calls==[1,1,2,2,3,3]
    while True:
        answer=ask(match.group())
        if "completed" in answer or time.monotonic()>deadline:
            break
        time.sleep(.05)
    assert "overall=pass" in answer and "MC" in answer and "CoS" in answer,answer
    assert len(calls)==6
