# Private Guild files

This repository is public. These files are never committed. Each is read from
production state or from an untracked file in a local checkout.

| File | Production host | Local checkout (untracked) | Without it |
|---|---|---|---|
| CoS context | `/opt/minimoi/data/guild/cos_context.json` | `data/guild/private/cos_context.json` | The neutral template `domains/guild/config/cos_context.json` is used: career pages show no goal, deadline or targeting |
| Contact companies | not placed (the loop that reads it is switched off) | `data/guild/private/network_companies.json` | No warm-lead flags |
| Opportunities fallback | not placed (the database is the store) | `data/guild/private/career_opportunities.json` | The loop writes a new one |

- The portal reads the CoS context from its mounted Guild folder; the CoS
  containers mount the same host file over the template. The career focus
  editor saves to that file.
- `GUILD_COS_CONTEXT_PATH` overrides the location.
- Turning the career loop back on in a container needs a read-only mount of a
  folder holding `network_companies.json` at `/app/data/guild/private`.
- German practice sessions, transcripts and writing entries live in the German
  data folder (production: `/opt/minimoi/data/german`). They are state, not
  source.

## A local checkout

Copy these files aside before pulling a change that untracks them, then place
them at the paths above.
