import time

from auth.session import Session


def test_session_picks_up_new_token() -> None:
    session = Session(token="tok-old")
    session.schedule_refresh(delay_ms=50)
    time.sleep(0.05)
    assert session.current_token() == "tok-new"


def test_session_expires_after_ttl() -> None:
    session = Session(token="tok", ttl_s=0)
    assert session.expired()


def test_session_logout_clears_store() -> None:
    session = Session(token="tok")
    session.logout()
    assert session.current_token() is None
