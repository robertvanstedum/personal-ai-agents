#!/bin/sh
# Machine Signals on the staging host, one step at a time.
#
#   lab.sh look                 read-only: who am I, which host, what exists
#   lab.sh plan  <step>         show what a step would create (change set only, nothing is built)
#   lab.sh apply <step>         plan, then build it after a typed "yes"
#   lab.sh host-check           containers, memory and disk on the staging host
#   lab.sh tools                build the lab container on the host and start it (again after code changes)
#   lab.sh topics               create the Kafka topics
#   lab.sh shell                open a shell on the host
#   lab.sh teardown             delete the stacks and the lab container after a typed "delete"
#   lab.sh leftovers            list anything still tagged project=machine-signals
#   lab.sh stage-up             slice 1 on the staging host: Kafka, PostgreSQL and the app as three small containers
#   lab.sh stage-run <args>     run a slice 1 command there, e.g. `run all`, `repeat s2_cleared`, `latency --samples 1000`
#   lab.sh stage-down           remove the three slice 1 containers and the app image from the host
#
# Steps: cost-guard broker-access host-access msk-provisioned msk-serverless notifications monitoring
# Host: the running instance named minimoi-staging*. Set HOST_ID if more than one is running.
set -eu

: "${AWS_PROFILE:=machine-signals}"
: "${AWS_REGION:=us-east-1}"
export AWS_PROFILE AWS_REGION AWS_PAGER=""
HERE=$(cd "$(dirname "$0")/.." && pwd)

die() { echo "$*" >&2; exit 1; }

guard_identity() {
  who=$(aws sts get-caller-identity --query Arn --output text) || die "Not signed in. Run: aws login --profile $AWS_PROFILE"
  case "$who" in
    *minimoi*) die "Refusing to run as a MiniMoi identity ($who). Sign in with the lab profile." ;;
  esac
  echo "Signed in as $who in $AWS_REGION"
}

template_for() {
  case "$1" in
    cost-guard) echo 00-cost-guard ;;
    broker-access) echo 10-broker-access ;;
    host-access) echo 20-host-access ;;
    msk-provisioned) echo 30-msk-provisioned ;;
    msk-serverless) echo 31-msk-serverless ;;
    notifications) echo 40-notifications ;;
    monitoring) echo 50-monitoring ;;
    *) die "Unknown step: $1" ;;
  esac
}

stack_for() { case "$1" in msk-*) echo machine-signals-msk ;; *) echo "machine-signals-$1" ;; esac; }

# The staging host, looked up each time. Production is never a candidate.
find_host() {
  if [ -n "${HOST_ID:-}" ]; then set -- --instance-ids "$HOST_ID"; else set --; fi
  rows=$(aws ec2 describe-instances "$@" \
    --filters 'Name=tag:Name,Values=minimoi-staging*' Name=instance-state-name,Values=running \
    --query 'Reservations[].Instances[].[InstanceId,VpcId,SubnetId,SecurityGroups[0].GroupId,IamInstanceProfile.Arn,Tags[?Key==`Name`]|[0].Value]' \
    --output text)
  [ -n "$rows" ] || die "No running staging instance found. Start one first."
  [ "$(printf '%s\n' "$rows" | wc -l | tr -d ' ')" = 1 ] || die "More than one staging host is running. Set HOST_ID to one of:
$rows"
  # shellcheck disable=SC2086
  set -- $rows
  HOST=$1; VPC=$2; SUBNET=$3; HOST_SG=$4; PROFILE_NAME=${5##*/}; HOST_NAME=$6
  echo "Staging host: $HOST_NAME ($HOST)" >&2
}

# Values you type are asked for, never stored. The rest is read from the staging host.
params_for() {
  case "$1" in
    cost-guard)
      printf 'Email for budget alerts: ' >&2; read -r email
      printf 'Monthly account limit in USD: ' >&2; read -r limit
      printf 'ParameterKey=AlertEmail,ParameterValue=%s ParameterKey=MonthlyLimitUsd,ParameterValue=%s' "$email" "$limit" ;;
    notifications)
      printf 'Email to receive critical alerts: ' >&2; read -r email
      printf 'ParameterKey=AlertEmail,ParameterValue=%s' "$email" ;;
    broker-access)
      find_host
      az=$(aws ec2 describe-subnets --subnet-ids "$SUBNET" --query 'Subnets[0].AvailabilityZone' --output text)
      other=$(aws ec2 describe-subnets --filters "Name=vpc-id,Values=$VPC" \
        --query "Subnets[?AvailabilityZone!='$az'] | sort_by(@,&AvailabilityZone) | [0].SubnetId" --output text)
      printf 'ParameterKey=VpcId,ParameterValue=%s ParameterKey=SubnetA,ParameterValue=%s ParameterKey=SubnetB,ParameterValue=%s ParameterKey=ClientSecurityGroupId,ParameterValue=%s' \
        "$VPC" "$SUBNET" "$other" "$HOST_SG" ;;
    host-access)
      find_host
      role=$(aws iam get-instance-profile --instance-profile-name "$PROFILE_NAME" --query 'InstanceProfile.Roles[0].RoleName' --output text)
      echo "Permissions will be added to role: $role" >&2
      printf 'ParameterKey=HostRoleName,ParameterValue=%s' "$role" ;;
  esac
}

