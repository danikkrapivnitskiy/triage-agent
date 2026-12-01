from pathlib import Path

from reporting.export import build_archive, build_header


def test_export_monthly_archive(tmp_path: Path) -> None:
    path = build_archive(period="2024-04", out_dir=tmp_path)
    assert path.exists()
    assert path.stat().st_size > 0


def test_export_header_row() -> None:
    assert build_header() == ["date", "account", "amount"]


def test_export_empty_period(tmp_path: Path) -> None:
    assert build_archive(period="1999-01", out_dir=tmp_path).stat().st_size > 0
