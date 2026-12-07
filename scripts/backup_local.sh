#!/bin/bash
# Tier 1 backup: daily local rsync of persistent data paths to a dated
# backup directory on the EC2 host, with 14-day retention.
# Runs daily at 2am UTC via cron (see setup_backup_cron.sh).
# Tier 2 (S3) and Tier 3 (Dropbox) both sync FROM this script's output —
# until this exists, they silently skip the file sync (Postgres dump and
# agent_logs only). See docs/specs/defect_container_persistence_2026-07-14.md.
#
# This file is the installed EC2 copy (sha256 fa6ae387..., 15 Jul) plus the
# #305 additions. Every host path in scripts/operations/curator_state.map,
# and every data/ bind source in docker-compose.prod.yml, must be listed
# below; tests/test_backup_coverage.py checks both.
#
# Retention: the 14-day prune removes only this host's dated copies. Each one
# reaches S3 at 03:00 the same day, and S3 is the kept history (see
# backup_s3.sh). Curator preservation snapshots live outside the dated
# folders, so the prune never touches them, and nothing prunes them.

set -euo pipefail

DATE=$(date +%Y-%m-%d)
DATA_DIR="/opt/minimoi/data"
AUTH_DIR="/opt/minimoi/auth"
BACKUP_ROOT="/opt/minimoi/backups"
LOCAL_BACKUP="${BACKUP_ROOT}/${DATE}"
LOG_FILE="/opt/minimoi/logs/backup_local.log"
TELEGRAM_CHAT_ID="8379221702"
RETENTION_DAYS=14

mkdir -p /opt/minimoi/logs "$LOCAL_BACKUP"

log() { echo "[$(date '+%Y-%m-%d %H:%M:%S')] $*" | tee -a "$LOG_FILE"; }

notify_failure() {
    local token param
    # The one ops bot (WS3 C0.5) once its token is stored; until then the current bot.
    for param in /minimoi/production/ops_telegram_bot_token /minimoi/production/telegram_bot_token; do
        token=$(aws ssm get-parameter \
            --name "$param" \
            --with-decryption \
            --query Parameter.Value \
            --output text \
            --region us-east-1 2>/dev/null || true)
        [ -n "$token" ] && break
    done
    if [ -n "$token" ]; then
        curl -sf "https://api.telegram.org/bot${token}/sendMessage" \
            -d chat_id="${TELEGRAM_CHAT_ID}" \
            -d text="❌ Local (Tier 1) backup FAILED — $(date '+%Y-%m-%d %H:%M UTC'). Check /opt/minimoi/logs/backup_local.log on EC2." \
            > /dev/null || true
    fi
}

trap 'notify_failure' ERR

log "=== Local backup starting: ${DATE} ==="

rsync_path() {
    local src="$1"
    local dest_name="$2"
    if [ -e "$src" ]; then
        log "Backing up ${src} -> ${LOCAL_BACKUP}/${dest_name}"
        rsync -a "$src" "${LOCAL_BACKUP}/${dest_name}"
    else
        log "WARNING: ${src} not found — skipping"
    fi
}

rsync_path "${DATA_DIR}/curator_archive/"        "curator_archive/"
rsync_path "${DATA_DIR}/curator_history.json"    "curator_history.json"
rsync_path "${DATA_DIR}/curator_costs.json"      "curator_costs.json"
rsync_path "${DATA_DIR}/curator/"                "curator/"
rsync_path "${DATA_DIR}/interests/"              "interests/"
rsync_path "${DATA_DIR}/research-intelligence/"  "research-intelligence/"
# Formerly container-only Curator state, host-mounted since #305
rsync_path "${DATA_DIR}/annotations/"            "annotations/"
rsync_path "${DATA_DIR}/research-library/"       "research-library/"
rsync_path "${DATA_DIR}/research-config/"        "research-config/"
rsync_path "${DATA_DIR}/curator-config/"         "curator-config/"
# Full article files that curator_history.json points to (#305, #309)
rsync_path "${DATA_DIR}/curator_cache/"          "curator_cache/"
# Guild and CoS state, gateway receipts and research dives (follow-up to #305)
rsync_path "${DATA_DIR}/guild/"                  "guild/"
rsync_path "${DATA_DIR}/model_gateway_receipts.jsonl" "model_gateway_receipts.jsonl"
rsync_path "${DATA_DIR}/research_dives/"         "research_dives/"
rsync_path "${DATA_DIR}/german/"                 "german/"
rsync_path "${DATA_DIR}/portuguese/"             "portuguese/"
# Master Craftsman's lesson store (portal-owned; docs/runbooks/mc_container_prod.md).
rsync_path "${DATA_DIR}/mc-lessons/"             "mc-lessons/"
rsync_path "${AUTH_DIR}/"                        "auth/"
# CoS platform notes and explicit reminders: outside data/ so cos-agent-a (which
# mounts data/ read-write) cannot edit them, so they are named here explicitly.
rsync_path "/opt/minimoi/cos_memory.md"         "cos_memory.md"
rsync_path "/opt/minimoi/cos_reminders/"        "cos_reminders/"
# Chief of Staff's voice records (Spec 165 §6.5; domains/cos/voice_store.py), beside cos_memory.md for the same
# reason: cos-agent-a mounts data/ read-write and must not reach them.
rsync_path "/opt/minimoi/cos_voice/"            "cos_voice/"
# Her items saved for the owner's approval (#770), beside cos_voice for the same reason.
rsync_path "/opt/minimoi/cos_pending_actions/"  "cos_pending_actions/"
# CoS 1.2 (spec v0.3 section 4.21): the CoS store and the canonical conversation history, both written only by
# cos-scheduler outside data/. The history's torn last line is quarantined on start. The store is copied under its
# writer's own lock, so the copy's journal never runs ahead of its records; a backup must still happen, so a lock not
# had in 5 minutes is logged and the store copied anyway (its writer resolves the journal on start). The store's
# derived/ is rebuilt after a restore, but is small enough to copy too.
COS_STORE_LOCK="/opt/minimoi/cos/store/journal/.lock"
if [ -e "$COS_STORE_LOCK" ] && command -v flock >/dev/null 2>&1 && exec 9<"$COS_STORE_LOCK"; then
    flock -w 300 9 || log "WARNING: CoS store lock not had in 300s; copying the store without it"
    rsync_path "/opt/minimoi/cos/store/"        "cos-store/"
    flock -u 9 || true
    exec 9<&-
