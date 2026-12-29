"""Non-safe teacher requests that state their intended class (DOM-IDEN-006 §X.A).

Signing in does not state a class: a test names the class each request is meant for, as the
rendered page would::

    class_request(client, classroom.class_id).post("/admin/...", data={...})
"""

from functools import partialmethod

from werkzeug.datastructures import Headers

from app.auth import INTENDED_CLASS_HEADER


class class_request:
    def __init__(self, client, class_id):
        self.client = client
        self.class_id = class_id

    def open(self, *args, **kwargs):
        headers = Headers(kwargs.pop("headers", None))
        headers.set(INTENDED_CLASS_HEADER, self.class_id)
        return self.client.open(*args, headers=headers, **kwargs)

    post = partialmethod(open, method="POST")
    put = partialmethod(open, method="PUT")
    patch = partialmethod(open, method="PATCH")
    delete = partialmethod(open, method="DELETE")

    def __getattr__(self, name):
        # Everything else (``get``, ``session_transaction``) is the client's own, so a test
        # helper can be handed this object where it takes a client.
        return getattr(self.client, name)