plan() {
  step=$1; template="$HERE/infra/cloudformation/$(template_for "$step").yaml"; stack=$(stack_for "$step")
  type=CREATE
  status=$(aws cloudformation describe-stacks --stack-name "$stack" --query 'Stacks[0].StackStatus' --output text 2>/dev/null || true)
  if [ -n "$status" ] && [ "$status" != REVIEW_IN_PROGRESS ]; then type=UPDATE; fi
  params=$(params_for "$step")
  name="plan-$(date +%Y%m%d%H%M%S)"
  echo "Working out the plan, a few seconds..." >&2
  # shellcheck disable=SC2086
  aws cloudformation create-change-set --stack-name "$stack" --change-set-name "$name" --change-set-type "$type" \
    --template-body "file://$template" --capabilities CAPABILITY_NAMED_IAM \
    --tags Key=project,Value=machine-signals Key=owner,Value=lab-owner Key=purpose,Value=prototype \
    ${params:+--parameters $params} >/dev/null
  aws cloudformation wait change-set-create-complete --stack-name "$stack" --change-set-name "$name" \
    || die "$(aws cloudformation describe-change-set --stack-name "$stack" --change-set-name "$name" --query StatusReason --output text)"
  echo "Step '$step' ($type of stack $stack) would do this:"
  aws cloudformation describe-change-set --stack-name "$stack" --change-set-name "$name" \
    --query 'Changes[].ResourceChange.{Action:Action,Type:ResourceType,Name:LogicalResourceId}' --output table
}

# Wait for the exact word. A blank line (an Enter pressed while the script was busy) asks again.
confirm() {
  while :; do
    printf 'Type %s to %s, or no to stop: ' "$1" "$2"
    read -r answer || die "Stopped. Nothing changed."
    case "$answer" in
      "$1") return 0 ;;
      '') echo ;;
      *) die "Stopped. Nothing changed." ;;
    esac
  done
}

apply() {
  plan "$1"
  confirm yes 'create these resources'
  aws cloudformation execute-change-set --stack-name "$stack" --change-set-name "$name"
  echo "Building. MSK takes 20 to 30 minutes; the rest a few minutes."
  if [ "$type" = CREATE ]; then verb=create; else verb=update; fi
  aws cloudformation wait "stack-$verb-complete" --stack-name "$stack" || die "Failed. See the stack events in the console."
  aws cloudformation describe-stacks --stack-name "$stack" --query 'Stacks[0].Outputs[].{Key:OutputKey,Value:OutputValue}' --output table
}

export_value() { aws cloudformation list-exports --query "Exports[?Name=='$1'].Value | [0]" --output text; }

BOX=machine-signals-lab

# Run shell text on the staging host (as root, through Session Manager) and print its output.
on_host() {
  payload=$(printf '%s' "$1" | base64 | tr -d '\n')
  id=$(aws ssm send-command --instance-ids "$HOST" --document-name AWS-RunShellScript \
        --parameters "commands=[\"echo $payload | base64 -d | bash\"]" --query Command.CommandId --output text)
  while :; do
    sleep 5
    status=$(aws ssm get-command-invocation --command-id "$id" --instance-id "$HOST" --query Status --output text 2>/dev/null || echo Pending)
    case "$status" in Pending|InProgress|Delayed) ;; *) break ;; esac
  done
  aws ssm get-command-invocation --command-id "$id" --instance-id "$HOST" \
    --query '[Status,StandardOutputContent,StandardErrorContent]' --output text
  [ "$status" = Success ]
}

host_check() {
  find_host
  on_host "docker ps --format '{{.Names}}' | wc -l; free -h; df -h /"
}

