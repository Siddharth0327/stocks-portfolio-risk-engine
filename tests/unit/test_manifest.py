import pytest

from risk_engine.storage.manifest import (atomic_write_bytes, build_manifest, data_version_id,
                                          verify_manifest, write_manifest)


def test_manifest_roundtrip_and_tamper_detection(tmp_path):
    a, b = tmp_path / "a.parquet", tmp_path / "sub" / "b.parquet"
    atomic_write_bytes(a, b"aaa")
    atomic_write_bytes(b, b"bbb")
    m = build_manifest(tmp_path, [b, a], {"k": 1})
    assert [e["path"] for e in m["files"]] == ["a.parquet", "sub/b.parquet"]
    assert verify_manifest(tmp_path, m) == []
    a.write_bytes(b"changed")
    assert verify_manifest(tmp_path, m) == ["checksum mismatch: a.parquet"]
    b.unlink()
    assert "missing: sub/b.parquet" in verify_manifest(tmp_path, m)


def test_manifest_is_write_once_and_content_addressed(tmp_path):
    f = tmp_path / "f"
    atomic_write_bytes(f, b"x")
    m = build_manifest(tmp_path, [f])
    write_manifest(tmp_path / "m1.json", m)
    with pytest.raises(FileExistsError):
        write_manifest(tmp_path / "m1.json", m)
    assert data_version_id(m) == data_version_id(build_manifest(tmp_path, [f], {"other": "meta"}))


def test_atomic_write_leaves_no_temp(tmp_path):
    atomic_write_bytes(tmp_path / "x", b"1")
    assert [p.name for p in tmp_path.iterdir()] == ["x"]
