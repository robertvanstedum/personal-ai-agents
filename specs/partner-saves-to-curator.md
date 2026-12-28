# Saving a link to Curator

The owner asks Chief of Staff or Master Craftsman to save an article, a talk or a page to Curator, in any wording. The partner files the link in Curator's Library with its title and his reason. This page says what it does, and how it is switched on, checked and switched off on a production host.

A release alone switches nothing on. Everything stays off until the layer file is on the host.

## What it does

- The link can be the one in his message, one from earlier in the chat, or one the partner has just found for him. In the last case the partner shows it to him.
- The reason is his own words, copied from the chat. If he gave none, none is kept.
- Only the link, the title and the reason are kept. The article is not read or fetched. The answer says so.
- A link that is already in the Library is not saved twice. His new reason is added to it.
- The same call in the same message is one save, also when an answer was lost.
- Only his own request in his chat with that partner counts. Meetings and private or closed chats are refused.
- At most five saves in one message, each with a receipt.
- The Library shows "Saved by Chief of Staff" or "Saved by Master Craftsman" on the entry.

Master Craftsman's tool needs one rule in his production policy: `library.link.save`, the last rule in `mc-policy.prod.json`, revision `mc-prod-20261228-curator`. It allows him only this, only during the owner's own turn, at most five times in one turn, and sends nothing outside MiniMoi. All other rules are those of revision `mc-prod-20261227-tutors-actions`, unchanged. The owner can also still type `save this to library: <link>` to him.

## Taking back a save

Curator's page **Partner saves** (`/app/curator/partner-saves`, linked from each such entry) lists what the partners saved. Only the owner sees it. He takes back one save at a time. The link leaves the Library if that save put it there and nothing else was added to it. Otherwise only that save and its reason go. This cannot be reversed.

## Switching on

The owner's yes comes first. Each step waits for the one before it.

1. The release with this page is live for `curator`, `portal`, `cos-scheduler` and `cos-agent-a`, and Master Craftsman's own agent is released from the same commit.

   This release brings his new policy file. Until its exact digest is approved on the host, all his tools are refused. So approve it in the same step, the way `partners-on-production.md` shows, and only on the owner's word for this one rule.
2. Copy `curator_preferences.json` from Curator's data folder to a dated folder outside the data folder.
3. If `/opt/minimoi/curator-library-intake.env` does not exist, make it. It holds one key, derived from the portal's own secret. The command never prints it, and never overwrites a file that is there. Quotes around the secret in `.env` do not matter: the command takes them off, as Compose does for the portal.

   ```bash
   docker run --rm --network none --env-file /opt/minimoi/.env -v /opt/minimoi:/out <the running portal image> python scripts/operations/curator_library_key.py /out/curator-library-intake.env
   ```

4. Set `MINIMOI_CURATOR_INTAKE_ENV_FILE=curator-library-intake.env` in `/opt/minimoi/.env`.
5. Put `docker-compose.partner-curator.yml` beside the other layers in `/opt/minimoi/`.
6. Run the scoped release at the running version for `curator`, `portal`, `cos-scheduler` and `cos-agent-a`.
7. Set `MC_PARTNER_CURATOR=1` for Master Craftsman's project and recreate his agent.
8. Look at the logs. A service that refuses its settings says "stays off" in one line and keeps running. Chief of Staff's agent says "saving to Curator is on".

On staging, also set `MINIMOI_PARTNER_CURATOR_ENV=dev`. Staging has its own policy file for Master Craftsman, which needs the same rule. There a test chat may save. On production a test chat may not, because the Library is the owner's own.

## Checking

Open Curator's Partner saves page as the owner: it opens and is empty. The first real save on production is the owner's own.

After the server restarts, Curator's first write takes over its Library file again by itself and records the move in `.curator-preferences-restarts.json` beside it. When Curator cannot use the file, the Partner saves page says so, and Curator's log names the reason.

## Switching off

Take the layer file away and recreate the same four services. Set `MC_PARTNER_CURATOR=0` and recreate Master Craftsman's agent. His rule may stay: it does nothing without the tool. What was saved stays in the Library.

Code: `core/partner_library_save.py` (shared), `domains/cos/curator_save.py`, `minimoi_portal/guild_ui/mc_curator.py`, `domains/curator/partner_saves.py`, `core/library_intake_transport.py`. Tests: `tests/test_partner_curator_save.py`, `tests/test_partner_curator_mc.py`.
