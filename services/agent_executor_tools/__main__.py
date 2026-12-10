"""Operator entrypoint. stdout contains only newline-delimited MCP messages."""
import argparse
import os
import select
import sys
import time

from .files import Checkout,Refused
from .protocol import Session,parse,encode,error

MAX_FRAME=16384
MAX_RESPONSE=65536


def serve(checkout,input_fd=0,output_fd=1):
    session=Session(checkout);buffer=bytearray();frames=0
    # Nonblocking transport prevents a peer withholding newline or consuming no
    # output from pinning the service indefinitely. EOF ends this session only.
    os.set_blocking(input_fd,False);os.set_blocking(output_fd,False)
    # Between two calls a model may think for minutes: only a started frame has 5 s. The operator ends the job at its
    # cap, 30 minutes at most; this is the backstop behind it.
    end=lifetime=time.monotonic()+2100
    while frames<512:
        if b'\n' not in buffer:
            remaining=end-time.monotonic()
            if remaining<=0 or not select.select([input_fd],[],[],remaining)[0]:return
            chunk=os.read(input_fd,4096)
            if not chunk:return
            buffer.extend(chunk)
            newline=buffer.find(b'\n')
            if (newline<0 and len(buffer)>MAX_FRAME) or newline>MAX_FRAME:return
            if len(buffer)==len(chunk):end=min(lifetime,time.monotonic()+5)
            continue
        raw,_,rest=buffer.partition(b'\n');buffer=bytearray(rest);frames+=1
        if len(raw)>MAX_FRAME:return
        try:message=parse(raw)
        except (ValueError,UnicodeError,RecursionError):response=error(None,-32700,'Parse error')
        else:
            try:response=session.handle(message)
            except Refused:return
        if response is not None:
            data=encode(response)+b'\n'
            if len(data)>MAX_RESPONSE:return
            end_write=min(lifetime,time.monotonic()+5)
            while data:
                remaining=end_write-time.monotonic()
                if remaining<=0 or not select.select([],[output_fd],[],remaining)[1]:return
                try:written=os.write(output_fd,data)
                except BlockingIOError:continue
                data=data[written:]
        end=min(lifetime,time.monotonic()+5) if buffer else lifetime


def main(argv=None):
    parser=argparse.ArgumentParser(description='Isolated research-only MCP stdio server')
    parser.add_argument('--checkout',required=True,help='Operator-fixed read-only retained mount; never model input')
    args=parser.parse_args(argv)
    checkout=None
    try:
        checkout=Checkout(args.checkout);serve(checkout);return 0
    except (Refused,OSError,ValueError):
        print('research tool server unavailable',file=sys.stderr);return 1
    finally:
        if checkout is not None:checkout.close()


if __name__=='__main__':raise SystemExit(main())
