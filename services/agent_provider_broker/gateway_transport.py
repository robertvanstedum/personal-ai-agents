"""One bounded HTTP request to an operator-pinned private LiteLLM endpoint.

No DNS, redirects, proxy environment, pooling, SDK retries or fallback. This
proves only this transport's behavior, not the gateway's upstream behavior.
Production requires separate observed qualification of the exact gateway image,
effective config and pre-call identity guard. No listener/activation is supplied.
"""
from dataclasses import dataclass
import hashlib
import ipaddress
import json
import os
from pathlib import Path
import re
import socket
import ssl
import stat
import threading
import time

from core.canonical_json import canonical_bytes, digest
from .profile import Profile, GatewayBinding
from .response import MAX_RESPONSE_BYTES

HEADER_MAX = 16384
TOTAL_SECONDS = 25


class TransportRefused(ValueError):
    pass


class TransportUnknown(TransportRefused):
    """After dispatch this must retain exposure; never resend."""


def require(ok):
    if not ok:
        raise TransportRefused('paid_gateway_transport_refused')


def read_gateway_key(path):
    """Read only the explicitly selected private regular file; never env fallback."""
    fd = None
    try:
        path = Path(path)
        require(path.is_absolute() and path.parent.resolve(strict=True) == path.parent)
        fd = os.open(path,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK)
        before = os.fstat(fd)
        require(stat.S_ISREG(before.st_mode) and before.st_uid == os.geteuid()
                and before.st_nlink == 1 and before.st_mode & 0o077 == 0 and 16 <= before.st_size <= 4096)
        raw = os.read(fd,4097)
        after = os.fstat(fd)
        require((before.st_size,before.st_mtime_ns,before.st_ino) ==
                (after.st_size,after.st_mtime_ns,after.st_ino) and len(raw) == before.st_size)
        key = raw.decode('ascii').strip()
        require(re.fullmatch(r'[A-Za-z0-9_-]{16,4096}',key))
        return key
    except (OSError,ValueError,UnicodeError):
        raise TransportRefused('paid_gateway_credential_unavailable') from None
    finally:
        if fd is not None:os.close(fd)


@dataclass(frozen=True,repr=False)
class GatewayResponse:
    operation_id: str
    profile_digest: str
    request_digest: str
    wire_digest: str
    provider_request_id: str
    config_digest: str
    image_digest: str
    body: bytes

    def evidence(self):
        return {k:getattr(self,k) for k in ('operation_id','profile_digest','request_digest','wire_digest',
                'provider_request_id','config_digest','image_digest')}


