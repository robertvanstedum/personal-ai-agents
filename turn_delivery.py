"""Local prototype. The portal authenticates the user, the scheduler checks every receipt."""
from contextlib import closing
from io import BytesIO
import re
import sqlite3
from urllib.parse import urlencode

from bound_outputs import download
from domains.cos.history import HistoryRefused
from core.identity import resolve_user_id
from flask import abort, send_file


class TurnDelivery:
    def __init__(self, sink):
        self.sink = sink

    @staticmethod
    def identity(request):
        if request.headers.get('X-Minimoi-User-Tier') != 'owner':
            raise PermissionError
        owner=str(resolve_user_id(request) or '')
        chat=request.args.getlist('conversation_id')
        if not owner or len(chat)!=1 or not chat[0]:
            raise PermissionError
        return owner,chat[0]

    def get(self, ref, owner, chat):
        if not re.fullmatch('[0-9a-f]{32}',ref):
            raise PermissionError
        return download(self.sink.outputs,self.sink.bindings,ref,owner=owner,chat=chat,
                        permitted=self.sink.permitted,history=self.sink.history)

    def links(self, owner, chat, turn=None):
        query="""SELECT f.id FROM files f JOIN turns t ON t.id=f.batch
                 WHERE t.state='published' AND t.owner=? AND t.chat=?"""
        values=[owner,chat]
        if turn is not None:
            query+=' AND t.turn=?'
            values.append(turn)
        with closing(sqlite3.connect(self.sink.outputs.path)) as db:
            rows=db.execute(query+' ORDER BY f.rowid DESC LIMIT 50',values).fetchall()
        result=[]
        for ref, in rows:
            try:
                name,data=self.get(ref,owner,chat)
            except (PermissionError, HistoryRefused):
                continue
            url='files/turn/'+ref+'?'+urlencode({'conversation_id':chat})
            result.append(dict(name=name,bytes=len(data),url=url,path="turn/"+ref,conversation_id=chat))
        return result

    def saved(self, result, kept, binding, status):
        if (not kept or not binding or binding.get('origin')!='owner' or
                not status.get('reply_saved') or status.get('status')!='answered'
                or not result.output_receipts):
            return []
        valid={item['url'] for item in result.output_receipts}
        return [item for item in self.links(binding['principal'],kept['conversation_id'],result.turn_id)
                if item['url'].split('?')[0] in valid]

    def listing(self,request):
        try:
            return self.links(*self.identity(request))
        except (PermissionError, HistoryRefused):
            return []

    def serve(self,request,ref):
        try:
            name,data=self.get(ref,*self.identity(request))
        except (PermissionError, HistoryRefused):
            abort(404)
        response=send_file(BytesIO(data),as_attachment=True,download_name=name,
                           mimetype='application/octet-stream',conditional=False,etag=False)
        response.headers['Cache-Control']='private, no-store'
        response.headers['X-Content-Type-Options']='nosniff'
        return response