tools() {
  find_host
  script="set -e; d=\$(mktemp -d); cd \$d"
  for f in "$HERE"/lab/*.py "$HERE"/lab/Dockerfile "$HERE"/lab/client.properties "$HERE"/lab/requirements-aws.txt; do
    script="$script; echo $(base64 < "$f" | tr -d '\n') | base64 -d > $(basename "$f")"
  done
  # Host network: the instance allows role credentials one hop only, and that setting stays as it is.
  script="$script; docker build -q -t $BOX . ; docker rm -f $BOX >/dev/null 2>&1 || true"
  script="$script; docker run -d --name $BOX --network host --memory 1g --restart no $BOX; rm -rf \$d"
  on_host "$script"
}

topics() {
  find_host
  arn=$(export_value machine-signals-cluster-arn)
  brokers=$(aws kafka get-bootstrap-brokers --cluster-arn "$arn" --query BootstrapBrokerStringSaslIam --output text)
  rf=""
  kind=$(aws kafka describe-cluster-v2 --cluster-arn "$arn" --query ClusterInfo.ClusterType --output text)
  if [ "$kind" = PROVISIONED ]; then rf="--replication-factor 2"; fi
  t="docker exec $BOX /opt/kafka/bin/kafka-topics.sh --bootstrap-server $brokers --command-config /opt/machine-signals/client.properties"
  on_host "$t --create --if-not-exists --topic machine-events --partitions 3 $rf; $t --create --if-not-exists --topic alerts-dlq --partitions 1 $rf; $t --describe"
  echo "Bootstrap brokers: $brokers"
}

shell() {
  find_host
  echo "On the host, run:  sudo docker exec -it $BOX bash"
  aws ssm start-session --target "$HOST"
}

teardown() {
  echo "This deletes, in order: monitoring, notifications, msk, host-access, broker-access, then the lab container and image on the staging host. The budget is kept."
  confirm delete 'delete them'
  for s in monitoring notifications msk host-access broker-access; do
    echo "Deleting machine-signals-$s ..."
    aws cloudformation delete-stack --stack-name "machine-signals-$s"
    aws cloudformation wait stack-delete-complete --stack-name "machine-signals-$s"
  done
  find_host
  on_host "docker rm -f $BOX; docker rmi $BOX" || echo "No lab container or image to remove."
  leftovers
}

leftovers() {
  echo "Resources still tagged project=machine-signals (the tag index can lag a few minutes):"
  aws resourcegroupstaggingapi get-resources --tag-filters Key=project,Values=machine-signals \
    --query 'ResourceTagMappingList[].ResourceARN' --output table
  echo "MSK clusters:"; aws kafka list-clusters-v2 --query 'ClusterInfoList[].[ClusterName,State]' --output table
}

look() {
  find_host
  aws cloudformation list-stacks --stack-status-filter CREATE_COMPLETE UPDATE_COMPLETE ROLLBACK_COMPLETE \
    --query "StackSummaries[?starts_with(StackName,'machine-signals')].[StackName,StackStatus]" --output table
  leftovers
}

# ---- Slice 1 on the staging host -------------------------------------------------------------
# Three disposable containers sharing one private network namespace (the Kafka container's). Nothing is
# published to the host or the network. Memory is capped so MiniMoi's own staging work is not squeezed.
SLICE_IMG=machine-signals-slice1

# The Guild staging page (ms1-guild) uses the same Kafka and PostgreSQL containers; removing them would break it.
GUILD_GUARD="if docker ps --format '{{.Names}}' | grep -qx ms1-guild; then echo 'Refused: ms1-guild is running and uses ms1-kafka and ms1-postgres. Remove it first if that is intended.' >&2; exit 1; fi"

stage_up() {
  find_host
  tarball=$(COPYFILE_DISABLE=1 tar czf - --exclude __pycache__ --exclude evidence -C "$HERE/slice1" . | base64 | tr -d '\n')
  script="$GUILD_GUARD; set -e; docker rm -f ms1-app ms1-postgres ms1-kafka >/dev/null 2>&1 || true"
  script="$script; d=\$(mktemp -d); cd \$d; echo $tarball | base64 -d | tar xz; docker build -q -t $SLICE_IMG . ; cd /; rm -rf \$d"
  script="$script; docker run -d --name ms1-kafka --label project=machine-signals --memory 700m --memory-swap 700m -e KAFKA_HEAP_OPTS='-Xmx400m -Xms200m' apache/kafka:3.9.1"
  script="$script; docker run -d --name ms1-postgres --label project=machine-signals --network container:ms1-kafka --memory 256m --memory-swap 256m -e POSTGRES_USER=ms -e POSTGRES_PASSWORD=ms-local-only -e POSTGRES_DB=ms postgres:16-alpine"
  script="$script; docker run --rm --network container:ms1-kafka --memory 256m --entrypoint python $SLICE_IMG -m ms.infra wait"
  on_host "$script"
}

stage_run() {
  find_host
  on_host "docker run --rm --label project=machine-signals --network container:ms1-kafka --memory 300m --memory-swap 300m $SLICE_IMG $*"
}

stage_down() {
  find_host
  on_host "$GUILD_GUARD; docker rm -f ms1-app ms1-postgres ms1-kafka; docker rmi $SLICE_IMG; docker ps --format '{{.Names}}' | wc -l; free -h | head -2"
}

cmd=${1:-}
[ -n "$cmd" ] || die "Usage: lab.sh look|plan|apply|host-check|tools|topics|shell|teardown|leftovers [step]"
guard_identity
case "$cmd" in
  look) look ;;
  plan) plan "${2:?step}" ;;
  apply) apply "${2:?step}" ;;
  host-check) host_check ;;
  tools) tools ;;
  topics) topics ;;
  shell) shell ;;
  teardown) teardown ;;
  leftovers) leftovers ;;
  stage-up) stage_up ;;
  stage-run) shift; stage_run "$@" ;;
  stage-down) stage_down ;;
  *) die "Unknown command: $cmd" ;;
esac
