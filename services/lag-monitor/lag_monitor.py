"""External consumer-lag monitor.

Measures lag from OUTSIDE the consumer: Kafka's committed offset for the group
vs. the newest offset in each partition. Unlike the consumer's own lag metric,
this keeps rising while the consumer is dead and does not reset to 0 when the
consumer restarts. (Same idea as kafka-exporter or Burrow, kept tiny.)

Metrics on :9308/metrics
  kafka_consumergroup_lag{group,topic,partition}   messages behind
  kafka_lag_monitor_up                             1 if the last check worked
"""

import logging
import os
import time

from confluent_kafka import Consumer, ConsumerGroupTopicPartitions, KafkaException, TopicPartition
from confluent_kafka.admin import AdminClient
from prometheus_client import Gauge, start_http_server

BOOTSTRAP = os.environ.get("KAFKA_BOOTSTRAP", "kafka:9092")
GROUP = os.environ.get("KAFKA_GROUP_ID", "portfolio-consumer")
TOPIC = os.environ.get("KAFKA_TOPIC", "prices")
INTERVAL = float(os.environ.get("CHECK_INTERVAL_SECONDS", "2"))
PORT = int(os.environ.get("PORT", "9308"))

log = logging.getLogger("lag-monitor")

LAG = Gauge("kafka_consumergroup_lag", "Messages behind", ["group", "topic", "partition"])
UP = Gauge("kafka_lag_monitor_up", "1 if the last lag check succeeded")


def compute_lag(committed, high_watermarks):
    """committed: {partition: offset or None}; high_watermarks: {partition: offset}.

    No committed offset yet (new group) counts as everything unread from 0;
    that is conservative but rare once the consumer has run once.
    """
    lag = {}
    for partition, high in high_watermarks.items():
        offset = committed.get(partition)
        if offset is None or offset < 0:
            offset = 0
        lag[partition] = max(0, high - offset)
    return lag


def check(admin, probe):
    meta = probe.list_topics(TOPIC, timeout=5).topics[TOPIC]
    partitions = sorted(meta.partitions)
    request = ConsumerGroupTopicPartitions(GROUP, [TopicPartition(TOPIC, p) for p in partitions])
    result = admin.list_consumer_group_offsets([request])[GROUP].result(timeout=5)
    committed = {tp.partition: tp.offset for tp in result.topic_partitions}
    highs = {}
    for p in partitions:
        _low, high = probe.get_watermark_offsets(TopicPartition(TOPIC, p), timeout=5, cached=False)
        highs[p] = high
    return compute_lag(committed, highs)


def make_clients():
    admin = AdminClient({"bootstrap.servers": BOOTSTRAP})
    # A plain consumer used only to read watermarks; it never subscribes, so
    # it does not join (or disturb) the group it is watching.
    probe = Consumer({"bootstrap.servers": BOOTSTRAP, "group.id": "lag-monitor-probe",
                      "enable.auto.commit": False})
    return admin, probe


def should_reset(consecutive_failures):
    """Rebuild the Kafka clients after this many failed checks in a row.

    Measured: after a broker restart the AdminClient sometimes stayed wedged
    (every offset request timed out) until the NEXT broker restart, ~10 min
    later. Fresh clients reconnect cleanly.
    """
    return consecutive_failures > 0 and consecutive_failures % RESET_AFTER_FAILURES == 0


RESET_AFTER_FAILURES = int(os.environ.get("RESET_AFTER_FAILURES", "3"))


def main():
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    start_http_server(PORT)
    admin, probe = make_clients()
    failures = 0
    log.info("watching group=%s topic=%s every %.0fs", GROUP, TOPIC, INTERVAL)
    while True:
        try:
            for partition, value in check(admin, probe).items():
                LAG.labels(group=GROUP, topic=TOPIC, partition=str(partition)).set(value)
            UP.set(1)
            if failures:
                log.info("lag check recovered after %d failed checks", failures)
            failures = 0
        except (KafkaException, KeyError, TimeoutError) as exc:
            # Keep the last lag values; StalePrices covers a dead broker.
            UP.set(0)
            failures += 1
            log.warning("lag check failed (%d in a row): %s %s", failures, type(exc).__name__, exc)
            if should_reset(failures):
                log.warning("rebuilding Kafka clients")
                try:
                    probe.close()
                except Exception as close_exc:  # noqa: BLE001 - best effort; client may be wedged
                    log.warning("closing old probe failed: %s", close_exc)
                admin, probe = make_clients()
        time.sleep(INTERVAL)


if __name__ == "__main__":
    main()
