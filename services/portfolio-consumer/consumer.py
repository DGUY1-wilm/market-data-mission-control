"""Background Kafka consumer: reads price events and updates the portfolio.

It also reports its own consumer lag (how many messages it is behind the end
of the topic). Limitation: a dead consumer can't report lag, and a restarted
one starts again at 0. That is why alerting uses the external lag-monitor
service instead; this self-reported value is kept for comparison.
"""

import logging
import threading
import time

from confluent_kafka import Consumer, KafkaError, KafkaException

from portfolio import parse_event

log = logging.getLogger(__name__)

LAG_CHECK_SECONDS = 2.0


class PriceConsumer(threading.Thread):
    def __init__(self, portfolio, stats, bootstrap, topic, group_id, process_delay=0.0):
        super().__init__(daemon=True, name="price-consumer")
        self.portfolio = portfolio
        self.stats = stats
        self.topic = topic
        # Artificial per-message delay, used later to simulate a slow consumer.
        self.process_delay = process_delay
        self._stop_event = threading.Event()
        self._consumer = Consumer(
            {
                "bootstrap.servers": bootstrap,
                "group.id": group_id,
                "auto.offset.reset": "earliest",
                "enable.auto.commit": True,
                # Commit progress every 1 s (default 5 s), so the external lag
                # monitor sees an up-to-date position.
                "auto.commit.interval.ms": 1000,
                # If this consumer dies WITHOUT leaving the group (e.g. kill -9),
                # Kafka reassigns its partition after 10 s instead of 45 s.
                "session.timeout.ms": 10000,
                "heartbeat.interval.ms": 3000,
            }
        )

    def run(self):
        self._consumer.subscribe([self.topic])
        last_lag_check = 0.0
        while not self._stop_event.is_set():
            self.stats.last_loop_at = time.time()  # liveness heartbeat
            msg = self._consumer.poll(1.0)
            if msg is not None:
                self._handle(msg)
            if time.time() - last_lag_check >= LAG_CHECK_SECONDS:
                self._update_lag()
                last_lag_check = time.time()
        # close() commits final offsets and LEAVES the group, so the next
        # consumer gets the partition immediately.
        self._consumer.close()
        log.warning("kafka consumer closed cleanly (left group)")

    def _handle(self, msg):
        if msg.error():
            if msg.error().code() != KafkaError._PARTITION_EOF:
                log.warning("kafka error: %s", msg.error())
                self.stats.kafka_errors.inc()
            return
        try:
            event = parse_event(msg.value())
        except ValueError as exc:
            log.warning("skipping bad message at offset %s: %s", msg.offset(), exc)
            self.stats.invalid.inc()
            return
        self.portfolio.apply(event)
        self.stats.consumed.inc()
        if self.process_delay:
            time.sleep(self.process_delay)

    def _update_lag(self):
        """Lag = latest offset in each partition minus our current position."""
        try:
            partitions = self._consumer.assignment()
            if not partitions:
                return
            total = 0
            for tp in self._consumer.position(partitions):
                _low, high = self._consumer.get_watermark_offsets(tp, timeout=2, cached=False)
                if tp.offset >= 0:  # negative = no position yet
                    total += max(0, high - tp.offset)
            self.stats.lag.set(total)
        except KafkaException as exc:
            # Keep the last known value; staleness alerts cover a dead broker.
            log.warning("lag check failed: %s", exc)
            self.stats.kafka_errors.inc()

    def stop(self):
        self._stop_event.set()

    def shutdown(self, timeout=10):
        """Stop the loop and wait for the clean close (called at process exit)."""
        self.stop()
        self.join(timeout)
