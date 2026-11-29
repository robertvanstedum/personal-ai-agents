# Runbook: the platform monitor (WS3 Wave 2 baseline)

Every baseline alert links here. Format from spec 161 / o1: what it means, read-only checks, safe fixes, who decides.
**No step here changes production without Robert's word; the release lead makes production changes.**

## How the pieces fit

```
jobs ─status files─► watchdog (hourly) ─► health-<host>.json ─► trap exporter (every minute, ec2)
                                                              └► /var/lib/minimoi-metrics/minimoi.prom
host metrics + minimoi.prom ─► Grafana Alloy (ec2, allow-listed) ─► Grafana Cloud ─► Grafana-managed rules ─► policies
   route=page    ─► ops Telegram bot (red now; a yellow that lasted a day, held 22:00–07:00 Chicago)
   route=board   ─► Grafana only, always muted (job lights stay with the #707 watchdog until the cutover below)
   Watchdog      ─► healthchecks.io (pages when Grafana alerting itself stops)
watchdog and daily-sender runs ─► healthchecks.io pings (Wave 0b; pages when a sender stops)
```

## Alerts

| Alert | Means | Read-only checks (release lead) | Safe fix |
|---|---|---|---|
| HostSilent | Grafana has had no metrics from production for 10 min | `docker ps --filter name=minimoi-alloy`; `docker logs --tail 50 minimoi-alloy`; is the host up (EC2 console status)? | restart Alloy: `docker restart minimoi-alloy` |
| HostScrapeFailing | Alloy runs but cannot read host metrics, or a scrape went over the sample limit | `docker logs minimoi-alloy` for `sample_limit`; `wc -l /var/lib/minimoi-metrics/minimoi.prom` | if over the limit: find the new series (alias table change?) before raising the limit |
| ExporterStale | the exporter's snapshot is over 10 min old | `tail /opt/minimoi/logs/jobs-exporter.log`; `ls -l /var/lib/minimoi-metrics/`; cron line present in `/etc/cron.d/minimoi-jobs-health` | re-run the installer (`install_host_watchdog.sh ec2`), which rewrites the cron file |
| ExporterAbsent | metrics arrive but there is no snapshot at all | as ExporterStale; is `scripts/jobs/exporter.py` shipped to `/opt/minimoi/jobs-tools`? | as ExporterStale |
| WatchdogReportStale | the production watchdog report is over 3 h old | `tail /opt/minimoi/logs/jobs-watchdog.log`; healthchecks.io `jobs-watchdog-ec2` | as ExporterStale (same cron file) |
| OtherHostReportStale | Dev's (3 h) or the Mac's (30 h) report is late | Dev: `systemctl status minimoi-jobs-watchdog.timer`; Mac: `launchctl list | grep jobs`, S3 `health/<host>/` | per host |
| ExporterDroppedLabels | a label value is not in `config/metrics_public_aliases.json` (usually a newly registered job) | the exporter keeps the rest; Grafana shows the count | add the id to the alias table **after reviewing that it is safe to show a third party**; a PR |
| ExporterInvalidEntries | a watchdog report has malformed or duplicate entries | `python3 -m json.tool` on the report | fix the writer; a PR |
| DiskCritical / DiskHigh / DiskHighForADay | root disk ≥ 90 % / ≥ 80 % / ≥ 80 % for 24 h | `df -h /`; `docker system df`; `du -xh /opt/minimoi/logs \| sort -h \| tail` | log rotation, `docker image prune` (Robert approves anything that deletes data) |
| MemoryCritical / MemoryLow / MemoryLowForADay | available memory < 8 % / < 15 % / < 15 % for 24 h | `free -m`; `docker stats --no-stream` | Robert decides restarts or resizing |
| JobRed / JobYellowForADay / JobUnknown | board only: the judge's light for a job | MC's health board; the job's own runbook in `config/scheduled_jobs.json` | as the job's runbook says |
| Watchdog | always firing, by design | healthchecks.io `grafana-watchdog` (mini-moi project) shows pings every 5 min | if healthchecks pages: Grafana Cloud alerting is down or the routing was changed; `grafana_apply.sh check` |

## The cutover (later, one sender only)

Today the #707 watchdog (hourly) and daily sender page job lights directly, so the job rules are `route=board`.
When Robert chooses, one PR flips JobRed and JobYellowForADay to `route=page`, and the release lead sets
`MINIMOI_JOBS_ALERT_EC2=off` in the same deploy. Never both at once, never neither.

## Rollback

- Stop sending metrics: `scripts/observability/install_alloy.sh ec2 remove`.
- Stop the exporter: remove its line by re-running the installer from the previous commit.
- Rules and routing: load the previous commit's files with `scripts/observability/grafana_apply.sh rules|routing`
  (`plan` first). Everything lives in folder `minimoi-baseline` and the provisioned contact points, mute timings and
  policy tree; the policy PUT replaces the stack's whole tree.
- Dead-man pings: delete the SSM parameter; ops bot: delete its parameter and the old bot sends again.
