"""The R2 archive of the raw layer (src/extract/archive.py), with a fake R2 client: no network, no keys."""

import csv
import io
from datetime import datetime, timezone

import pytest

from src.extract import archive, common


class FakeR2:
    """The calls archive.py makes, on a dict instead of a bucket."""

    def __init__(self, fail=False):
        self.objects, self.fail = {}, fail

    def put_object(self, Bucket, Key, Body, Metadata=None):
        if self.fail:
            raise ConnectionError("R2 unreachable")
        self.objects[Key] = Body

    def get_object(self, Bucket, Key):
        return {"Body": io.BytesIO(self.objects[Key])}

    def head_object(self, Bucket, Key):
        return {"ETag": str(hash(self.objects[Key]))}

    def get_paginator(self, name):
        return self

    def paginate(self, Bucket, Prefix):
        yield {"Contents": [{"Key": k} for k in sorted(self.objects) if k.startswith(Prefix)]}


def at(day, hour=6):
    return datetime(2026, 11, day, hour, 0, 0, tzinfo=timezone.utc)


@pytest.fixture
def r2(tmp_path, monkeypatch):
    """Archiving switched on with dummy settings, and its state file in a temporary folder."""
    for name in archive.SETTINGS:
        monkeypatch.setenv(name, "dummy")
    monkeypatch.setattr(archive, "STATE_PATH", tmp_path / "state" / "archive.json")
    return FakeR2()


def test_off_without_settings(tmp_path, monkeypatch):
    for name in archive.SETTINGS:
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(archive, "STATE_PATH", tmp_path / "archive.json")
    fake = FakeR2()
    assert archive.archive_file("wikipedia_stadiums", "England.html", b"<html>", client=fake) is None
    assert fake.objects == {}


def test_each_new_version_gets_its_own_dated_key(r2):
    first = archive.archive_file("wikipedia_stadiums", "England.html", b"v1", now=at(20), client=r2)
    assert first == "raw/wikipedia_stadiums/2026-11-20T060000Z/England.html"
    # same content the next day: nothing uploaded, the existing key is returned
    assert archive.archive_file("wikipedia_stadiums", "England.html", b"v1", now=at(21), client=r2) == first
    # new content: a new key, and the old version is still there (never overwritten)
    second = archive.archive_file("wikipedia_stadiums", "England.html", b"v2", now=at(22), client=r2)
    assert second == "raw/wikipedia_stadiums/2026-11-22T060000Z/England.html"
    assert r2.objects == {first: b"v1", second: b"v2"}


def test_failed_upload_does_not_stop_and_is_retried(r2, caplog):
    down = FakeR2(fail=True)
    assert archive.archive_file("football_data_org", "PL__teams.json", b"{}", client=down) is None
    assert "upload of football_data_org/PL__teams.json failed" in caplog.text
    assert archive.lookup("football_data_org", "PL__teams.json") is None  # so the next run tries again
    assert archive.archive_file("football_data_org", "PL__teams.json", b"{}", client=r2) is not None


def test_restore_gives_the_raw_layer_of_that_day(r2, tmp_path):
    archive.archive_file("wikipedia_stadiums", "England.html", b"good", now=at(20), client=r2)
    archive.archive_file("football_data_org", "PL__teams.json", b"teams", now=at(20), client=r2)
    archive.archive_file("wikipedia_stadiums", "England.html", b"broken", now=at(23), client=r2)

    target = tmp_path / "snapshot"
    assert archive.restore("2026-11-21", target, client=r2) == 2
    assert (target / "raw" / "wikipedia_stadiums" / "England.html").read_bytes() == b"good"
    assert (target / "raw" / "football_data_org" / "PL__teams.json").read_bytes() == b"teams"
    archive.restore("2026-11-23", target, client=r2)
    assert (target / "raw" / "wikipedia_stadiums" / "England.html").read_bytes() == b"broken"


def test_restore_refuses_the_live_data_folder(r2):
    with pytest.raises(ValueError):
        archive.restore("2026-11-21", archive.DATA_DIR, client=r2)


def test_save_raw_archives_and_the_manifest_records_it(r2, tmp_path, monkeypatch):
    data = tmp_path / "data"
    monkeypatch.setattr(common, "DATA_DIR", data)
    monkeypatch.setattr(common, "RAW_DIR", data / "raw")
    monkeypatch.setattr(common, "MANIFEST_PATH", data / "raw" / "manifest.csv")
    monkeypatch.setattr(archive, "get_client", lambda cfg: r2)
    # a manifest from before this change, without the two new columns
    (data / "raw").mkdir(parents=True)
    (data / "raw" / "manifest.csv").write_text("extracted_at_utc,source,url,file,records\n"
                                               "2026-11-09T12:00:00+00:00,x,http://x,data/raw/x/a.csv,1\n")

    path = common.save_raw("wikipedia_stadiums", "England.html", b"<html>")
    common.log_manifest("wikipedia_stadiums", "https://en.wikipedia.org/wiki/x", path, 153)

    rows = list(csv.DictReader((data / "raw" / "manifest.csv").open()))
    assert list(rows[0]) == common.MANIFEST_COLUMNS
    assert rows[0]["archive_key"] == ""  # the old line, upgraded
    assert rows[1]["sha256"] == archive.sha256(b"<html>")
    assert rows[1]["archive_key"] in r2.objects


def test_publish_then_fetch_gives_the_dashboard_the_same_warehouse(r2, tmp_path):
    warehouse = tmp_path / "warehouse.duckdb"
    warehouse.write_bytes(b"warehouse v1")
    logs = tmp_path / "logs"
    logs.mkdir()
    (logs / "pipeline_2026-11-24.log").write_text("pipeline 20261124-060001 started")
    assert archive.publish(warehouse, logs, client=r2, tag="123")
    assert set(r2.objects) == {"warehouse/warehouse.duckdb", "logs/123__pipeline_2026-11-24.log"}

    remote = tmp_path / "remote"
    etag = archive.fetch(remote, client=r2)
    assert (remote / "warehouse.duckdb").read_bytes() == b"warehouse v1"
    assert (remote / "logs" / "123__pipeline_2026-11-24.log").exists()
    # nothing new published: the copy is kept; a new run's warehouse replaces it
    assert archive.fetch(remote, client=r2, known_etag=etag) == etag
    warehouse.write_bytes(b"warehouse v2")
    archive.publish(warehouse, logs, client=r2, tag="124")
    archive.fetch(remote, client=r2, known_etag=etag)
    assert (remote / "warehouse.duckdb").read_bytes() == b"warehouse v2"


def test_publish_does_nothing_without_r2(tmp_path, monkeypatch):
    for name in archive.SETTINGS:
        monkeypatch.delenv(name, raising=False)
    assert archive.publish(tmp_path / "missing.duckdb", tmp_path) is False
