# Observability component versions (WS3 Wave 2 baseline)

Chosen 28 Nov 2026. Re-check at install; record each image digest then with
`docker buildx imagetools inspect <image> --format '{{json .Manifest.Digest}}'` and pin it in the compose file.

| Component | Version | Where | Digest |
|---|---|---|---|
| Grafana Alloy | v1.22.0 (13 Nov 2026) | `grafana/alloy:v1.22.0`, ec2 | _record at install_ |
| Prometheus (promtool, CI only) | v3.13.5 (LTS line, 21 Oct 2026) | `prom/prometheus:v3.13.5` | _CI_ |
| Alertmanager (amtool, CI only) | v0.34.1 (from spec 161 / o1) | `prom/alertmanager:v0.34.1` | _CI_ |
| mimirtool (loads rules and routing into Grafana Cloud) | latest stable at install | `grafana/mimirtool` | _record at install_ |

Grafana Cloud itself is a hosted service (free tier: 10k series, 14 days, rules and Alertmanager included).
