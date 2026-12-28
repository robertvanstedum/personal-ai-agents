```
Initiative:   INIT-2026-0036 MiniMoi 1.5 and INIT-2026-0037 MiniMoi 1.4
Serves:       DESIGN_CLAUDE_CHAT_PARTNER_PERMISSION_v0.2_2026-12-27.md v0.2 and its word lookup addendum
Purpose:      Check a word in either owner vocabulary without asking a partner for a tutor ID.
Departs:      Nothing
Supersedes:   None
Status:       draft for isolated testing · Codex · 27 December 2026
```

# Look up the owner's word

When the owner asks about an entry, the partner host must copy a span of the asking turn. Translation requests alone do not ask about the list. The tutor trusts only a signed question with current word permission, a valid turn and the correct owner. The text travels in the body. The existing GET by local ID remains unchanged.

The trial client and receiver implement section 6 of CONTRACT_1_4_1_5_STOP_NOTE_AND_SOURCE_QUESTION_v0.1_2026-12-27.md. The 1.4 route table controls activation. Until connected, the partner must refuse the operation locally.

German reads visible phrasebook entries for the numeric owner. Portuguese reads the same owner's visible vocabulary without a page limit. The comparison uses Unicode case folding on the complete string. It ignores outer spaces and preserves accents, punctuation and internal spacing. A match returns only spelling, English and status. Identical public entries collapse. Ambiguous results give at most five distinct entries, omit common fields and flag further choices. Absence and withdrawn word permission give the same empty list. The host supplies the sentence. An unreadable store returns a signed error.

The read checks permission before opening the store and again at disclosure. The rights lock is free during the read. A question never inserts an entry. Test with synthetic stores, the disposable PostgreSQL fixture and the signed test receiver in tests/test_word_text.py.

## Trial integration · Codex · 27 December 2026

Both partner plugins accept word_quote with the language and word operation. The host
checks the quote against the owner's request. The four-process trial uses the real MC
catalogue. MC allows 30 seconds for a tutor save so that the signed client's 25-second
limit can return its own result. Other calls retain their previous deadlines.
