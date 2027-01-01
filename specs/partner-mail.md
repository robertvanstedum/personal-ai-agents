```
Initiative:   None assigned; repository issue 958
Serves:       issue 958, as the owner decided on 31 December 2026: he forwards mail himself, to either partner, from several mailboxes
Purpose:      a forwarded email is dealt with by the partner he chose, with no copying or pasting
Departs:      None known
Supersedes:   None
Status:       draft, built, not yet run with a real mailbox   Author: Claude Code   Date: 31 December 2026
```

# Email the owner forwards to a partner

The owner forwards an email to Chief of Staff or Master Craftsman; it becomes his message in a new chat, with the mail and its files attached, and the partner answers there. Off by default.

## The parts

| Part | Does |
|---|---|
| `core/partner_mail/message.py` | one message: who really sent it, which lines are the owner's, the text and files |
| `core/partner_mail/mailbox.py` | one mailbox: what is new, each message once, how the last look went |
| `domains/cos/mail_in.py` | puts it in Chief of Staff's chat, in her process |
| `minimoi_portal/guild_ui/mc_mail_in.py` | puts it in Master Craftsman's chat, in the portal |
| `minimoi_portal/mail_watch.py` | tells the owner when a mailbox is not read, or a mail was given up |

From the held line on, nothing is new: the senders of `in-flight-notes.md`, sections 17 and 18, send it with the partner's usual context, tools and record.

## Whose mail

Taken only when both hold; anything else stays in the mailbox and is counted, and the partner never hears of it.

1. There is one sender, and the address is in `MINIMOI_OWNER_MAIL_FROM`.
2. The topmost `Authentication-Results` is Google's, and it says `dkim=pass` for exactly the domain of that address. A verdict lower down may be written by the sender. SPF alone is not enough, because it vouches for the envelope and not for the visible sender.

## Whose words

The lines above a known forwarding mark are the owner's note. It is quoted inside a fixed sentence, so it is never read as a platform command. Everything below the mark, the subject and the files are an attached document, which is data. With no known mark, all of it counts as forwarded.

## Once

- The first look starts behind what is already there. If the mailbox is renumbered, it does so again.
- Each message has a key made from the mailbox and its number there. The chat, the note, the documents and the place in line are found again by that key, so a stop at any point repeats nothing.
- A partner whose line is full gets it later, and that counts as no try. After five failed tries a message is left and counted.

## When a mailbox is not read

After 30 minutes without a successful look the owner gets one "waiting for you" notice: no password saved, sign-in refused, or no answer, and what to do. It is settled by itself when the mailbox is read again. A notice he dismissed does not come back for the same trouble. A mail given up after five tries is told too. The notices carry no address and no word of any mail. They need the action-waiting service; while that is off, only the log says it.

## Access

- An app password in a file that only that partner's process mounts. Both agents run elsewhere and have neither the file nor a tool for it.
- The owner saves it himself with `scripts/set_partner_mail_password.sh cos` or `mc`; on staging `scripts/staging/partner_mail_keys.sh` copies it from the store to that file.
- An app password opens the whole account, sending included. The limit is in the code: the mailbox is opened read-only, nothing is marked as read, and there is no code that sends, moves or deletes.
- Logs and the state file hold counts, times and the kind of error; no address, subject or text.

## Settings

| Chief of Staff | Master Craftsman | Meaning |
|---|---|---|
| `COS_MAILBOX` | `MINIMOI_MC_MAILBOX` | the account; empty means off: no thread, nothing read |
| `COS_MAIL_PASSWORD_FILE` | `MINIMOI_MC_MAIL_PASSWORD_FILE` | path of the password file |
| `COS_MAIL_DIR` | `MINIMOI_MC_MAIL_DIR` | a folder that survives a restart |
| `MINIMOI_OWNER_MAIL_FROM` | same | the owner's own addresses, comma between them |

Each also needs its sender of waiting messages switched on.

## Known limits

1. A mailbox that stops answering shows in the state file and the log, not yet to the owner.
2. A mail he writes to the partner himself, with nothing forwarded, is answered as if it were forwarded text: it has no mark.
3. A domain that does not sign its mail cannot be used to forward from.
4. Only the inbox is read. A forward that Google puts in spam is missed.
5. The mail, with other people's details, is kept in the chat like any document he attaches.

Tests, with made-up mail only: `tests/partner_mail`, `tests/cos/test_mail_in.py`, `tests/guild/shop_floor/test_mc_mail_in.py`, and the repeat on a real database in `test_mc_queue_send_postgres.py`. Not yet proven: a real mail from each of his mailboxes.
