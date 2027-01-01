"""Manual, keyless, offline Grok Build collector and format-only parser.

This package writes MiniMoi-owned export files. It does not ingest the shelf,
call a cloud API, or touch the consumer Grok Chat importer.
"""
from core.grok_build_capture.codes import SCHEMA_MISMATCH, SCHEMA_VERSION
from core.grok_build_capture.mapping import map_record_to_turns
from core.grok_build_capture.parser import ParseError, parse_record
from core.grok_build_capture.collector import collect, dry_run_listing, suppress

__all__ = [
    "SCHEMA_VERSION",
    "SCHEMA_MISMATCH",
    "ParseError",
    "parse_record",
    "map_record_to_turns",
    "collect",
    "dry_run_listing",
    "suppress",
]
