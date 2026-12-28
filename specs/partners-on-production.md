# The partners and the tutors on production

Chief of Staff and Master Craftsman can save, find and open practice exchanges with the German and Portuguese tutors, look up words, and add a word to a tutor's list when the owner asks. This page says how that is switched on, checked, renewed and switched off on a production host. What the tools do is in [partner-tutor-settings.md](partner-tutor-settings.md).

A release alone switches nothing on. Everything stays off until the layer file is on the host, the key folders exist, and each agent has its flag.

## What has to be there

| Part | Where | Off when |
| --- | --- | --- |
| The layer `docker-compose.partner-tutors.yml` | `/opt/minimoi/`, beside the other layers | the file is not there |
| Key folders `german`, `portuguese`, `cos`, `mc`, `cos-state`, `mc-state` | the folder `MINIMOI_PARTNER_TUTOR_ROOT` names in `/opt/minimoi/.env` | a folder is missing: the release stops before it changes anything, or the service does not start |
| Chief of Staff's tool | `COS_PARTNER_TUTOR`, set by the layer | the layer is not there |
| Master Craftsman's tool | `MC_PARTNER_TUTOR=1` for his own project | not set, or 0 |

Master Craftsman's rules must also allow the two tools. They are in `mc-policy.prod.json`, revision `mc-prod-20261227-tutors-actions` (later revisions keep them), and count only once the owner has approved that exact file on the host. The same file adds the Action Log's two rules, so the owner is asked once. He is told that saving at a tutor and saving an action then need no question each time. The Action Log stays off until its own steps are done ([action-log.md](action-log.md)).

Master Craftsman's flag needs an image of his that has this version of `docker/mc-agent-container/start.sh`.

## Switching on

Each step waits for the one before it. The owner's yes comes first.

1. The release with this page is live. Then Master Craftsman's image is released from the same code or later, which puts the new rules on the host. **From then until they are approved, all his tools are refused**, because the earlier approval is for the earlier file. So have the owner's words ready and run this at once, as root:

   ```bash
   /opt/minimoi/scripts/deploy_mc_container_ec2.sh approve-policy "<the owner's words>"
   docker exec minimoi-portal python3 -m minimoi_portal.guild_ui.mc_tools_wiring activate-policy
   ```

   His database changes up to `025` must be applied before this.
2. Copy both tutors' history folders, the German `config` folder with the phrasebook, and an export of the table `portuguese.vocabulary` to a dated folder outside the data folder. Compare the file count, the checksums and the number of rows. The owner can take back one save himself (see below). This copy is the way back for anything else.
3. Make the key folders with the portal's own image. The target must be new or empty, and the services run as root, so the folders are root's.

   ```bash
   docker run --rm --network none -v /opt/minimoi/partner-tutors:/keys <the running portal image> python scripts/domain_api/set_up_partner_tutors.py --root /keys --environment prod --owner-id <the owner's portal number> --days 90
   ```

   It prints the folder names and the day the rights end. It never prints a key. Write the end date in the operations calendar.
4. Set `MINIMOI_PARTNER_TUTOR_ROOT=/opt/minimoi/partner-tutors` in `/opt/minimoi/.env`, and put the layer file beside the other layers.
5. Run the scoped release at the running version for `german`, `portuguese`, `portal`, `cos-scheduler` and `cos-agent-a`.
6. Set `MC_PARTNER_TUTOR=1` for Master Craftsman's project and recreate his agent.
7. Check the logs. Each service that refuses its settings says so in one line and keeps running without the tutors. Chief of Staff's scheduler and agent also say when they are on. The portal and the two tutors say nothing then.

The tutors and the Action Log share the setting `MINIMOI_INSTALLATION`. It must be the name the tutor keys were made for, which is `production` unless step 3 was given another. With any other name both partners and both tutors stay off.

## Checking

Look first: ask each partner to find something that is not there. The answer is that nothing was found, not that the tool is unavailable. The first real save is the owner's own.

## Adding a word

The owner asks a partner to keep a word: "store Praxis as a vocabulary word". The partner saves the message that asks, quotes the word from the chat, and gives a short meaning and, if useful, an example. The word goes into the list the tutor's own page shows: the phrasebook for German, the vocabulary table for Portuguese. There is no second list.

- The word must stand in the owner's message or in a turn that is saved with it. The meaning and the example are the partner's own wording, so the entry names the partner as its source.
- A word that is already in the list stays as it was, whatever its case, and the partner says so.
- It runs under the right to save, `tutor.save`, and needs the right to look words up. There is no new rule for Master Craftsman.
- If the list cannot be changed, nothing is saved.

Code: `core/domain_operations/tutor_words.py`, `add_partner_word` in `domains/german/german_domain.py`. Tests: `tests/test_partner_added_word.py` and `tests/test_partner_tutor_end_to_end.py`.

## Taking back one save

Each tutor has a page, **Partner saves**, that only the owner sees. It lists what both partners saved there and takes back one save at a time. A word that the save added leaves the list with it. Nobody can reverse that. The original chat stays as it was. How it works is in [partner-returns-15.md](partner-returns-15.md).

## Renewing

The rights end after at most 90 days. The partners are then refused, and nothing else changes. Renew each tutor's folder, with the same `docker run` as in step 3 and this command. No restart is needed:

   ```bash
   python scripts/domain_api/tutor_rights.py renew --root /keys/german --tutor german --environment prod --days 90
   ```

## Switching off

At once, without a restart: withdraw the rights with `tutor_rights.py withdraw --root /keys/german --tutor german --environment prod`, and the same for `portuguese`. A running tutor refuses from its next check. `renew` brings the rights back.

Fully: take the layer file away, set `MC_PARTNER_TUTOR=0`, and recreate the same services. Saves already made stay in the tutors' history.

## What a search does with many matches

A tutor asks the partners' hosts whether each match may be shown, and they have two seconds. So it asks about at most 100. If more fit, the partner is told to ask for a narrower search.
