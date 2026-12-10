"""Bounded, one-shot local Engine transport; no retry, shell or pull.

The only deletion is of publisher check containers, by their minimoi-check-
name (executor containers can never be deleted through this module).

Only trusted operator code may call this module. A timeout after a write means
delivery is UNKNOWN: the daemon may still apply it. The operator must reconcile
the original identity, never retry create/start. This is not containment proof.
"""
from dataclasses import dataclass
import http.client
import io
import json
import math
import os
import re
import socket
import stat
import struct
import time


class EngineUnavailable(RuntimeError):
    """Intentionally carries no daemon response, command, credential or body."""


@dataclass(frozen=True)
class Reply:
    status: int
    body: bytes


class _Reader(io.RawIOBase):
    def __init__(self, sock, deadline, wire_limit):
        self.sock, self.deadline, self.remaining = sock, deadline, wire_limit

    def readable(self):
        return True

    def readinto(self, buffer):
        remaining_time = self.deadline - time.monotonic()
        if remaining_time <= 0 or self.remaining <= 0:
            raise EngineUnavailable('engine_response_bound')
        self.sock.settimeout(remaining_time)
        data = self.sock.recv(min(len(buffer), self.remaining))
        self.remaining -= len(data)
        buffer[:len(data)] = data
        return len(data)


class _ResponseSocket:
    def __init__(self, sock, deadline, wire_limit):
        self.sock, self.deadline, self.wire_limit = sock, deadline, wire_limit

    def makefile(self, mode):
        return io.BufferedReader(_Reader(self.sock, self.deadline, self.wire_limit))


def _exchange(sock, request, *, deadline, maximum):
    """Caller owns socket; one absolute deadline covers send, headers and body."""
    response = None
    try:
        remaining = deadline-time.monotonic()
        if remaining <= 0:
            raise EngineUnavailable('engine_deadline')
        sock.settimeout(remaining)
        sock.sendall(request)
        # Bound encoded wire overhead as well as decoded output. Many tiny
        # chunks/oversized headers fail unavailable rather than consume forever.
        response = http.client.HTTPResponse(_ResponseSocket(sock, deadline, maximum+65536))
        response.begin()
        if response.status < 200 or response.status > 599:
            raise EngineUnavailable('engine_response_protocol')
        if response.getheader('Content-Encoding') not in (None, 'identity'):
            raise EngineUnavailable('engine_response_encoding')
        lengths = response.headers.get_all('Content-Length', [])
        transfers = response.headers.get_all('Transfer-Encoding', [])
        if len(lengths)>1 or len(transfers)>1 or (lengths and transfers):
            raise EngineUnavailable('engine_response_framing')
        if transfers and transfers != ['chunked']:
            raise EngineUnavailable('engine_response_framing')
        if lengths and (not re.fullmatch(r'[0-9]+', lengths[0]) or int(lengths[0])>maximum):
            raise EngineUnavailable('engine_response_bound')
        if response.status not in (204,304) and not lengths and not transfers:
            raise EngineUnavailable('engine_response_framing')
        body = response.read(maximum+1)
        if len(body)>maximum or time.monotonic()>=deadline:
            raise EngineUnavailable('engine_response_bound')
        # read(amt) permits premature EOF for content-length responses.
        if lengths and response.status not in (204,304) and len(body)!=int(lengths[0]):
            raise EngineUnavailable('engine_response_incomplete')
        return Reply(response.status,body)
    except (OSError, ValueError, http.client.HTTPException) as exc:
        raise EngineUnavailable('engine_exchange_unknown') from None
    finally:
        if response is not None:
            response.close()


_ID = r'[0-9a-f]{64}'
_NAME = (r'(?:minimoi-exec-[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}-(?:cli|tools)'
         r'|minimoi-check-[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12})')
_ENDPOINTS = {
    'GET': re.compile(rf'(?:/containers/(?:{_ID}|{_NAME})/json|/images/sha256:{_ID}/json|/networks/{_ID}|/containers/{_ID}/logs\?stdout=1&stderr=1&timestamps=0&follow=0)'),
    'POST': re.compile(rf'(?:/containers/create\?name={_NAME}|/containers/{_ID}/(?:start|kill\?signal=SIGKILL))'),
    # Publisher check containers only, by their own name (never an executor container).
    'DELETE': re.compile(r'/containers/minimoi-check-[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}\?force=1&v=1'),
}


class DockerAPI:
    """Linux root-daemon Unix socket only; API version supplied by qualification.

    No DOCKER_HOST/environment discovery, TCP, version negotiation or redirects.
    Runtime must separately verify daemon/profile/image/cgroup qualification.
    """
    def __init__(self, socket_path, *, version):
        if not isinstance(socket_path,str) or not os.path.isabs(socket_path) or '\x00' in socket_path:
            raise ValueError('absolute_engine_socket_required')
        if not isinstance(version,str) or not re.fullmatch(r'1\.[0-9]{2}',version):
            raise ValueError('qualified_engine_version_required')
        self.socket_path, self.version = socket_path,version

    def request(self, method, path, *, body=None, timeout=0.5, maximum=4194304):
        pattern=_ENDPOINTS.get(method)
        if pattern is None or not isinstance(path,str) or not pattern.fullmatch(path):
            raise ValueError('engine_endpoint_refused')
        if type(timeout) not in (int,float) or not math.isfinite(timeout) or not 0<timeout<=2:
            raise ValueError('engine_deadline_refused')
        if type(maximum) is not int or not 0<=maximum<=4194304:
            raise ValueError('engine_response_limit_refused')
        if body is not None and not (method=='POST' and path.startswith('/containers/create?')):
            raise ValueError('engine_body_refused')
        payload=b'' if body is None else json.dumps(body,allow_nan=False,separators=(',',':')).encode()
        if len(payload)>262144:
            raise ValueError('engine_request_limit_refused')
        request=(f'{method} /v{self.version}{path} HTTP/1.1\r\nHost: localhost\r\nConnection: close\r\nContent-Type: application/json\r\nContent-Length: {len(payload)}\r\n\r\n').encode('ascii')+payload
        deadline=time.monotonic()+timeout
        try:
            entry=os.lstat(self.socket_path)
            if not stat.S_ISSOCK(entry.st_mode) or entry.st_uid!=0 or entry.st_mode & stat.S_IWOTH:
                raise EngineUnavailable('engine_socket_refused')
            if not hasattr(socket,'SO_PEERCRED'):
                raise EngineUnavailable('linux_peer_credentials_required')
            with socket.socket(socket.AF_UNIX,socket.SOCK_STREAM) as sock:
                sock.settimeout(max(0.000001,deadline-time.monotonic()))
                sock.connect(self.socket_path)
                _,uid,_=struct.unpack('3i',sock.getsockopt(socket.SOL_SOCKET,socket.SO_PEERCRED,struct.calcsize('3i')))
                if uid!=0:
                    raise EngineUnavailable('engine_peer_refused')
                return _exchange(sock,request,deadline=deadline,maximum=maximum)
        except OSError:
            raise EngineUnavailable('engine_delivery_unknown') from None