else
    rsync_path "/opt/minimoi/cos/store/"        "cos-store/"
fi
rsync_path "/opt/minimoi/cos/conversations/"    "cos-conversations/"
# #508: owner uploads, the files CoS wrote, and the 1.2 state (per-call usage records, partnership state).
rsync_path "/opt/minimoi/cos/inbox/"            "cos-inbox/"
rsync_path "/opt/minimoi/cos/outbox/"           "cos-outbox/"
rsync_path "/opt/minimoi/state/1-2/"            "state-1-2/"

# #508: the chat agent's own Docker volumes (its session database and its runtime credentials), copied consistently
# (SQLite online backup; tmp/ skipped) by the helper the deploy installs beside this script.
SEAL="/opt/minimoi/scripts/backup_seal.py"
log "Capturing the cos-agent-a volumes"
python3 -I -B "$SEAL" capture-volumes --dest "$LOCAL_BACKUP" --volume cos-agent-a-state --volume cos-agent-a-auth | tee -a "$LOG_FILE"

# #508, spec 1.2 D13: personal and secret stores leave this host only as ciphertext. Each becomes <item>.tar.gz.age,
# encrypted with the pinned age to the public keys in /opt/minimoi/backup.recipients (the Vault backup key, whose
# identity is in Parameter Store), and its plaintext is removed from the dated folder before S3 (03:00) and Dropbox
# (Sundays) copy it. On any failure the helper moves the plaintext out of the dated folder and exits 3 (ERR alert).
log "Sealing personal stores"
python3 -I -B "$SEAL" seal --dir "$LOCAL_BACKUP" --recipients /opt/minimoi/backup.recipients \
    --item auth --item cos_memory.md --item cos_reminders --item cos_voice --item cos_pending_actions --item cos-store --item cos-conversations \
    --item cos-inbox --item cos-outbox --item vol-cos-agent-a-state --item vol-cos-agent-a-auth | tee -a "$LOG_FILE"

# Records and Master Craftsman, daily. Until now they were only in the manual minimoi_1_2_backup.sh, so a loss between
# two manual runs could not be recovered. Captured and sealed in a folder OUTSIDE the dated one, so a failure here can
# never leave their plaintext where S3 (03:00) would copy it: only ciphertext is moved in. Copies are taken live (SQLite
# online backup), so nothing is stopped. MC's repository copy (mc/repo) is a clone and its apprenticeship folder is
# mounted read-only; both are left out. An item this host has not got is named as absent. An item over the cap fails
# the backup (ERR alert) before any of it is copied, so 14 kept copies cannot fill the disk unnoticed.
CAPTURE="${BACKUP_ROOT}/.capture-${DATE}"
ITEM_MAX_MB="${BACKUP_ITEM_MAX_MB:-2048}"
find "$BACKUP_ROOT" -maxdepth 1 -type d -name '.capture-*' -exec rm -rf {} +
install -d -m 0700 "$CAPTURE"
log "Capturing Records and Master Craftsman"
python3 -I -B "$SEAL" capture-volumes --dest "$CAPTURE" --optional --max-mb "$ITEM_MAX_MB" \
    --volume minimoi-mc-state --volume minimoi-mc-auth --volume minimoi-mc-claude-home \
    --volume minimoi-mc-relay-state | tee -a "$LOG_FILE"
python3 -I -B "$SEAL" capture-paths --dest "$CAPTURE" --max-mb "$ITEM_MAX_MB" \
    --path records-production=/opt/minimoi/state/records-production \
    --path mc-work=/opt/minimoi/mc/work --path mc-inbox=/opt/minimoi/mc/inbox \
    --path mc-workshops=/opt/minimoi/mc/workshops --path mc-artifacts=/opt/minimoi/mc/artifacts \
    --path mc-portal=/opt/minimoi/mc/portal --path mc.env=/opt/minimoi/mc/mc.env | tee -a "$LOG_FILE"
log "Sealing Records and Master Craftsman"
python3 -I -B "$SEAL" seal --dir "$CAPTURE" --recipients /opt/minimoi/backup.recipients \
    --item vol-minimoi-mc-state --item vol-minimoi-mc-auth --item vol-minimoi-mc-claude-home \
    --item vol-minimoi-mc-relay-state --item records-production --item mc-work --item mc-inbox --item mc-workshops \
    --item mc-artifacts --item mc-portal --item mc.env | tee -a "$LOG_FILE"
find "$CAPTURE" -maxdepth 1 -type f -name '*.tar.gz.age' -exec mv {} "$LOCAL_BACKUP"/ \;
rm -rf "$CAPTURE"

log "=== Local backup complete: ${LOCAL_BACKUP} ==="

# 14-day retention — remove dated backup dirs older than RETENTION_DAYS
log "Pruning backups older than ${RETENTION_DAYS} days..."
find "$BACKUP_ROOT" -maxdepth 1 -type d -name '20*-*-*' -mtime "+${RETENTION_DAYS}" -print -exec rm -rf {} \; | tee -a "$LOG_FILE"

log "=== Retention prune complete ==="
