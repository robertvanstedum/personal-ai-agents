# Kafka hands-on lab

17 Dec 2026. A learning lab, not the proof of concept. One Kafka broker on your Mac, a fleet emulator that pumps machine events in, and an alert consumer you can slow down, multiply and kill. Invented data only.

Run on 17 Dec 2026 against the local broker: events flowed, alerts printed, lag drained to zero and an unreadable record reached the dead-letter topic. Lessons 5, 6 and 8 (scale out, kill, replay) have not been rehearsed.

Every command below is run in the Mac Terminal, from this folder. `K` is a shortcut for "run a Kafka tool inside the container".

## Setup (once)

```bash
make up venv          # from the project folder: own Docker VM, one broker, Python packages
cd lab
source ../.venv/bin/activate
export DOCKER_HOST=unix://$HOME/.colima/machine-signals/docker.sock
alias K='docker exec -it machine-signals-kafka'
```

In each new Terminal tab, repeat the `cd`, `source .venv/bin/activate` and `alias` lines.

## Lesson 1. A topic and its partitions

```bash
K /opt/kafka/bin/kafka-topics.sh --bootstrap-server localhost:9092 --create --topic machine-events --partitions 3
K /opt/kafka/bin/kafka-topics.sh --bootstrap-server localhost:9092 --create --topic alerts-dlq --partitions 1
K /opt/kafka/bin/kafka-topics.sh --bootstrap-server localhost:9092 --describe --topic machine-events
```

Look for: three partitions, each with a leader. With one broker, every leader is broker 1.

## Lesson 2. Watch events flow

Tab 1, a plain reader that prints everything:

```bash
K /opt/kafka/bin/kafka-console-consumer.sh --bootstrap-server localhost:9092 --topic machine-events \
  --property print.key=true --property print.partition=true --property print.offset=true
```

Tab 2, the emulator:

```bash
python emulator.py --machines 20 --rate 5
```

Look for: each machine id (the key) always shows the same partition number. That is how order per machine is kept. Offsets count up separately in each partition.

If the reader complains about `--property`, your version wants `--formatter-property` in its place.

Stop the plain reader with Ctrl-C. Leave the emulator running.

## Lesson 3. A consumer group and its lag

Tab 1:

```bash
python alert_consumer.py --name A
```

Tab 3:

```bash
K /opt/kafka/bin/kafka-consumer-groups.sh --bootstrap-server localhost:9092 --describe --group alerts
```

Look for: one row per partition with CURRENT-OFFSET (where the group has read to), LOG-END-OFFSET (where the topic ends) and LAG (the difference). LAG should be near zero. Run it a few times.

## Lesson 4. Make it fall behind

Stop consumer A (Ctrl-C) and restart it slow, so each event takes half a second:

```bash
python alert_consumer.py --name A --slow 0.5
```

Stop the emulator and restart it faster, with a heat storm:

```bash
python emulator.py --machines 200 --rate 30 --storm
```

Re-run the `--describe` command every 20 seconds.

Look for: LAG climbing on all three partitions. In consumer A's output, `age=` growing on each alert and the word DELAYED appearing. Lag is the cause; age is what the customer feels.

## Lesson 5. Scale out, and hit the ceiling

Open three more tabs and start B, C and D the same way:

```bash
python alert_consumer.py --name B --slow 0.5
```

Look for: "revoked" and "assigned" lines as Kafka shares the partitions out (a rebalance). With three partitions, three instances each get one. The fourth gets none and sits idle: you cannot have more working readers than partitions.

At 30 events a second and 2 a second per instance, three instances still fall behind. Lower the emulator to `--rate 5` and watch LAG drain.

## Lesson 6. Kill one mid-flight (at least once)

Stop the emulator. Stop every consumer except A. Run A slow, and kill it hard while it is working:

```bash
python alert_consumer.py --name A --slow 2
# in another tab, while A is mid-event:
pkill -9 -f "alert_consumer.py --name A"
python alert_consumer.py --name A
```

Look for: the restarted A re-reads the event it was on, because the offset was never committed. Nothing is lost. If that event raised an alert, the alert prints a second time, because the "seen" list lived only in the dead process's memory. That is why a real sender keeps its duplicate check in a shared table.

## Lesson 7. A poison message

With A running, send one line that is not valid JSON:

```bash
K bash -c 'echo "this is not json" | /opt/kafka/bin/kafka-console-producer.sh --bootstrap-server localhost:9092 --topic machine-events'
K /opt/kafka/bin/kafka-console-consumer.sh --bootstrap-server localhost:9092 --topic alerts-dlq --from-beginning --property print.headers=true
```

Look for: A prints "unreadable -> alerts-dlq" and keeps going. The second command shows the bad record parked in the dead-letter topic with its reason.

## Lesson 8. Replay

Stop all consumers, then move the group's bookmark back to the start and run A again:

```bash
K /opt/kafka/bin/kafka-consumer-groups.sh --bootstrap-server localhost:9092 --group alerts --topic machine-events --reset-offsets --to-earliest --execute
python alert_consumer.py --name A
```

Look for: A re-reads the whole history. Kafka kept everything; reading did not remove it. Note every `age=` is now large: replayed events are old events.

A different group name reads independently from the start without disturbing the first:

```bash
python alert_consumer.py --name X --group dashboards
```

## Clean up

```bash
make down                  # from the project folder
```

## What you can now say

- I have created topics, produced keyed events and watched them land per partition.
- I have watched consumer lag grow and drain, and seen the age of events at the consumer.
- I have scaled a consumer group and hit the partition ceiling.
- I have killed a consumer mid-event and seen at-least-once delivery produce a repeat.
- I have routed a poison message to a dead-letter topic and replayed a topic from the start.
