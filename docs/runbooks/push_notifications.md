# Runbook: phone notifications (web push) for Master Craftsman and Chief of Staff

Issue #787. Design: `_working/787-design-2026-12-04.md`. Every new message from Master Craftsman or Chief of Staff
notifies the phone (mini-moi installed on the iPhone Home Screen). The lock screen shows the partner's name and
"New message", never the text; a tap opens that conversation. Telegram is unchanged.

## What runs where

| Piece | Where |
|---|---|
| Subscriptions, caps, the payload, the VAPID key loader | `core/push/` (in the portal) |
| `/sw.js`, `/manifest.webmanifest`, `/push/v1/*`, `/internal/push/v1/raise`, the push thread | `minimoi_portal/push/` |
| Master Craftsman's new messages: read from `guild.floor_messages` (read only) | `minimoi_portal/push/watcher.py` |
| Chief of Staff's saved replies: one call to the portal's door | `domains/cos/push_raise.py` (cos-scheduler) |
| Switch, key projection, raise token | `scripts/operations/deploy_mc_container_ec2.sh push on|off|status` |

Files on the production host:

| Path | What | Mode |
|---|---|---|
| `/opt/minimoi/push/vapid-private.pem` | the VAPID private key, projected from Parameter Store; mounted read-only at `/run/secrets/push` | root 0600 |
| `/opt/minimoi/push-raise/token` | Chief of Staff's raise token; mounted read-only into cos-scheduler only | root 0600 |
| `/opt/minimoi/data/guild/push/` | `push_subscriptions.json`, `push_state.json`, `push_mc_cursor.json` (inside the guild mount and its backup) | 0700 folder, 0600 files |

`.env` keys: `MINIMOI_PUSH` (`on` or `off`), `MINIMOI_PUSH_VAPID_PUBLIC`, `MINIMOI_PUSH_RAISE_TOKENS`
(`chief-of-staff:<sha256>`, a hash only), `MINIMOI_PUSH_RAISE_URL` (`http://portal:5001`, read by cos-scheduler).
The VAPID contact is `mailto:no-reply@minimoi.ai` (the default; only a no-reply address is accepted).

## Make the key pair (the owner runs these; never paste the private key anywhere else)

One P-256 pair per environment. A subscription is bound to the public key it was made with: a new key means every
device subscribes again, so treat the key as long-lived.

### Dev (dev.minimoi.ai: the EC2 staging host)

Dev is the AWS staging host, reached only through `~/minimoi-runtime/operators/dev-to-aws-staging-20261030/ssm_run.sh`.
The host's role cannot read Parameter Store, and none is added for this. The Dev key pair and Chief of Staff's raise
token are made **on the host** by one script, so the private key never travels and is never printed:

```bash
~/minimoi-runtime/operators/dev-to-aws-staging-20261030/ssm_run.sh <checkout>/scripts/staging/push_dev_keys.sh 120
```

It writes `/opt/minimoi-staging/push/vapid-private.pem` and `/opt/minimoi-staging/push-raise/token` (root 0600, in
root 0700 folders). It prints only the public key (87 characters, not secret) and the token's hash, and keeps both in
`/opt/minimoi-staging/push/public.env`. It refuses to run a second time, so an existing key is never replaced.

Dev's compose files come from a pinned release folder, so push is switched on as a Dev slice, as every Dev change is.
The slice adds the pinned push packages in their own build step (the file overlay builds with `--network none`). It
mounts the two folders read-only, sets `MINIMOI_PUSH=on`, `MINIMOI_PUSH_DIR`, `MINIMOI_PUSH_VAPID_KEY_FILE`,
`MINIMOI_PUSH_VAPID_PUBLIC`, `MINIMOI_PUSH_RAISE_TOKENS` on the portal and `MINIMOI_PUSH_RAISE_URL`,
`MINIMOI_PUSH_RAISE_TOKEN_FILE` on cos-scheduler from `public.env`, and recreates only those two.

### Production (Parameter Store SecureString)

On a machine with the production AWS profile, from a private temp folder:

```bash
umask 077
d=$(mktemp -d)
openssl ecparam -name prime256v1 -genkey -noout -out "$d/vapid.pem"
aws ssm put-parameter --region us-east-1 --name /minimoi/production/push_vapid_private_key \
  --type SecureString --value "file://$d/vapid.pem"
rm -P "$d/vapid.pem"; rmdir "$d"
```

Then, on the EC2 host:

```bash
sudo /opt/minimoi/scripts/deploy_mc_container_ec2.sh push on
```

It projects the key (root 0600, never printed), prints the public key, makes Chief of Staff's raise token once (never
printed; only its hash goes into `.env`), sets the four `.env` keys and redeploys the portal and cos-scheduler, each at
the tag it already runs.

## Check (without reading the key)

```bash
sudo /opt/minimoi/scripts/deploy_mc_container_ec2.sh push status      # production
stat -c '%a %U' /opt/minimoi-staging/push/vapid-private.pem             # dev, through ssm_run.sh: must say 600 root
```

Signed in as the owner, `GET /push/v1/status` answers `"key": "ok"`, the number of devices, the last send and the last
error code. It never shows an endpoint. Other key states are fixed codes: `key_file_missing`, `key_file_permissions`
(group or others can read it: refused), `key_not_p256`, `public_key_unset`, `public_key_mismatch`.

## On the phone (once)

1. In Safari, open mini-moi, Share, Add to Home Screen.
2. Open mini-moi from the Home Screen icon and sign in there (the installed app has its own sign-in).
3. Tap "Turn on notifications" and allow. Then send a test (`POST /push/v1/test`).

## Caps

Each message is pushed once. Each partner gets at most one push per 20 s; anything sooner joins the next push. At most
200 a day. No push for a conversation the owner's page reported visible within the last 45 s. A device is forgotten on
404 or 410 from the push service, or after 5 refusals in a row (a 4xx other than 429). A busy or failing
push service (429, 5xx), the portal's own network or a missing library never forgets a device; it shows as
`last_error` in status.

## Roll back

```bash
sudo /opt/minimoi/scripts/deploy_mc_container_ec2.sh push off           # production
```

Dev: restore the two images the push slice's `applied.json` names (an overlay `up` of the portal and cos-scheduler). Off, the
portal registers no push route and starts no push thread, and Chief of Staff sends nothing. The devices are kept, so
turning it on again with the same key needs no new subscription.
