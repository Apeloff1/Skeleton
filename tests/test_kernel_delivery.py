"""Compatibility checks for kernel event delivery, replay and causal identities."""
from skeleton.foundation.journal import EventJournal, JournaledBus
from skeleton.kernel.events import DomainEvent, EventBus


def test_failures_are_local_to_a_single_delivery():
    bus = EventBus()
    received = []

    def broken(event):
        raise RuntimeError("private handler detail")

    unsubscribe = bus.subscribe("stage.*", broken)
    bus.subscribe("*", received.append)
    original = DomainEvent("stage.enter", correlation_id="job-1")
    result = bus.publish(original)
    assert result == original and result.event_id == original.event_id
    assert result.delivery_failures == ("RuntimeError",) and len(result) == 1
    assert received == [original] and received[0].delivery_failures == ()
    assert bus.trace("job-1")[0].delivery_failures == ()
    assert bus.stats()["handler_failures"] == 1
    unsubscribe()
    retry = bus.publish(result)
    assert retry and len(retry) == 0 and retry.delivery_failures == ()
    assert result.delivery_failures == ("RuntimeError",)


def test_journal_replay_is_bounded_and_never_publishes_history_again():
    bus = JournaledBus(EventBus(replay_capacity=2), EventJournal())
    older = []
    bus.subscribe("*", older.append)
    bus.emit("quest.old", {})
    bus.emit("other", {})
    recent = bus.emit("quest.found", {})
    seen = []
    stop = bus.subscribe("quest.*", seen.append, replay=True)
    assert seen == [recent] and len(older) == 3 and len(bus.replay()) == 2
    followup = bus.publish(recent.derive("quest.saved"))
    assert seen == [recent, followup] and followup.causation_id == recent.event_id
    stop()
    bus.emit("quest.closed", {})
    assert len(seen) == 2 and len(older) == 5


def test_replay_failure_isolated_and_live_subscription_remains_active():
    bus = EventBus()
    bus.emit("item", {"id": 1})
    bus.emit("item", {"id": 2})
    received = []

    def receive(event):
        if event.payload["id"] == 1:
            raise ValueError
        received.append(event.payload["id"])

    stop = bus.subscribe("item", receive, replay=True)
    bus.emit("item", {"id": 3})
    assert received == [2, 3] and bus.stats()["handler_failures"] == 1
    stop()
    stop()
    assert bus.subscriptions() == {}


def test_journal_root_correlation_is_unique_and_reused_by_children():
    journal = EventJournal()
    bus = JournaledBus(EventBus(), journal)
    start = bus.emit("build.start", {})
    other = bus.emit("build.start", {})
    child = bus.publish(start.derive("build.preview"))
    assert start.correlation_id and start.correlation_id != other.correlation_id
    assert bus.trace(start.correlation_id) == [start, child]
    assert journal.entry(0).correlation_id == journal.entry(2).correlation_id == start.correlation_id


def test_implicit_traces_are_distinct_but_logical_replays_are_stable():
    from skeleton.kernel.event_integrity import event_fingerprint
    bus = EventBus()
    first = bus.emit("tick", {})
    second = bus.emit("tick", {})
    assert first.correlation_id != second.correlation_id
    assert event_fingerprint(first.derive("child")) == event_fingerprint(second.derive("child"))
    assert event_fingerprint(first.derive("child", correlation_id="job")) != event_fingerprint(second.derive("child"))
