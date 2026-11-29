#!/bin/sh
# Grafana Alloy on a mini-moi host (WS3 Wave 2 baseline). Run by the release lead, as root, on Robert's word.
#
#   install_alloy.sh ec2 check     which SSM parameters exist (names only; no value is read or printed)
#   install_alloy.sh ec2 install   write the three secret files from SSM, then start the pinned container
#   install_alloy.sh ec2 remove    stop the container and delete the secret files (rollback)
#
# Inputs, created by Robert (agents never create accounts or handle these values):
#   $PREFIX/metrics_url            Grafana Cloud Prometheus remote-write URL           (String)
#   $PREFIX/metrics_user           its instance id                                     (String)
#   $PREFIX/metrics_write_token    an access-policy token with metrics:write only      (SecureString)
# where PREFIX=/minimoi/production/grafana_cloud (ec2). The deploy ships config.alloy and the compose file to
# $tools/config/observability/alloy/; this script copies them to /opt/minimoi/alloy. Values go straight from the aws
# CLI into 0600 files; nothing is echoed. Test hooks: MINIMOI_ALLOY_DIR, MINIMOI_TOOLS, AWS, DOCKER.
set -eu

host="${1:-}"; mode="${2:-check}"
case "$host" in
  ec2) prefix=/minimoi/production/grafana_cloud ;;
  *) echo "usage: $0 ec2 check|install|remove" >&2; exit 2 ;;
esac
dir="${MINIMOI_ALLOY_DIR:-/opt/minimoi/alloy}"
tools="${MINIMOI_TOOLS:-/opt/minimoi/jobs-tools}"
aws_bin="${AWS:-aws}"
docker_bin="${DOCKER:-docker}"
NAMES="metrics_url metrics_user metrics_write_token"

exists() {
  [ "$("$aws_bin" ssm describe-parameters --region us-east-1 --parameter-filters "Key=Name,Values=$prefix/$1" \
        --query 'length(Parameters)' --output text 2>/dev/null || echo 0)" = 1 ]
}

case "$mode" in
  check)
    missing=0
    for n in $NAMES; do
      if exists "$n"; then echo "present $prefix/$n"; else echo "missing $prefix/$n"; missing=1; fi
    done
    exit "$missing" ;;
  install)
    for f in config.alloy docker-compose.alloy.yml; do
      [ -f "$tools/config/observability/alloy/$f" ] || { echo "missing $tools/config/observability/alloy/$f (the deploy ships it)" >&2; exit 1; }
    done
    mkdir -p "$dir/secrets"
    chmod 700 "$dir/secrets"
    cp "$tools/config/observability/alloy/config.alloy" "$tools/config/observability/alloy/docker-compose.alloy.yml" "$dir/"
    for n in $NAMES; do
      ( umask 077
        value="$("$aws_bin" ssm get-parameter --region us-east-1 --name "$prefix/$n" --with-decryption \
                   --query Parameter.Value --output text 2>/dev/null)" || { echo "cannot read $prefix/$n" >&2; exit 1; }
        [ -n "$value" ] || { echo "empty $prefix/$n" >&2; exit 1; }
        target="$n"; [ "$n" = metrics_write_token ] && target=metrics_token     # the name config.alloy reads
        printf '%s' "$value" > "$dir/secrets/$target.tmp"                       # printf is a builtin: not in argv
        mv "$dir/secrets/$target.tmp" "$dir/secrets/$target" )
    done
    mkdir -p /var/lib/minimoi-metrics
    cd "$dir"
    MINIMOI_HOST_ALIAS="$host" "$docker_bin" compose -f docker-compose.alloy.yml -p minimoi-alloy up -d
    echo "alloy started on $host (UI on loopback only; check: docker logs minimoi-alloy)" ;;
  remove)
    if [ -f "$dir/docker-compose.alloy.yml" ]; then
      (cd "$dir" && MINIMOI_HOST_ALIAS="$host" "$docker_bin" compose -f docker-compose.alloy.yml -p minimoi-alloy down) || true
    fi
    rm -rf "$dir/secrets"
    echo "alloy removed on $host (metrics stop; Grafana's HostSilent rule will fire until its rules are removed too)" ;;
  *) echo "usage: $0 ec2 check|install|remove" >&2; exit 2 ;;
esac
