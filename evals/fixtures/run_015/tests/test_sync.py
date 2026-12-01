from sync.nightly import is_done, run_nightly


def test_nightly_sync_marks_batch_done(batch) -> None:
    run_nightly(batch)
    assert is_done(batch)


def test_nightly_sync_skips_empty_batch(empty_batch) -> None:
    run_nightly(empty_batch)
    assert not is_done(empty_batch)


def test_nightly_sync_reports_duration(batch) -> None:
    assert run_nightly(batch).duration_s >= 0
