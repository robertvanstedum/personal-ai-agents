"""Disposable ordinary host files outside the model workspace; no owner files or providers."""
import hashlib
import importlib.util
import io
import json
import os
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import patch
import zipfile

ROOT = Path(__file__).resolve().parents[2]
spec = importlib.util.spec_from_file_location('fixed_host_inspector', ROOT / 'scripts/mc_host/inspect.py')
H = importlib.util.module_from_spec(spec)
spec.loader.exec_module(H)


class HostReaderTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(dir=('/private/tmp' if os.path.isdir('/private/tmp') else None))
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)

    def read(self, name='ordinary.txt', op='read', **args):
        return H.run({'operation':op,'arguments':{'path':str(self.root / name),**args},
                      'expires_at':time.time()+20,'denied_paths':[], 'forbidden_values':['actual-executor-value']})

    def test_utf8_pages_have_whole_source_hash_and_reject_changed_source(self):
        p=self.root/'ordinary.txt';p.write_text('é🙂hello\n'*800)
        a=self.read(limit=7);self.assertEqual(a['status'],'done');d=a['data']
        self.assertEqual(d['sha256'],hashlib.sha256(p.read_bytes()).hexdigest())
        b=self.read(offset=d['next_offset'],limit=7,sha256=d['sha256'])
        self.assertEqual(d['text']+b['data']['text'],p.read_text()[:14])
        self.assertEqual(self.read(offset=1)['code'],'host_page_hash_required')
        p.write_text('changed')
        self.assertEqual(self.read(offset=1,sha256=d['sha256'])['code'],'host_source_changed')

    def test_secret_detection_is_whole_file_before_paging(self):
        for content in ['x'*3000+'\nAPI_TOKEN=abcdefghijk', '-----BEGIN OPENSSH PRIVATE KEY-----',
                        'password: xyz', '{"client_secret":"syntheticvalue"}', '{"nested":{"api_key":"value"}}', 'prefix actual-executor-value suffix', 'ghp_'+'a'*30]:
            with self.subTest(content_type=content[:10]):
                (self.root/'ordinary.txt').write_text(content)
                r=self.read(limit=1)
                self.assertEqual(r,{'status':'refused','code':'host_secret_detected','data':{}})

    # --- what program code may say, and what still refuses it (the owner, 11 Dec: Master Craftsman reads code) ---
    CODE = [
        ('a.py', 'self._token = ...'), ('a.py', 'client = Client(token=token, api_key=self.api_key)'),
        ('a.py', 'password = request.form["password"]'), ('a.py', 'token: str = os.environ["API_TOKEN"]'),
        ('a.py', 'TOKEN_FILE = "/run/secrets/mc_token"'), ('a.py', 'KEY = os.getenv("API_KEY", "")'),
        ('a.py', 'READ_TOKEN_VAR = "MINIMOI_MC_READ_TOKEN"'), ('a.py', 'token_uri = "https://oauth2.example.com/token"'),
        ('a.py', 'TOKEN_REFUSED = "GitHub refused the read token. Tell the owner; "'),
        ('a.py', 'if token: headers["Authorization"] = "Bearer " + token'),
        ('a.py', "headers = {'Authorization': f'Bearer {token}'}"), ('a.py', 'secret = secrets.token_hex(32)'),
        ('a.js', "if (typeof token !== 'string') return;"), ('a.mjs', 'const token = process.env.API_TOKEN || "";'),
        ('a.sh', 'TOKEN="$(openssl rand -hex 32)"'), ('a.sh', 'SECRETS="$ROOT/runtime/secrets"'),
        ('a.sh', 'export API_TOKEN=${API_TOKEN:?missing}'), ('a.sh', 'docker run -e TOKEN="$TOKEN" image'),
        ('a.yml', 'env:\n  API_TOKEN: ${{ secrets.API_TOKEN }}'), ('a.yml', 'password: ${DB_PASSWORD}'),
        ('a.py', "KEY = 'your-key-here'  # api_key"), ('a.py', 'connect(password=os.environ["PW"], user=user)'),
        ('a.sh', 'PASSWORD="${PASSWORD:-}"'), ('a.sh', "python3 -c 'connect(token=True, url=url)'"), ('a.sh', 'token=$(cat "$TOKEN_FILE")'),
    ]
    VALUES = [
        ('a.py', 'password = "hunter2"'), ('a.py', "PASSWORD = 'correct horse battery staple'"),
        ('a.py', 'config = {"api_key": "q8Zr2mVn4TgK"}'), ('a.py', 'login(user, password="hunter2")'),
        ('a.py', 'token: str = "q8Zr2mVn4TgK"'), ('a.py', 'if token == "q8Zr2mVn4TgK": pass'),
        ('a.py', 'key = os.getenv("API_KEY", "q8Zr2mVn4TgK")'), ('a.py', 'token = env.token or "q8Zr2mVn4TgK"'),
        ('a.py', 'secret = (\n    "q8Zr2mVn4TgK")'), ('a.py', 'SECRET = """\nq8Zr2mVn4TgK"""'),
        ('a.py', '# the prod password: hunter2x9'), ('a.py', '    password = q8Zr2mVn4TgK'),
        ('a.py', 'headers = ["x-api-key: q8Zr2mVn4TgK"]'), ('a.py', 'headers = {"Authorization": "Bearer q8Zr2mVn4TgK"}'),
        ('a.py', 'password = "/Ab3dEfGh/Zz9"'), ('a.py', 'url_token = "https://hooks.example.com/services/T00A/B00B/XyZ9"'),
        ('a.py', 'k = "ghp_' + 'a' * 30 + '"'), ('a.js', 'const apiKey = process.env.K || "q8Zr2mVn4TgK";'),
        ('a.js', 'const token = `q8Zr2mVn4TgK`;'), ('a.sh', 'PGPASSWORD=hunter2 psql'),
        ('a.sh', 'docker run -e API_TOKEN=q8Zr2mVn4TgK image'), ('a.sh', 'tool --password=hunter2'),
        ('a.sh', 'export token=q8Zr2mVn4TgK'), ('a.sh', "curl -H 'x-api-key: q8Zr2mVn4TgK' host"),
        ('a.env.example', 'API_TOKEN=abcdefghijk'), ('a.txt', 'password: xyz'), ('a.yml', 'password: hunter2'),
        ('a.json', '{"client_secret":"syntheticvalue"}'), ('a.md', 'token = abcdefgh'),
        ('a.yml', 'password: ${DB_PASSWORD:-hunter2}'),
        # from the cross review of this rule
        ('a.sh', 'PASSWORD=${PASSWORD:-hunter2}'), ('a.sh', ': "${DB_PASSWORD:=q8Zr2mVn4TgK}"'),
        ('a.sh', 'cat <<EOF\n  POSTGRES_PASSWORD: hunter2\nEOF'), ('a.sh', 'if x; then password=q8Zr2mVn; fi'),
        ('a.sh', 'declare -x token=q8Zr2mVn'), ('a.sh', 'curl -d password=q8Zr2mVn host'),
        ('a.env', 'DB_PASSWORD=$ecretPass123'), ('a.yml', 'password: ${X} q8Zr2mVn4TgK'),
        ('a.txt', 'Authorization: Bearer ...q8Zr2mVn4TgK'), ('a.js', "const password =\n  'q8Zr2mVn4TgK';"),
        ('a.rs', 'let password: &str = "q8Zr2mVn4TgK";'), ('a.kt', 'val password: String? = "q8Zr2mVn4TgK"'),
        ('a.py', "password: SecretStr = SecretStr('q8Zr2mVn4TgK')"), ('a.py', "password = b64decode('cThacjJtVm4=')"),
        ('a.py', "password = 'exampleq8Zr2mVn4TgK'"), ('a.py', "password = 'ollama-q8Zr2mVn'"),
        ('a.js', '/* password: hunter2x9 */'), ('a.py', "DB_SECRET = 'Server=db; User Id=sa; Password=q8Zr2m; '"),
        ('a.sh', 'helm install x --set auth.password=correcthorse'), ('a.sh', '  token: hunter2 # prod'),
        ('a.py', "dsn = 'host=db password=q8Zr2mVn dbname=x'"), ('a.py', "run('PGPASSWORD=q8Zr2mVn psql')"),
    ]

    def test_ordinary_code_that_names_a_secret_is_read(self):
        for name, content in self.CODE:
            with self.subTest(file=name, content=content):
                self.assertFalse(H.holds_secret(content, '/r/' + name), content)

    def test_a_written_in_value_still_refuses_the_whole_file(self):
        for name, content in self.VALUES:
            with self.subTest(file=name, content=content):
                self.assertTrue(H.holds_secret(content, '/r/' + name), content)

    def test_the_rule_for_code_is_the_one_the_reader_uses(self):
        (self.root / 'm.py').write_text('self._token = token\n')
        got = self.read(path=str(self.root / 'm.py'))
        self.assertEqual(got.get('status'), 'done', got)
        (self.root / 'ordinary.txt').write_text('self._token = token\n')
        self.assertEqual(self.read()['code'], 'host_secret_detected')

    def test_paths_and_special_files(self):
        p=self.root/'ordinary.txt';p.write_text('ordinary')
        (self.root/'alias').symlink_to(p)
        (self.root/'diralias').symlink_to(self.root, target_is_directory=True)
        for path in ['alias','diralias/ordinary.txt','../ordinary.txt','.env','credentials.json']:
            self.assertEqual(self.read(path)['status'],'refused',path)
        os.link(p,self.root/'hardlink');self.assertEqual(self.read()['code'],'host_file_refused')
        os.mkfifo(self.root/'pipe');self.assertEqual(self.read('pipe')['status'],'refused')

    def test_control_path_case_alias_and_enrolled_worktree(self):
        control=self.root/'OperatorControl.txt';control.write_text('must stay private')
        request={'operation':'read','arguments':{'path':str(control).lower()},'expires_at':time.time()+20,
                 'denied_paths':[str(control)],'forbidden_values':[]}
        self.assertEqual(H.run(request)['code'],'host_path_refused')
        # Inode denial remains effective even when spelling checks cannot identify an alias.
        request['arguments']['path']=str(control)
        real_safe=H.safe_path
        with patch.object(H,'safe_path',side_effect=lambda p,d=(): real_safe(p,())):
            self.assertEqual(H.run(request)['code'],'host_path_refused')
        work=self.root/'.codex/worktrees/test-repo';work.mkdir(parents=True)
        (work/'ordinary.py').write_text('print("ordinary")')
        self.assertEqual(self.read('.codex/worktrees/test-repo/ordinary.py')['status'],'done')
        (self.root/'.codex/auth.json').write_text('private')
        self.assertEqual(self.read('.codex/auth.json')['code'],'host_path_refused')

    def test_directory_paging_and_omissions(self):
        for name in ['a','b','c','.env','credentials.json','actual-executor-value']:
            (self.root/name).write_text('text')
        (self.root/'link').symlink_to(self.root/'a')
        a=self.read('',op='list',limit=2)['data']
        self.assertEqual([x['name'] for x in a['entries']],['a','b'])
        self.assertTrue(a['omitted_protected_entries'])
        b=self.read('',op='list',offset=2,sha256=a['sha256'])['data']
        self.assertEqual([x['name'] for x in b['entries']],['c'])
        self.assertIsNone(b['next_offset'])
        with patch.object(H,'MAX_ENTRIES',2):
            self.assertEqual(self.read('',op='list')['code'],'host_directory_too_large')

    def test_binary_large_limit_expiry_permissions_and_changed_during_read(self):
        p=self.root/'ordinary.txt';p.write_bytes(b'\x00binary')
        self.assertEqual(self.read()['code'],'host_binary_refused')
        p.write_bytes(b'\xff')
        self.assertEqual(self.read()['code'],'host_binary_refused')
        p.write_bytes(b'a'*(H.MAX_SOURCE+1))
        self.assertEqual(self.read()['code'],'host_file_too_large')
        self.assertEqual(self.read(limit=2001)['code'],'host_request_invalid')
        with patch.object(H.os,'open',side_effect=PermissionError):
            self.assertEqual(self.read()['code'],'host_read_unavailable')
        p.write_text('normal')
        real_read=H.os.read
        def change(fd,n):
            data=real_read(fd,n)
            if data:p.write_text('changed')
            return data
        with patch.object(H.os,'read',side_effect=change):
            self.assertEqual(self.read()['code'],'host_source_changed')
        with patch.object(H.time,'time',return_value=time.time()+100):
            request={'operation':'read','arguments':{'path':str(p)},'expires_at':0,'denied_paths':[],'forbidden_values':[]}
            self.assertEqual(H.run(request)['code'],'host_read_expired')

    def docx(self,xml,compression=zipfile.ZIP_STORED):
        with zipfile.ZipFile(self.root/'ordinary.docx','w',compression=compression) as z:
            z.writestr('word/document.xml',xml)
            z.writestr('word/_rels/document.xml.rels','external target never fetched')
        return self.read('ordinary.docx',format='docx')

    def test_a_missing_file_is_reported_missing_not_refused(self):
        # #536: production MC's delivery record did not exist, and MC could only say "refused".
        self.assertEqual(self.read('delivery/DEV.md'), {'status':'refused','code':'host_not_found','data':{}})
        self.assertEqual(self.read('absent', op='list')['code'], 'host_not_found')
        # A denied spelling is refused before any lookup, so "missing" never answers for a protected path.
        self.assertEqual(self.read('.ssh/absent')['code'], 'host_path_refused')

    def test_docx_structural_only_and_bounds(self):
        xml='<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"><w:body><w:p><w:r><w:t>Hello table</w:t></w:r></w:p><w:sectPr><w:pgSz w:w="100" w:h="80" w:orient="landscape"/></w:sectPr></w:body></w:document>'
        xml=xml.replace('<w:sectPr>', '<w:tbl><w:tblGrid>'+''.join('<w:gridCol w:w="'+str(w)+'"/>' for w in [14,28,20,20,18])+'</w:tblGrid><w:tr>'+''.join('<w:tc><w:p><w:r><w:t>Cell</w:t></w:r></w:p></w:tc>' for _ in range(5))+'</w:tr></w:tbl><w:sectPr>')
        r=self.docx(xml);self.assertEqual(r['status'],'done');self.assertIn('Hello table',r['data']['text'])
        self.assertEqual(r['data']['view'],'docx_structure_not_rendered')
        self.assertIn('landscape',r['data']['text'])
        self.assertIn('"grid_widths_twips": ["14", "28", "20", "20", "18"]',r['data']['text'])
        self.assertIn('"cell_count": 5',r['data']['text'])
        self.assertEqual(self.docx('<!DOCTYPE x>'+xml)['code'],'host_docx_refused')
        self.assertEqual(self.docx('a'*100000,zipfile.ZIP_DEFLATED)['code'],'host_docx_bounds')
        self.assertEqual(self.docx(xml.replace('Hello table','password=secretvalue'))['code'],'host_secret_detected')


if __name__=='__main__':unittest.main()
