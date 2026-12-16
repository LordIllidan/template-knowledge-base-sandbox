from kb.application.usage import ModelUsage, UsageMeter, usage_between


def test_meter_sums_calls_and_tokens_per_model() -> None:
    meter = UsageMeter()

    meter.record("haiku", 100, 20)
    meter.record("haiku", 50, 5)
    meter.record("embed", 30)

    assert meter.snapshot() == {"haiku": ModelUsage(2, 150, 25), "embed": ModelUsage(1, 30, 0)}
    assert meter.snapshot()["haiku"].tokens == 175


def test_usage_between_snapshots_keeps_only_active_models() -> None:
    meter = UsageMeter()
    meter.record("haiku", 100, 20)
    meter.record("embed", 30)
    before = meter.snapshot()

    meter.record("haiku", 10, 1)
    meter.record("opus", 7, 3)

    assert usage_between(before, meter.snapshot()) == {"haiku": ModelUsage(1, 10, 1), "opus": ModelUsage(1, 7, 3)}
