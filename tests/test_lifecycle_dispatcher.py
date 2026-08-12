from __future__ import annotations

from eval.lifecycle import FailureOwner, RecoveryAction, RecoveryDecision
from eval.lifecycle_dispatcher import LifecycleDispatcher, recovery_summary


def _decision(action, *, retry=False, delay=None, repair_class=None):
    return RecoveryDecision(
        FailureOwner.EXTERNAL_DEPENDENCY, action, retry, delay, "test", repair_class,
    )


def test_retry_needs_both_policy_permission_and_callback():
    calls = []
    blocked = LifecycleDispatcher(retry=lambda delay: calls.append(delay)).dispatch(
        _decision(RecoveryAction.RETRY_WITH_BACKOFF, retry=False, delay=5),
    )
    assert blocked.applied is False and calls == []
    applied = LifecycleDispatcher(retry=lambda delay: calls.append(delay)).dispatch(
        _decision(RecoveryAction.RETRY_WITH_BACKOFF, retry=True, delay=10),
    )
    assert applied.applied is True and calls == [10]


def test_client_and_engine_failures_pause_or_queue_instead_of_replaying():
    pauses, repairs = [], []
    dispatcher = LifecycleDispatcher(
        pause=pauses.append, enqueue_repair=repairs.append,
    )
    client = dispatcher.dispatch(_decision(RecoveryAction.REQUEST_CLIENT_RESOURCE))
    repair = dispatcher.dispatch(_decision(RecoveryAction.REPAIR, repair_class="dataflow"))
    assert client.category == "client_resource_required"
    assert repair.category == "repair_queued"
    assert pauses == ["client_resource_required"] and repairs == ["dataflow"]


def test_summary_exposes_no_step_identifiers():
    summary = recovery_summary({
        "private-step": LifecycleDispatcher(retry=lambda _delay: None).dispatch(
            _decision(RecoveryAction.RETRY_WITH_BACKOFF, retry=True, delay=5),
        ),
    })
    assert summary["retry_scheduled"] is True
    assert "private-step" not in str(summary)
