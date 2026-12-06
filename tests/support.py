from __future__ import annotations

from contextlib import contextmanager
from pathlib import Path
import threading

from solo.ledger import Ledger,dumps
from solo.runtime import Engine
from solo.server import server


def answer(text):
    return {'type':'message','role':'assistant','content':[{'type':'output_text','text':text}]}


def call(ident,name,**args):
    return {'type':'function_call','call_id':ident,'name':name,'arguments':dumps(args)}


def result(messages,ident):
    import json
    return next(json.loads(m['output']) for m in messages if m.get('type')=='function_call_output' and m['call_id']==ident)


class Fixture:
    def __init__(self,*steps):self.steps=iter(steps);self.requests=[]
    def answer(self,messages,tools,max_tokens,stop,on_text=None):
        self.requests.append((messages[:],tools,max_tokens))
        step=next(self.steps)
        return (step(messages,tools) if callable(step) else step),(37,19)


@contextmanager
def web(tmp_path,fixture,**kwargs):
    ledger=Ledger(tmp_path/'state');engine=Engine(ledger,fixture,**kwargs)
    with server(engine) as app:
        t=threading.Thread(target=app.serve_forever,daemon=True);t.start()
        try:yield f'http://127.0.0.1:{app.server_port}',engine
        finally:
            if engine.active:engine.cancel(engine.active.id)
            if engine.worker:engine.worker.join(timeout=40)
            app.shutdown();t.join(timeout=4)
