from reports.titles import cover_page, monthly_title


def test_monthly_title_uses_current_month() -> None:
    assert monthly_title() == "Report 2024-05"


def test_cover_page_shows_period() -> None:
    assert cover_page() == "Period: May 2024"


def test_titles_are_ascii() -> None:
    assert monthly_title().isascii()
