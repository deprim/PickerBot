"""Common prediction clock for historical features and market comparisons."""


def prediction_instant(start_time: int, draft_completed_at: int | None,
                       end_time_estimate: int | None) -> tuple[int, bool]:
    if (type(draft_completed_at) is int and type(end_time_estimate) is int
            and max(0, start_time - 86400) < draft_completed_at < end_time_estimate):
        return draft_completed_at, True
    return start_time, False
