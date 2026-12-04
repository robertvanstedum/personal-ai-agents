"""Local launch only when explicitly enabled. Production: WSGI factory below."""
import os
from .startup import build


def application():
    return build(os.environ)


if __name__=='__main__':
    # Fixed internal listener; publish only on an approved private network.
    application().run(host='0.0.0.0',port=8787,debug=False,use_reloader=False)
