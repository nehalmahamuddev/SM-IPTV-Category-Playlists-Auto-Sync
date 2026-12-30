import os
import sys
import time
from datetime import datetime, timezone

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "scripts"))

import upload_to_r2 as r2


class FakeS3:
    def __init__(self, remote_objects=None):
        self.uploaded = []
        self.deleted = []
        self.remote_objects = remote_objects or []
        self.list_calls = []

    def upload_file(self, local_path, bucket, key, ExtraArgs=None):
        self.uploaded.append(
            {
                "local_path": local_path,
                "bucket": bucket,
                "key": key,
                "content_type": (ExtraArgs or {}).get("ContentType"),
            }
        )

    def list_objects_v2(self, Bucket, Prefix="", ContinuationToken=None):
        self.list_calls.append({"Bucket": Bucket, "Prefix": Prefix})
        items = [
            obj for obj in self.remote_objects if obj["Key"].startswith(Prefix)
        ]
        # Simulate pagination with 2 objects per page
        page_size = 2
        start = int(ContinuationToken or 0)
        page = items[start:start + page_size]
        truncated = start + page_size < len(items)
        resp = {"Contents": page, "IsTruncated": truncated}
        if truncated:
            resp["NextContinuationToken"] = str(start + page_size)
        return resp

    def delete_objects(self, Bucket, Delete):
        keys = [obj["Key"] for obj in Delete.get("Objects", [])]
        self.deleted.extend(keys)
        deleted_keys = {obj["Key"] for obj in Delete.get("Objects", [])}
        self.remote_objects = [
            obj for obj in self.remote_objects if obj["Key"] not in deleted_keys
        ]
        return {"Deleted": [{"Key": key} for key in keys]}


class FakeBoto3:
    def __init__(self, s3):
        self.s3 = s3
        self.client_kwargs = None

    def client(self, service_name, **kwargs):
        self.client_kwargs = {"service_name": service_name, **kwargs}
        return self.s3


def test_get_content_type():
    assert r2.get_content_type("playlists/toffee.m3u") == "application/vnd.apple.mpegurl"
    assert r2.get_content_type("playlists/sm_latest/all.m3u8") == "application/vnd.apple.mpegurl"
    assert r2.get_content_type("output/toffee.json") == "application/json"
    assert r2.get_content_type("output/README.md") == "text/markdown"
    assert r2.get_content_type("playlists/file.txt") == "application/octet-stream"


def test_collect_local_files_uses_forward_slash_keys(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    (tmp_path / "playlists" / "sm_latest").mkdir(parents=True)
    (tmp_path / "output").mkdir()
    (tmp_path / "playlists" / "toffee.m3u").write_text("m3u", encoding="utf-8")
    (tmp_path / "playlists" / "sm_latest" / "bangla.m3u").write_text("m3u", encoding="utf-8")
    (tmp_path / "output" / "toffee.json").write_text("{}", encoding="utf-8")
    (tmp_path / "unrelated.txt").write_text("ignore", encoding="utf-8")

    local_files = r2.collect_local_files(["playlists", "output"])

    assert sorted(local_files.keys()) == [
        "output/toffee.json",
        "playlists/sm_latest/bangla.m3u",
        "playlists/toffee.m3u",
    ]
    assert all("\\" not in key for key in local_files)


def test_prune_stale_objects_deletes_only_old_missing_keys():
    now_ts = time.time()
    old = datetime.fromtimestamp(now_ts - 86400, tz=timezone.utc)
    recent = datetime.fromtimestamp(now_ts - 60, tz=timezone.utc)
    fake_s3 = FakeS3(
        [
            {"Key": "playlists/toffee.m3u", "LastModified": old},
            {"Key": "playlists/old_category.m3u", "LastModified": old},
            {"Key": "playlists/sm_latest/m_iptv.m3u", "LastModified": old},
            {"Key": "output/just_created.m3u", "LastModified": recent},
            {"Key": "other/keep.m3u", "LastModified": old},
        ]
    )
    local_keys = {"playlists/toffee.m3u", "output/toffee.json"}

    deleted = r2.prune_stale_objects(
        fake_s3,
        "sm-iptv-playlists",
        local_keys,
        prefixes=["playlists/", "output/"],
        min_age_seconds=3600,
        now_ts=now_ts,
    )

    assert sorted(deleted) == [
        "playlists/old_category.m3u",
        "playlists/sm_latest/m_iptv.m3u",
    ]
    assert sorted(fake_s3.deleted) == sorted(deleted)
    # "playlists/old_category.m3u" was on page 2, verifying pagination works
    assert "other/keep.m3u" not in fake_s3.deleted
    # recently created missing object is kept to avoid concurrent-run races
    assert "output/just_created.m3u" not in fake_s3.deleted


def test_upload_to_r2_uploads_and_prunes(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    (tmp_path / "playlists").mkdir()
    (tmp_path / "output").mkdir()
    (tmp_path / "playlists" / "toffee.m3u").write_text("#EXTM3U", encoding="utf-8")
    (tmp_path / "output" / "toffee.json").write_text("{}", encoding="utf-8")

    old = datetime.fromtimestamp(time.time() - 86400, tz=timezone.utc)
    fake_s3 = FakeS3(
        [
            {"Key": "playlists/toffee.m3u", "LastModified": old},
            {"Key": "playlists/sm_latest/m_iptv.m3u", "LastModified": old},
        ]
    )
    fake_boto3 = FakeBoto3(fake_s3)

    monkeypatch.setenv("R2_ACCOUNT_ID", "acc123")
    monkeypatch.setenv("R2_ACCESS_KEY_ID", "key123")
    monkeypatch.setenv("R2_SECRET_ACCESS_KEY", "secret123")
    monkeypatch.setenv("R2_BUCKET_NAME", "")
    monkeypatch.setattr(r2, "boto3", fake_boto3)

    r2.upload_to_r2()

    assert fake_boto3.client_kwargs["service_name"] == "s3"
    assert fake_boto3.client_kwargs["endpoint_url"] == "https://acc123.r2.cloudflarestorage.com"
    # empty R2_BUCKET_NAME falls back to defaults
    assert {u["bucket"] for u in fake_s3.uploaded} == {"sm-iptv-playlists"}
    assert sorted(u["key"] for u in fake_s3.uploaded) == [
        "output/toffee.json",
        "playlists/toffee.m3u",
    ]
    assert fake_s3.deleted == ["playlists/sm_latest/m_iptv.m3u"]


def test_upload_to_r2_skips_without_credentials(monkeypatch):
    for var in ("R2_ACCOUNT_ID", "R2_ACCESS_KEY_ID", "R2_SECRET_ACCESS_KEY"):
        monkeypatch.delenv(var, raising=False)

    class BoomBoto3:
        def client(self, *args, **kwargs):
            raise AssertionError("client should not be created without credentials")

    monkeypatch.setattr(r2, "boto3", BoomBoto3())
    r2.upload_to_r2()  # Should simply print and return without raising
