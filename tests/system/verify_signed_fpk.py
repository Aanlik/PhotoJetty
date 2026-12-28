"""Offline check of the actual signed FPK, with the expected public certificate."""
import base64
import hashlib
import io
import json
from pathlib import Path
import re
import sys
import tarfile

from cryptography import x509
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import padding


def verify(fpk, certificate, version):
    with tarfile.open(fpk) as pkg:
        read=lambda n: pkg.extractfile(n).read()
        cert=read('META-INF/developer.crt')
        assert cert.strip()==Path(certificate).read_bytes().strip()
        public=x509.load_pem_x509_certificate(cert)
        sig=json.loads(read('META-INF/signature.json'))
        manifest=read('META-INF/checksums.json')
        assert sig['algorithm']=='RSA-SHA256'
        assert public.fingerprint(hashes.SHA256()).hex()==sig['certificate_sha256']
        signed=b'FNPACK-SIGNATURE-V1\n'+sig['certificate_sha256'].encode('ascii')+b'\n'+manifest
        public.public_key().verify(base64.b64decode(sig['signature']),signed,padding.PKCS1v15(),hashes.SHA256())
        entries=json.loads(manifest)['files']
        assert {e['path'] for e in entries}=={e.name for e in pkg if e.isfile() and not e.name.startswith('META-INF/')}
        for e in entries:
            assert hashlib.sha256(read(e['path'])).hexdigest()==e['sha256']
        assert re.search(r'^version\s*=\s*'+re.escape(version)+r'\s*$',read('manifest').decode(),re.M)
        with tarfile.open(fileobj=io.BytesIO(read('app.tgz'))) as app:
            assert ("APP_VERSION = '"+version+"'").encode() in app.extractfile('app/deployment.py').read()
            for entry in app:
                if entry.isfile():
                    assert not entry.name.endswith(('.key','.p12','.pfx'))
                    assert not re.search(b'-----BEGIN (?:[A-Z0-9]+ )*PRIVATE KEY-----',app.extractfile(entry).read())
    print('PASS: expected certificate, RSA signature, signed contents, application version, no private key in payload')

if __name__=='__main__':
    verify(*sys.argv[1:])
