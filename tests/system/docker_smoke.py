"""Exercise first install, interactive admin enrollment and a local TLS mail relay.
Usage: python tests/system/docker_smoke.py IMAGE EXPECTED_VERSION
No real photo library, account, or email provider is used.
"""
import http.cookiejar
import json
import os
from pathlib import Path
import pty
import secrets
import select
import subprocess
import sys
import tempfile
import time
import urllib.request


def cli(*args):
    return subprocess.check_output(args,text=True).strip()


def enroll(compose, password):
    master,slave=pty.openpty()
    proc=subprocess.Popen([*compose,'exec','photojetty','python','-m','app.admin'],stdin=slave,stdout=slave,stderr=slave,start_new_session=True)
    os.close(slave)
    try:
        for prompt in ('新管理密码','再次输入'):
            pending=b''
            while prompt.encode() not in pending:
                if not select.select([master],[],[],20)[0]:
                    raise RuntimeError('admin initialization prompt missing')
                pending+=os.read(master,2048)
            os.write(master,password.encode()+b'\n')
        if proc.wait(timeout=20):
            raise RuntimeError('admin initialization failed')
    finally:
        os.close(master)
        if proc.poll() is None:
            proc.terminate()
            proc.wait()


def run(image, version):
    root=Path(__file__).resolve().parents[2]
    with tempfile.TemporaryDirectory() as work:
        tmp=Path(work)
        cert=tmp/'cert'
        key=tmp/'key'
        cli('openssl','req','-new','-newkey','rsa:2048','-nodes','-x509','-days','1',
            '-subj','/CN=relay','-addext','subjectAltName=DNS:relay','-out',str(cert),'-keyout',str(key))
        compose=['docker','compose','-p','pjqa'+secrets.token_hex(4),'-f',str(tmp/'compose.json')]
        config={'services':{
            'relay':{'image':image,'user':'0:0','command':['python','/test.py'],'volumes':[
                str(Path(__file__).with_name('smtp_sink.py').resolve())+':/test.py:ro',str(tmp)+':/tls:ro']},
            'bootstrap':{'image':image,'user':'0:0','working_dir':'/keys',
                         'volumes':['keys:/keys',str(root/'deploy/docker/create-smtp-key.sh')+':/make:ro'],
                         'command':['sh','-ec','sh /make && ! sh /make && mv smtp.key photojetty-smtp']},
            'photojetty':{'image':image,'networks':['default','ui'],'ports':['127.0.0.1::8080'],
                         'depends_on':{'bootstrap':{'condition':'service_completed_successfully'},'relay':{'condition':'service_started'}},
                         'environment':{'PHOTOJETTY_ALLOW_HTTP':'1','SSL_CERT_FILE':'/test-ca.pem'},
                         'volumes':['state:/state','archive:/archive','keys:/run/secrets:ro',str(cert)+':/test-ca.pem:ro']}},
            'volumes':{k:{} for k in ('state','archive','keys')},'networks':{'default':{'internal':True},'ui':{}}}
        (tmp/'compose.json').write_text(json.dumps(config))
        try:
            cli(*compose,'up','-d')
            port=cli(*compose,'port','photojetty','8080')
            base='http://'+port
            opener=urllib.request.build_opener(urllib.request.ProxyHandler({}),urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()))
            def api(op, payload=None):
                req=urllib.request.Request(base+'/api/'+op,data=json.dumps(payload).encode() if payload is not None else None,
                    headers={'Origin':base,'Content-Type':'application/json','X-PhotoJetty':'1'})
                return json.load(opener.open(req,timeout=15))
            for _ in range(40):
                try:
                    initial=api('state')
                    break
                except OSError: time.sleep(.4)
            else: raise RuntimeError('service not ready')
            assert initial=={'login':False,'initialized':False}, initial
            password=secrets.token_urlsafe(20)
            enroll(compose,password)
            api('login',{'password':password})
            assert api('state')['appVersion']==version
            old=api('smtp-read',{})
            assert old['status']=='empty' and not old['simulator'], old['status']
            cfg=dict(old['settings'],host='relay',port=465,username='local',sender='test@example.invalid',
                     recipient='test@example.invalid',enabled=True,storage=True)
            saved=api('smtp-save',dict(settings=cfg,version=old['version'],revision=old['revision'],password=secrets.token_urlsafe(16)))
            assert saved['active'] and saved['status']=='ready'
            result=api('smtp-test',dict(version=saved['version'],revision=saved['revision'],request_id=secrets.token_hex(16)))
            assert result['delivery']=='sent',result
            assert 'Accepted one test message' in cli(*compose,'logs','relay')
            cli(*compose,'restart','photojetty')
            base='http://'+cli(*compose,'port','photojetty','8080')
            for _ in range(40):
                try:
                    if api('state').get('initialized'): break
                except OSError: pass
                time.sleep(.4)
            api('login',{'password':password})
            assert api('smtp-read',{})['status']=='ready'
            print('PASS: clean container, admin CLI, effective version, 0400 key, TLS relay delivery, restart persistence')
        finally:
            subprocess.run([*compose,'down','-v'],check=True)


if __name__=='__main__':
    run(*sys.argv[1:])
