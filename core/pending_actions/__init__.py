"""One pending-action list per conversation, for Master Craftsman and for Chief of Staff.

The voice model has no action tools. The only function that may start work which changes
something is ``flow.approve`` on this store, and only for an id and the exact text that
was saved. A draft may propose. It may not execute.
"""
