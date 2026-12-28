# Saving a link to Curator

The owner asks Chief of Staff to save an article, a talk or a page to Curator, in any wording. She files the link in Curator's Library with its title and his reason. This page says what it does, and how it is switched on, checked and switched off on a production host.

A release alone switches nothing on. Everything stays off until the layer file is on the host.

## What it does

- The link can be the one in his message, one from earlier in the chat, or one she has just found for him. In the last case she shows it to him.
- The reason is his own words, copied from the chat. If he gave none, none is kept.
- Only the link, the title and the reason are kept. The article is not read or fetched. The answer says so.
- A link that is already in the Library is not saved twice. His new reason is added to it.
- The same call in the same message is one save, also when an answer was lost.
- Only his own request in his chat with her counts. Meetings, private chats and messages relayed by Master Craftsman are refused.
- The Library shows "Saved by Chief of Staff" on the entry.

Master Craftsman has no tool for this. With the switch on, the owner can type `save this to library: <link>` to him, with the reason on the next line. A tool that works from any wording needs a new rule in his policy, which the owner approves.

## Taking back a save

Curator's page **Partner saves** (`/app/curator/partner-saves`, linked from each such entry) lists what the partners saved. Only the owner sees it. He takes back one save at a time. The link leaves the Library if that save put it there and nothing else was added to it. Otherwise only that save and its reason go. This cannot be reversed.

## Switching on

The owner's yes comes first. Each step waits for the one before it.

1. The release with this page is live for `curator`, `portal`, `cos-scheduler` and `cos-agent-a`.
2. Copy `curator_preferences.json` from Curator's data folder to a dated folder outside the data folder.
3. If `/opt/minimoi/curator-library-intake.env` does not exist, make it. It holds one key, derived from the portal's own secret. The command never prints it, and never overwrites a file that is there.

   ```bash
   docker run --rm --network none --env-file /opt/minimoi/.env -v /opt/minimoi:/out <the running portal image> python scripts/operations/curator_library_key.py /out/curator-library-intake.env
   ```

4. Set `MINIMOI_CURATOR_INTAKE_ENV_FILE=curator-library-intake.env` in `/opt/minimoi/.env`.
5. Put `docker-compose.partner-curator.yml` beside the other layers in `/opt/minimoi/`.
6. Run the scoped release at the running version for `curator`, `portal`, `cos-scheduler` and `cos-agent-a`.
7. Look at the logs. A service that refuses its settings says "stays off" in one line and keeps running. Chief of Staff's agent says "saving to Curator is on".

On staging, also set `MINIMOI_PARTNER_CURATOR_ENV=dev`. There a test chat may save. On production a test chat may not, because the Library is the owner's own.

## Checking

Open Curator's Partner saves page as the owner: it opens and is empty. The first real save on production is the owner's own.

## Switching off

Take the layer file away and recreate the same four services. What was saved stays in the Library.

Code: `domains/cos/curator_save.py`, `domains/curator/partner_saves.py`, `core/library_intake_transport.py`. Tests: `tests/test_partner_curator_save.py`.
