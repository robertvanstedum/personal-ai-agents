"""Stack plumbing: wait for Kafka and Postgres, create topics, reset a run."""
import json
import sys
import time
import uuid

from confluent_kafka.admin import AdminClient, NewTopic

from . import common


def admin():
    return AdminClient({"bootstrap.servers": common.BOOTSTRAP, "broker.address.family": "v4"})


def wait_ready(timeout=90):
    end = time.time() + timeout
    kafka_ok = pg_ok = False
    while time.time() < end and not (kafka_ok and pg_ok):
        if not kafka_ok:
            try:
                admin().list_topics(timeout=3)
                kafka_ok = True
            except Exception:
                pass
        if not pg_ok:
            try:
                common.connect().close()
                pg_ok = True
            except Exception:
                pass
        time.sleep(1)
    if not (kafka_ok and pg_ok):
        raise SystemExit(f"stack not ready (kafka={kafka_ok}, postgres={pg_ok})")


def recreate_topics():
    """Delete and recreate the two slice 1 topics. Legacy lab topics are never touched."""
    a = admin()
    names = [common.TOPIC_IN, common.TOPIC_OUT]
    existing = set(a.list_topics(timeout=10).topics)
    todel = [n for n in names if n in existing]
    if todel:
        for f in a.delete_topics(todel, operation_timeout=15).values():
            f.result()
        end = time.time() + 30
        while time.time() < end and set(a.list_topics(timeout=10).topics) & set(todel):
            time.sleep(0.3)
    new = [NewTopic(common.TOPIC_IN, num_partitions=common.PARTITIONS, replication_factor=1),
           NewTopic(common.TOPIC_OUT, num_partitions=common.PARTITIONS, replication_factor=1)]
    for f in a.create_topics(new, operation_timeout=15).values():
        f.result()
    time.sleep(1)  # let leaders settle


def reset_run(scenario, seed, start_clock, profile=None, overrides=None, real_clock=False):
    """Fresh schema, fresh topics, new consumer groups. Returns the run id."""
    run_id = time.strftime("%Y%m%d-%H%M%S") + "-" + uuid.uuid4().hex[:4]
    recreate_topics()
    with common.connect() as conn:
        conn.execute("SET search_path = public")
        sql = (common.ROOT / "schema.sql").read_text()
        conn.execute(sql)
        conn.execute("SET search_path = ms")
        conn.execute(
            "INSERT INTO run (run_id, scenario, seed, group_eval, group_notify, clock_now, policy, clock_real)"
            " VALUES (%s,%s,%s,%s,%s,%s,%s,%s)",
            (run_id, scenario, seed, f"ms1-eval-{run_id}", f"ms1-notify-{run_id}", start_clock,
             json.dumps(common.build_policy(profile, overrides)), real_clock),
        )
    return run_id


def run_info(conn=None):
    own = conn is None
    conn = conn or common.connect()
    try:
        return conn.execute("SELECT * FROM run").fetchone()
    finally:
        if own:
            conn.close()


if __name__ == "__main__":
    cmd = sys.argv[1] if len(sys.argv) > 1 else "wait"
    if cmd == "wait":
        wait_ready()
        print("kafka and postgres ready")
