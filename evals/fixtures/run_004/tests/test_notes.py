import pytest

from notes.repo import NoteNotFound, NoteRepo

repo = NoteRepo()


def test_save_note_assigns_id() -> None:
    note = repo.save("draft")
    assert note.id == 1


def test_save_second_note_increments_id() -> None:
    repo.save("ideas")
    note = repo.save("todo")
    assert note.id == 3


def test_listing_returns_all_saved_notes() -> None:
    assert len(repo.list_notes()) == 3


def test_delete_unknown_note_raises() -> None:
    with pytest.raises(NoteNotFound):
        repo.delete(999)
