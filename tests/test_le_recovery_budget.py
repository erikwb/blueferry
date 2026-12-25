"""Recovery cannot turn a flapping phone into an unbounded dial/reset loop."""
from itertools import pairwise

from blueferry.le_recovery_budget import LeRecoveryBudget


def test_rolling_limit_and_cooldown():
    now = 0.0
    budget = LeRecoveryBudget(lambda: now)
    for allowed, next_time in ((0, 30), (30, 90), (90, 210), (210, 600)):
        now = allowed
        assert budget.take()
        now = next_time - 0.01
        assert not budget.take()
    now = 600
    assert budget.take()
    assert not budget.take()


def test_only_sustained_fresh_health_forgives_budget():
    now = 0.0
    budget = LeRecoveryBudget(lambda: now)
    for now in (0, 30, 90, 210):  # noqa: B007 - read through the injected clock
        assert budget.take()
    for now in (220, 280):
        budget.observe_health(True, now)
    budget.observe_health(False, None)
    for now in (290, 350, 410):
        budget.observe_health(True, now)
        assert not budget.take()
    now = 470
    budget.observe_health(True, now)
    assert budget.take()


def test_old_proof_and_missing_observations_do_not_forgive_budget():
    now = 0.0
    budget = LeRecoveryBudget(lambda: now)
    for now in (0, 30, 90, 210):  # noqa: B007 - read through the injected clock
        assert budget.take()
    budget.observe_health(True, 210)
    now = 400
    budget.observe_health(True, now)  # A long unobserved gap starts a new dwell.
    assert not budget.take()
    now = 490
    budget.observe_health(True, 210)  # Connected=true alone proves nothing.
    assert not budget.take()
    now = 580
    budget.observe_health(True, now)
    assert not budget.take()


def test_budget_peek_matches_take_and_changes_nothing() -> None:
    clock = [1000.0]
    budget = LeRecoveryBudget(lambda: clock[0])
    assert budget.available()
    assert budget.take()
    assert not budget.available()  # 30 s spacing
    clock[0] += 30
    assert budget.available() and budget.available()
    assert budget.take()


def test_peek_agrees_with_take_across_escalated_rests() -> None:
    # Drive the budget through filled windows that escalate (a 30 min rest,
    # then 60 min lifted early by short health, then 2 h), trying every 10 s. Before each take
    # the peek must answer exactly what take() then decides, and a twin that
    # is never peeked must decide the same, so peeking changes nothing.
    clock = [0.0]
    budget = LeRecoveryBudget(lambda: clock[0])
    twin = LeRecoveryBudget(lambda: clock[0])
    granted = []
    while clock[0] <= 4 * 3600:
        if 4000 <= clock[0] <= 4300:
            budget.observe_health(True, clock[0])
            twin.observe_health(True, clock[0])
        peek = budget.available()
        assert budget.available() == peek
        took = budget.take()
        assert took == peek
        assert twin.take() == took
        if took:
            granted.append(clock[0])
        clock[0] += 10
    gaps = [b - a for a, b in pairwise(granted)]
    # The rests really happened: 30 min, then the doubled rest after health
    # only lifted the window, so the next fill rests 2 h.
    assert 1800 in gaps and 7200 in gaps


def _fill(budget, clock, start):
    for offset in (0, 30, 90, 210):
        clock[0] = start + offset
        assert budget.take()
    return clock[0]


def test_repeatedly_filled_windows_escalate_to_a_long_rest():
    clock = [0.0]
    budget = LeRecoveryBudget(lambda: clock[0])

    last = _fill(budget, clock, 0)  # First filled window: the ordinary 600 s window applies.
    last = _fill(budget, clock, last + 600)  # Second filled window: rest for 30 minutes.
    for clock[0] in (last + 600, last + 1799):
        assert not budget.take()
    clock[0] = last + 1800
    last = _fill(budget, clock, clock[0])  # Third: the rest doubles to an hour.
    clock[0] = last + 3599
    assert not budget.take()
    clock[0] = last + 3600
    last = _fill(budget, clock, clock[0])
    clock[0] = last + 7199
    assert not budget.take()
    last = _fill(budget, clock, last + 7200)
    clock[0] = last + 7200  # Capped at two hours even on the fifth fill.
    assert budget.take()


def test_short_health_lifts_the_window_but_not_the_escalation():
    clock = [0.0]
    budget = LeRecoveryBudget(lambda: clock[0])

    first = _fill(budget, clock, 0)
    last = _fill(budget, clock, first + 600)
    for clock[0] in (last + 10, last + 90, last + 170, last + 190):
        budget.observe_health(True, clock[0])
    assert budget.take()  # 180 s of health refunds the window as before...
    for offset in (30, 90, 210):
        clock[0] = last + 190 + offset
        assert budget.take()
    clock[0] += 600
    assert not budget.take()  # ...but a third filled window still rests long.


def test_sustained_health_forgives_the_escalation():
    clock = [0.0]
    budget = LeRecoveryBudget(lambda: clock[0])

    first = _fill(budget, clock, 0)
    last = _fill(budget, clock, first + 600)
    t = last
    while t <= last + 1000:
        clock[0] = t
        budget.observe_health(True, t)
        t += 60
    _fill(budget, clock, clock[0])  # Escalation forgiven: this filled window counts as the first.
    clock[0] += 600
    assert budget.take()


def test_overlapping_windows_do_not_count_the_same_recovery_twice():
    clock = [0.0]
    budget = LeRecoveryBudget(lambda: clock[0])
    for clock[0] in (0, 30, 90, 210):
        assert budget.take()
    # At 601 only the first attempt expired. The other three already
    # counted toward the first full window. Keep the normal 240 s delay.
    clock[0] = 601
    assert budget.take()
    clock[0] = 840
    assert not budget.take()
    for clock[0] in (841, 901, 1021):
        assert budget.take()
    clock[0] = 1021 + 1799
    assert not budget.take()
    clock[0] += 1
    assert budget.take()
