"""Publishes each price tick to Kafka, one message per symbol (key = symbol).

If Kafka is down, the price service keeps serving prices over HTTP; failed
sends are counted, not fatal. Downstream staleness alerts catch the outage.
"""

import json
import logging
import time

from confluent_kafka import KafkaException, Producer

log = logging.getLogger(__name__)


def build_event(symbol, price, seq, ts=None):
    return {"symbol": symbol, "price": price, "seq": seq, "ts": ts or time.time()}


class KafkaPublisher:
    def __init__(self, bootstrap, topic, on_result=None):
        self.topic = topic
        self.on_result = on_result or (lambda ok: None)
        self._producer = Producer(
            {
                "bootstrap.servers": bootstrap,
                "acks": "all",
                "linger.ms": 5,
                # Give up on a message after 5 s instead of buffering forever.
                "message.timeout.ms": 5000,
            }
        )

    def _delivered(self, err, _msg):
        if err is not None:
            log.warning("kafka delivery failed: %s", err)
        self.on_result(err is None)

    def publish(self, snapshot, seq):
        ts = time.time()
        for symbol, price in snapshot.items():
            event = build_event(symbol, price, seq, ts)
            try:
                self._producer.produce(
                    self.topic,
                    key=symbol.encode(),
                    value=json.dumps(event).encode(),
                    on_delivery=self._delivered,
                )
            except (BufferError, KafkaException) as exc:
                log.warning("kafka produce failed: %s", exc)
                self.on_result(False)
        self._producer.poll(0)  # run delivery callbacks
