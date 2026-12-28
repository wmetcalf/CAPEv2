import hashlib

import pytest

from modules.processing import argon_http_contract as adapter


@pytest.mark.parametrize("method,status", [("HEAD", 200), ("GET", 304)])
def test_bodyless_representation_length(method, status, tmp_path):
    r = {"method": method, "status": status, "uri": "/", "host": "example.org",
         "request": f"{method} / HTTP/1.1", "response": f"HTTP/1.1 {status} OK\r\nContent-Length: 123"}
    assert adapter.exchange(r, tmp_path, "http_ex")["response"]["content"]["size"] == 0
    r["host"] = "example.org?query"
    with pytest.raises(ValueError):
        adapter.exchange(r, tmp_path, "http_ex")


def test_trusted_storage_only(tmp_path, monkeypatch):
    from lib.cuckoo.common import utils

    data = b"payload"
    digest = hashlib.sha256(data).hexdigest()
    master = tmp_path / "master"
    master.write_bytes(data)
    record = {"req": {"sha256": digest, "path": "/ignored"}}
    link = tmp_path / digest
    link.symlink_to(master)
    monkeypatch.setattr(utils, "get_files_storage_path", lambda _: str(master), raising=False)
    assert adapter.body(record, tmp_path, "req", [])["size"] == len(data)
    master.write_bytes(b"invalid")
    with pytest.raises(ValueError):
        adapter.body(record, tmp_path, "req", [])
    link.unlink()
    link.symlink_to(tmp_path / "other")
    with pytest.raises(ValueError):
        adapter.body(record, tmp_path, "req", [])


def test_missing_network():
    assert adapter.ArgonHTTPContract({}).run()["complete"] is False


def test_missing_http2_redirect_body(tmp_path):
    r = {"request": "POST / HTTP/2", "method": "POST", "status": 302, "uri": "/", "host": "example.org"}
    with pytest.raises(ValueError, match="unknown request body size"):
        adapter.exchange(r, tmp_path, "https_ex")


def test_absolute_authority_and_header_bounds(tmp_path):
    record = {"request": "GET /marker HTTP/1.1", "host": "a?", "uri": "http://a?/marker", "method": "GET"}
    with pytest.raises(ValueError, match="invalid authority"):
        adapter.exchange(record, tmp_path, "http")
    with pytest.raises(ValueError):
        adapter.headers("GET / HTTP/1.1" + "\r\na:" * 4097)


@pytest.mark.parametrize("status", [204, 205])
def test_contradictory_length_on_empty_response(status, tmp_path):
    with pytest.raises(ValueError):
        adapter.body({"status": status, "method": "GET"}, tmp_path, "resp", [{"name": "Content-Length", "value": "12"}])
