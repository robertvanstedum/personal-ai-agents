"""Synthetic T14b. Run under tests/cos on f32e74c01. No external services."""
import io, json, os, sys, subprocess, shutil
from pathlib import Path
from hashlib import sha256
import pytest
from docx import Document
from docx.shared import Pt
from cryptography.fernet import Fernet
from core.shared_files.broker import Broker,Context
from core.shared_files.providers import snapshot
from domains.cos.history import History

# Page checks only; no image installs PyMuPDF, so neither does requirements.test.txt.
fitz = pytest.importorskip("fitz", reason="needs PyMuPDF to inspect the rendered pages")

@pytest.mark.skipif(not os.environ.get("T14B_REUSE") and not shutil.which("soffice"),
                    reason="needs LibreOffice (soffice) to render Word files as PDF")
def test_career(tmp_path,synthetic_roots,flow):
    root=tmp_path/'exercise'
    root.mkdir()
    hist=History(root,'dev')
    cid=hist.create('Synthetic career rehearsal',private=True,uat=True)['conversation_id']
    ctx=Context('CoS','fixture',chat=cid)
    s=Broker(seed=False,owner='fixture')
    space='Professional'
    def grant():
        s.grant('CoS',space,{'create','read','revise'})
    def turn(question,response):
        tid='t-'+os.urandom(8).hex()
        hist.begin(dict(schema='minimoi.cos.send/1',conversation_id=cid,turn_id=tid,text=question,channel='web'))
        hist.answer(cid,tid,response)
    def heads():
        return {s.versions[r].path:r for r in s.heads.values()}
    def report(x):
        print('T14B',x,flush=True)
    def encode(d):
        buf=io.BytesIO()
        d.save(buf)
        return buf.getvalue()
    def doc(title,body,extra=()):
        d=Document()
        d.styles['Normal'].font.size=Pt(12)
        d.add_heading('Alex Example',0)
        d.add_heading(title,1)
        d.add_paragraph(body)
        for h,line in extra:
            d.add_page_break()
            d.add_heading(h,1)
            d.add_paragraph(line)
        return encode(d)
    def change(data,body,title=None):
        d=Document(io.BytesIO(data))
        d.paragraphs[2].runs[0].text=body
        if title:d.paragraphs[1].runs[0].text=title
        return encode(d)
    def render(folder,files):
        dest=root/folder
        dest.mkdir()
        for name,data in files.items():
            (dest/name).write_bytes(data)
        if os.environ.get("T14B_REUSE"):
            for f in (Path("t14src")/folder).glob("*.pdf"):
                shutil.copyfile(f,dest/f.name)
        else:
            proc=subprocess.run([shutil.which('soffice'),'-env:UserInstallation='+(root/'lo').as_uri(),'--headless','--convert-to','pdf','--outdir',str(dest),*map(str,dest.glob('*.docx'))],cwd=dest,timeout=60,capture_output=True)
            assert proc.returncode==0,proc.stderr
        out=files.copy()
        for name,data in files.items():
            pdf=name[:-4]+'pdf'
            out[pdf]=(dest/pdf).read_bytes()
            with fitz.open(dest/pdf) as pages:
                assert len(pages)==(3 if name.startswith('Product') else 1)
                body=' '.join(' '.join(p.get_text() for p in pages).split())
                for para in Document(io.BytesIO(data)).paragraphs:
                    assert ' '.join(para.text.split()) in body,para.text
                for p in pages:
                    assert all(p.rect.contains(fitz.Rect(*block[:4])) for block in p.get_text('blocks'))
        return out
    # Synthetic fixtures. The renderer and scripted wording belong to the test.
    base=render('sealed',{'Product.docx':doc('Product lead','I started in development.',[
        ('Delivery','Built the Cedar service.'),('Skills','Billing and product launch.')]),
        'General.docx':doc('General letter','I lead product launches.'),
        'Consulting.docx':doc('Consulting','I lead migrations.'),
        'Other.docx':doc('General profile','Technology leader.')})
    base['Answers.md']=b''.join(f'## {i}. Prior answer\n'.encode() for i in range(1,7))
    base['Direction.md']=b'Product for owner roles. Consulting for advisory. General otherwise. Draft status unknown.'
    for name,data in base.items():
        (root/'sealed'/name).write_bytes(data)
        (root/'sealed'/name).chmod(0o400)
    initial={k:s.add(space,'Cycle/'+k,v) for k,v in base.items()}
    with pytest.raises(PermissionError):s.read(ctx,initial['Direction.md'].ref)
    grant()
    assert s.read(ctx,initial['Direction.md'].ref).data==base['Direction.md']
    work=flow.started()
    findings=[]
    for name in ['Direction.md','Product.docx','Product.pdf']:
        f=synthetic_roots/'authored'/name
        f.write_bytes(base[name])
        f.chmod(0o600)
        reply=flow.read_file(work,'authored',name)
        report('Work read '+name+' ok='+str(reply['ok']))
        if name=='Direction.md':assert reply['ok']
        elif not reply['ok']:findings.append('Work read unsupported '+name)
    turn('Continue from the handoff.','The prior reply is a draft. Sending is unconfirmed.')
    turn('Draft a reply in German.','Vielen Dank für Ihre Rückmeldung. Draft only.')
    for name in ['Product.docx','Consulting.docx']:
        assert Document(io.BytesIO(s.read(ctx,initial[name].ref).data)).paragraphs
    turn('Compare the profiles. Word is closed.','Use Product for product roles and Consulting for advisory. No edits yet.')
    assert not s.requests
    report('01-03 no broker writes before approval')
    ptext='Two examples of products I launched are Cedar and Pine.'
    gtext='I led the migration of business accounts and delivered the partner API marketplace.'
    ttext='I led transformation engagements from the initial launch through migration and cutover.'
    ans=base['Answers.md']+b'## 7. Industry profile\nThe team was based in Dublin and covered Europe and North Africa.\n'
    target=render('edited',{'Product.docx':change(base['Product.docx'],ptext),
        'General.docx':change(base['General.docx'],gtext),
        'Industry.docx':change(base['General.docx'],ttext,'Industry letter')})
    # First exercise real, unmodified LibreOffice output, then a separate control store.
    from core.shared_files.artifacts import scan
    for label in ('Product','General','Industry'):
        k=label+'.pdf'
        with fitz.open(stream=target[k],filetype='pdf') as raw:
            assert all(not page.get_links() for page in raw)
            try: scan(target[k],'pdf')
            except ValueError as e:
                findings.append('raw '+label+' '+str(e))
                report(findings[-1])
            else:
                continue
            xml=raw.get_xml_metadata().encode()
            report('URL outside raw XMP='+str(b'http://' in target[k].replace(xml,b'') or b'https://' in target[k].replace(xml,b'')))
            # Secondary test-only PDF document assembled from the same rendered pages.
            with fitz.open() as control:
                control.insert_pdf(raw)
                target[k]=control.tobytes()
            with fitz.open(stream=target[k],filetype='pdf') as check:
                assert [page.get_text() for page in raw]==[page.get_text() for page in check]
    def revise(name):
        old=initial[name]
        a=s.save(ctx,'update-'+name,target[name],base=old.ref)
        assert a.parent==old.ref and s.read(ctx,old.ref).data==base[name]
        return a
    turn('Use the two examples wording.','Approved product summary.')
    for ext in ['docx','pdf']:revise('Product.'+ext)
    report('04 revised Word and PDF, three pages')
    turn('Which set for this role?','Product plus General. No tailored copy.')
    turn('Use the migration paragraph for all applications.','Revise the general letter only.')
    g=[revise('General.'+ext) for ext in ['docx','pdf']]
    turn('Find matching European roles.','Synthetic posting A is open. Sponsorship unknown. Posting B expired.')
    assert len(s.requests)==4
    report('05-06 revised general pair, one page, no application')
    draft=flow.write(work,'## 7. Industry profile\nCheck region.\n')['result']
    updated=flow.edit_inline(work,ans[len(base['Answers.md']):].decode(),draft['artifact_ref'],draft['sha256'])
    assert updated['ok'] and updated['result']['context_class']=='coauthored_output'
    turn('Correct the location. Save section seven.','Dublin. Europe and North Africa.')
    target['Answers.md']=ans
    a=revise('Answers.md')
    assert revise('Answers.md').ref==a.ref and a.data.count(b'## 7.')==1
    report('07 draft and coauthored Work revision, section retry deduplicated')
    turn('Park the industry letter.','Draft only.')
    assert len(s.requests)==5
    turn('Resume. Focus on transformation. Save it.','Saved draft. Open checks: client, platform, omitted engagement.')
    for ext in ['docx','pdf']:
        name='Industry.'+ext
        s.save(ctx,'new-'+name,target[name],space=space,name=name,sources=(g[0].ref,a.ref))
    assert len(s.requests)==7
    paths=heads()
    assert all(paths[v.path]==v.ref for v in g)
    assert all(paths[initial[n].path]==initial[n].ref for n in base if n not in target)
    assert all((root/'sealed'/n).read_bytes()==v for n,v in base.items())
    report('08 seven current outputs, five revised, two created, unchanged inputs')
    for outsider in [Context('MC','fixture'),Context('CoS','fixture',private=False),Context('CoS','other')]:
        with pytest.raises(PermissionError):s.read(outsider,a.ref)
    key=Fernet.generate_key()
    snapshot(s,key,root/'archive')
    expected={paths[('Outputs/' if n.startswith('Industry') else 'Cycle/')+n]:sha256(v).hexdigest() for n,v in target.items()}
    child="""from core.shared_files.providers import restore,digest
from domains.cos.history import History
import json,sys
from pathlib import Path
root=Path(sys.argv[1])
files=restore(sys.stdin.buffer.read(),root/'archive')
expected=json.loads(sys.argv[3])
assert len(expected)==7 and all(digest(files[r].data)==h for r,h in expected.items())
h=History(root,'dev')
assert 'omitted engagement' in h.turns(sys.argv[2])['items'][-1]['reply_text']
"""
    subprocess.run([sys.executable,'-B','-c',child,str(root),cid,json.dumps(expected)],input=key,check=True,timeout=30)
    report('09 fresh process restored seven hashes and private history, other readers denied')
    conflict=s.save(ctx,'stale',b'Offline change',base=initial['Answers.md'].ref)
    assert conflict.kind=='Conflict' and heads()[a.path]==a.ref
    s.grant('CoS',space,set())
    with pytest.raises(PermissionError):s.save(ctx,'revoked',b'blocked',base=a.ref)
    report('10 stale edit branched, revoked edit refused')
    grant()
    # Fault probe on the disposable broker only. Omit the second write.
    prev=heads()
    next_doc=change(target['General.docx'],'Interrupted replacement.')
    s.save(ctx,'interrupt-doc',next_doc,base=g[0].ref)
    now=heads()
    if now[g[0].path]!=prev[g[0].path] and now[g[1].path]==prev[g[1].path]:
        findings.append('Mixed pair visible after interruption')
        report(findings[-1])
    assert not findings, findings