class PreparedConnection:
    """Broker-local, single-use connection; no reusable sending work item."""
    def __init__(self,profile,key):
        require(type(profile) is Profile and type(profile.gateway) is GatewayBinding)
        require(type(key) is str and re.fullmatch(r'[A-Za-z0-9_-]{16,4096}',key))
        self.profile,self._key=profile,key
        self._socket=None
        self._used=False
        self._lock=threading.Lock()
        self.started=time.monotonic()

    def connect(self):
        require(self._socket is None and not self._used)
        g=self.profile.gateway
        sock=socket.socket(socket.AF_INET6 if ipaddress.ip_address(g.address).version==6 else socket.AF_INET,
                           socket.SOCK_STREAM)
        try:
            sock.settimeout(5)
            sock.connect((g.address,g.port))
            if g.tls_server_name:
                context=ssl.create_default_context()
                sock=context.wrap_socket(sock,server_hostname=g.tls_server_name)
            self._socket=sock
            return self
        except (OSError,ValueError):
            sock.close()
            self._used=True
            self._key=None
            raise TransportRefused('paid_gateway_connection_unavailable') from None

    def close(self):
        if self._socket is not None:
            self._socket.close()
            self._socket=None
        self._key=None
        self._used=True

    def exchange(self,permit):
        """Exactly one request attempt. Consumes the connection even on failure.

        Broker calls only with dispatch_once's newly committed permit. Callers
        cannot retry this connection or use it with another permit afterwards.
        """
        from core.mc_delegation_dispatcher.paid_invocation import DispatchPermit
        with self._lock:
            require(not self._used and self._socket is not None)
            self._used=True
        try:
            require(type(permit) is DispatchPermit and permit.profile_digest==self.profile.fingerprint
                    and type(permit.valid_for_ms) is int and 0<permit.valid_for_ms<=30000)
            g=self.profile.gateway
            body=json.loads(permit.request_bytes)
            require(type(body) is dict and body.get('model')==self.profile.model
                    and digest(body)==permit.request_digest)
            body={**body,'model':g.route,**g.wire_options}
            wire=canonical_bytes(body)
            require(len(wire)<=self.profile.maximum_request_bytes+1024)
            # Started BEFORE dispatch/connection waits; never use host wall clock
            # to extend the DB-issued remaining duration.
            deadline=self.started+min(TOTAL_SECONDS,permit.valid_for_ms/1000)
            def timeout():
                remaining=deadline-time.monotonic()
                if remaining<=0:raise TransportUnknown('paid_gateway_response_unknown')
                self._socket.settimeout(remaining)
            headers={'Host':g.tls_server_name or g.address,'Content-Type':'application/json',
                'Accept':'application/json','Accept-Encoding':'identity','Connection':'close',
                'Content-Length':str(len(wire)),'x-api-key':self._key,'anthropic-version':g.api_version,
                'x-minimoi-paid-operation':permit.operation_id,'x-minimoi-paid-profile':permit.profile_digest,
                'x-minimoi-paid-request':permit.request_digest,'x-minimoi-paid-config':g.config_digest}
            require(all(re.fullmatch(r'[\x21-\x7e]+',v) for v in headers.values()))
            request=('POST /v1/messages HTTP/1.1\r\n'+''.join(k+': '+v+'\r\n' for k,v in headers.items())+'\r\n').encode('ascii')+wire
            timeout()
            self._socket.sendall(request)  # One application request; never reconnect/retry.
            data=bytearray()
            while b'\r\n\r\n' not in data:
                timeout();chunk=self._socket.recv(min(4096,HEADER_MAX+1-len(data)))
                if not chunk:raise TransportUnknown('paid_gateway_response_unknown')
                data.extend(chunk)
                require(len(data)<=HEADER_MAX)
            head,initial=bytes(data).split(b'\r\n\r\n',1)
            lines=head.decode('ascii').split('\r\n')
            require(re.fullmatch(r'HTTP/1\.[01] 200(?: [\x20-\x7e]*)?',lines[0]) and len(lines)<=65)
            fields={}
            for line in lines[1:]:
                require(':' in line and not line.startswith((' ','\t')))
                name,value=line.split(':',1);name=name.lower();value=value.strip(' \t')
                require(re.fullmatch('[a-z0-9-]+',name) and name not in fields
                        and re.fullmatch(r'[\x20-\x7e]*',value))
                fields[name]=value
            require('transfer-encoding' not in fields and fields.get('content-encoding','identity')=='identity'
                    and fields.get('content-type','').split(';')[0].strip()=='application/json')
            size=fields.get('content-length','')
            require(re.fullmatch('[0-9]{1,8}',size))
            size=int(size);require(0<size<=MAX_RESPONSE_BYTES and len(initial)<=size)
            expected={'x-minimoi-paid-operation':permit.operation_id,
                      'x-minimoi-paid-profile':permit.profile_digest,'x-minimoi-paid-request':permit.request_digest,
                      'x-minimoi-paid-config':g.config_digest,'x-minimoi-paid-image':g.image_digest}
            require(all(fields.get(k)==v for k,v in expected.items()))
            provider_id=fields.get('request-id','')
            require(re.fullmatch(r'[A-Za-z0-9_.:-]{1,200}',provider_id))
            result=bytearray(initial)
            while len(result)<size:
                timeout();chunk=self._socket.recv(min(65536,size-len(result)))
                if not chunk:raise TransportUnknown('paid_gateway_response_unknown')
                result.extend(chunk)
            timeout()
            return GatewayResponse(permit.operation_id,permit.profile_digest,permit.request_digest,
                hashlib.sha256(wire).hexdigest(),provider_id,g.config_digest,g.image_digest,bytes(result))
        except (OSError,ValueError,UnicodeError,RecursionError,TypeError):
            raise TransportUnknown('paid_gateway_response_unknown') from None
        finally:
            self.close()
