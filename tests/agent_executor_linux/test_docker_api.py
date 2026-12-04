import socket
import threading
import time

import pytest

from services.agent_executor_linux.docker_api import DockerAPI, EngineUnavailable, _exchange


def exchange(response, *, maximum=1024, delay=0):
    client,server=socket.socketpair()
    observed=[]
    def serve():
        with server:
            observed.append(server.recv(4096))
            if delay:
                time.sleep(delay)
            try:
                server.sendall(response)
            except BrokenPipeError:
                pass
    worker=threading.Thread(target=serve)
    worker.start()
    try:
        with client:
            return _exchange(client,b'GET /fixed HTTP/1.1\r\n\r\n',deadline=time.monotonic()+0.1,maximum=maximum)
    finally:
        worker.join(timeout=1)
        assert not worker.is_alive()
        assert len(observed)==1


@pytest.mark.parametrize('wire,status,body',[
    (b'HTTP/1.1 200 OK\r\nContent-Length: 2\r\n\r\n{}',200,b'{}'),
    (b'HTTP/1.1 204 No Content\r\n\r\n',204,b''),
    (b'HTTP/1.1 404 Not Found\r\nContent-Length: 2\r\n\r\n{}',404,b'{}'),
    (b'HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked\r\n\r\n2\r\n{}\r\n0\r\n\r\n',200,b'{}'),
])
def test_framed_reply(wire,status,body):
    reply=exchange(wire)
    assert (reply.status,reply.body)==(status,body)


@pytest.mark.parametrize('wire',[
    b'HTTP/1.1 200 OK\r\nContent-Length: 5\r\n\r\n{}',
    b'HTTP/1.1 200 OK\r\nContent-Length: 9999999\r\n\r\n',
    b'HTTP/1.1 200 OK\r\nContent-Length: 2\r\nContent-Length: 2\r\n\r\n{}',
    b'HTTP/1.1 200 OK\r\nContent-Length: 2\r\nTransfer-Encoding: chunked\r\n\r\n',
    b'HTTP/1.1 200 OK\r\nContent-Encoding: gzip\r\nContent-Length: 0\r\n\r\n',
    b'HTTP/1.1 200 OK\r\n\r\nsecret response',
    b'HTTP/1.1 101 Switching Protocols\r\n\r\n',
    b'HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked\r\n\r\n2\r\n{',
])
def test_incomplete_or_ambiguous_reply_is_unknown(wire):
    with pytest.raises(EngineUnavailable) as error:
        exchange(wire)
    assert 'secret' not in str(error.value)


def test_deadline_includes_response_wait():
    started=time.monotonic()
    with pytest.raises(EngineUnavailable):
        exchange(b'HTTP/1.1 204 No Content\r\n\r\n',delay=0.2)
    assert time.monotonic()-started<1


def test_decoded_chunked_body_limit():
    with pytest.raises(EngineUnavailable):
        exchange(b'HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked\r\n\r\n3\r\nabc\r\n0\r\n\r\n',maximum=2)


@pytest.mark.parametrize('method,path',[
    ('DELETE','/containers/'+'a'*64),
    ('POST','/images/create'),
    ('POST','/containers/portal/start'),
    ('GET','http://other-host/containers/json'),
    ('GET','/containers/json'),
    ('POST','/containers/'+'a'*64+'/start\r\nInjected: yes'),
])
def test_forbidden_endpoint_never_connects(monkeypatch,method,path):
    def forbidden(*args,**kwargs):
        raise AssertionError('must not connect')
    monkeypatch.setattr(socket,'socket',forbidden)
    api=DockerAPI('/run/docker.sock',version='1.45')
    with pytest.raises(ValueError,match='endpoint_refused'):
        api.request(method,path)


def test_socket_path_not_an_ordinary_file(tmp_path):
    path=tmp_path/'not-socket';path.write_text('secret')
    api=DockerAPI(str(path),version='1.45')
    with pytest.raises(EngineUnavailable,match='socket_refused'):
        api.request('GET','/containers/'+'a'*64+'/json')
