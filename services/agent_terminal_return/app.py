"""Identifier-only companion receiver. No work consumer/model/epoch lifecycle."""
from flask import Flask, jsonify
from core.lead_wake.publication import Publication
from core.lead_wake.inbox import Inbox, Conflict
from core.lead_wake.transport import blueprint


class TerminalPublication(Publication):
    def resolve(self,operation_id):
        row=super().resolve(operation_id)
        if row['packet']['kind']!='task_terminal_status':raise Conflict('terminal status required')
        return row


class RejectWake:
    def deliver(self,**kwargs):raise ValueError('wake not supported')
    def lookup(self,**kwargs):raise ValueError('wake not supported')


def create_app(*,reader,host,principal,lead,environment,state_dir,ingress_token):
    """Trusted startup dependencies only; never constructed from HTTP fields."""
    if lead not in ('mc','cos') or environment not in ('dev','prod') or not principal:
        raise ValueError('pinned receiver scope required')
    inbox=Inbox(state_dir/'terminal-attempts.sqlite',lambda _:(_ for _ in ()).throw(ValueError('wake disabled')))
    publication=TerminalPublication(journal=inbox,reader=reader,host=host,principal=principal,lead=lead,environment=environment)
    app=Flask(__name__);app.config['MAX_CONTENT_LENGTH']=4096
    app.register_blueprint(blueprint(token=ingress_token,inbox=RejectWake(),publication=publication))
    @app.get('/healthz')
    def health():
        # Bounded process liveness only: no remote call and no claim of access.
        return jsonify(status='running',terminal_only=True)
    app.extensions['terminal_return']={'publication':publication,'inbox':inbox}
    return app
