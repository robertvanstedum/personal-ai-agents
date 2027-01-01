```
Initiative:   None assigned; repository issue 958
Serves:       issue 958, as the owner decided on 31 December 2026: Chief of Staff can read all of his business mailbox and acts in it on his request
Purpose:      Chief of Staff answers "what came in that needs me?" from the mailbox itself, without him forwarding anything
Departs:      None known
Supersedes:   None
Status:       draft; reading is built, not yet run with the real mailbox; acting is not built   Author: Claude Code   Date: 31 December 2026
```

# Chief of Staff reads the owner's business mailbox

## What it does

Her tool `cos_business_mail` has three operations: `list` (a folder, newest first), `search`, and `read` (one mail, or a file with it, in parts). Each answer says when the mailbox was read. `domains/cos/business_mail.py` is the tool, `domains/cos/zoho_mail.py` the client for Zoho's Mail API.

## The protections

| Protection | Attack test | Known gap |
|---|---|---|
| Reading only. The client has no call that changes anything, and the permission he gives at Zoho covers reading alone | `test_nothing_in_the_mailbox_can_be_changed` | Zoho does not say whether reading a mail marks it as read. To be tried with the real mailbox |
| Only his own chat with her. Not a meeting, another agent, a relayed turn or an automatic check | `test_only_his_own_chat_with_her` | What she writes in a chat is recorded and searchable as any chat is, also by Master Craftsman |
| The key is a file in `cos-scheduler` alone. Her own runtime, which can run commands, does not have it | The key is mounted there only; checked at each deployment | None known |
| Only the named mailbox. A key for another one is refused | `test_a_token_that_ended_is_renewed_once_and_another_mailbox_is_refused` | None known |
| Mail is data. Each answer says so, and every line of a mail carries a mark | `test_a_sender_cannot_write_a_line_that_looks_like_the_platforms` | A model can still be talked into something. A stranger can write to this mailbox, and in the same turn she can open web pages. No hard stop prevents a trick mail from having her open an address with words from another mail in it |
| A failure is never "no mail" | `test_a_failure_is_never_no_mail_and_shows_no_secret` | None known |
| The log holds no sender, subject or search word | `test_the_log_names_no_mail` | None known |

A turn that is stopped while Zoho answers gets none of the mail.

## Settings

| Setting | Where | Meaning |
|---|---|---|
| `COS_BUSINESS_MAILBOX` | `cos-scheduler` | the address; empty means off |
| `COS_BUSINESS_MAIL_KEY_FILE` | `cos-scheduler` | path of the key file |
| `COS_BUSINESS_MAIL` | `cos-agent-a` | `1` offers her the tool. Set by the layer `docker-compose.partner-business-mail.yml`, so staging's agent keeps production's own settings |

The owner makes the key with `scripts/connect_business_mail.sh`, which refuses a code that allows more than reading. He takes it back in his Zoho account at any time.

## Not built

- Production: the deploy scripts do not know the layer yet.
- Filing, moving and archiving on his request; writing a reply that goes after his yes. Each needs its own permission from him and its own part of this spec.
- Pictures, and files that have no text.
