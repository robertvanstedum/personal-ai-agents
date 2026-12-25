# AWS setup session

A walking skeleton: one event in, through Amazon MSK (managed Kafka), one email out. One piece at a time; nothing is built without a typed `yes`.

MSK prices were read from the AWS price list on 17 December 2026, us-east-1.

## Before you start

1. **Sign in with a lab identity.** The Mac's default login is MiniMoi's deploy user. It has no Kafka, SNS or budget rights, and the script refuses to use it. Sign in with your console identity (needs administrator rights, or CloudFormation, EC2, IAM, MSK, SNS, CloudWatch, Budgets and SSM):
   ```bash
   aws login --profile machine-signals
   ```
2. **Session Manager plugin**, for the shell on the staging host: `brew install --cask session-manager-plugin`. The console's Session Manager works without it.

## Where this runs

**The staging host** (decided by the owner, 17 December). The brokers go in the staging network behind their own firewall, which admits only the staging host. The Kafka tools and lab code run in one disposable container on that host; nothing is installed on the host itself.

What this touches on staging, all removed by `teardown`:

- Permissions for this cluster are added to the staging host's role. Anything else running on that host can use them too.
- A container, `machine-signals-lab`, limited to 1 GB, on the host's network (the instance gives role credentials to the host network only, and that setting is left alone).
- Production is a separate instance with a separate firewall and role. It shares the network, and the broker firewall does not admit it.

The host is shared with MiniMoi work, so run `host-check` first. The script picks the running instance named `minimoi-staging*`; on 17 December that was `minimoi-staging-large-temporary`. If it is replaced, run `tools` again.

## Kafka: which cluster

| | Provisioned, 2 × `kafka.t3.small` (proposed) | Serverless |
|---|---|---|
| Per hour | $0.09 | $0.75, plus $0.0015 per partition-hour |
| Left on for 30 days | about $66 | about $540 |
| You see | brokers, storage, versions, configuration | very little |
| Lag metrics in step 8 | yes | check: the dashboard template assumes provisioned |

The staging host already exists and adds nothing. A four-hour session on the proposed option is under $1 if torn down afterwards.

## Steps

Run from the project folder. `plan` shows, `apply` builds.

| # | Command | What it is, in plain words | How you know it worked |
|---|---|---|---|
| 0 | `scripts/lab.sh apply cost-guard` | A spending alarm by email | The budget shows in the console |
| 1 | `scripts/lab.sh look`, `host-check`, then `apply broker-access` | A firewall for the brokers that admits only the staging host | The rule on the `machine-signals-brokers` security group |
| 2 | `apply host-access` | Lets the staging host's role (an identity without a password) use this cluster | The policy shows on the role |
| 5 | `scripts/lab.sh tools` | Builds the container with the Kafka tools and your code | It prints a container id |
| 4 | `apply msk-provisioned` | The Kafka cluster. 20 to 30 minutes | Cluster state is Active |
| 6 | `scripts/lab.sh topics` | The event streams: 3 partitions, 2 copies | Describe output lists leaders and replicas |
| 6 | console producer and consumer on the host (below) | First message end to end | A typed line appears |
| 7 | run emulator and consumer in the container | Your own code against managed Kafka | Alerts print; group lag near zero |
| 9 | `apply notifications` | Email fan-out (SNS). Confirm the email AWS sends first | An overheat email arrives |
| 8 | `apply monitoring` | Lag dashboard and one alarm | Lag rises in a slow run; the alarm changes state |
| end | `scripts/lab.sh teardown` | Delete everything except the budget | `leftovers` lists nothing billable |

Text messages in the US need a registered sender number, so the skeleton uses email.

### In the lab container

`scripts/lab.sh shell`, then:

```bash
sudo docker exec -it machine-signals-lab bash
B='<bootstrap brokers printed by lab.sh topics>'
# step 6: read in one session, type a line in another
/opt/kafka/bin/kafka-console-consumer.sh --bootstrap-server $B --consumer.config client.properties --topic machine-events
/opt/kafka/bin/kafka-console-producer.sh --bootstrap-server $B --producer.config client.properties --topic machine-events
# step 7 onward
python alert_consumer.py --bootstrap $B --sns-topic-arn <TopicArn>   # leave the SNS option off until step 9
python emulator.py --bootstrap $B --machines 20 --rate 5 --storm
```

The line typed in step 6 is not a valid event, so the alert consumer will park it in `alerts-dlq` when it reads it. That is expected.

## State of this folder

The templates pass `cfn-lint` and the container image builds and runs on the Mac. **Nothing here has been run against AWS**, so expect to fix something in the session.
