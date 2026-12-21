"""MiniMoi private server: one door through which an agent asks how work is done here.

Implements INIT-2026-0034, spec v0.1, build step 1 (section 3.3, processes served as skills) and the parts of
section 5 that apply to a read-only server. It serves the process library and nothing else: no files, no shell,
no records, no actions. The model, actions and work threads (steps 2 to 6) are not built.
"""
