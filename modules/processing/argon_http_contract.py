"""Optional post-network matcher. Never joins records by URL or opens report paths."""
import base64
import hashlib
import json
import os
import re
import stat
import subprocess
from urllib.parse import urlsplit

from lib.cuckoo.common.abstracts import Processing

LIMIT = 8 * 1024 * 1024


def headers(raw):
    if isinstance(raw, bytes):
        raw = raw.decode("ascii")
    if len(raw) > 256 * 1024:
        raise ValueError("oversize headers")
    lines = raw.split("\r\n\r\n", 1)[0].split("\r\n")
    if len(lines) > 4097 or not lines[0]:
        raise ValueError("missing header block")
    values = []
    for line in lines[1:]:
        if not line:
            continue
        name, sep, value = line.partition(":")
        if not sep or not name or name != name.strip():
            raise ValueError("invalid header")
        values.append({"name": name, "value": value.strip(" \t")})
    return values


def body(record, directory, side, fields):
    declared = [h["value"] for h in fields if h["name"].lower() == "content-length"]
    if any(not re.fullmatch(r"[0-9]+", value) for value in declared):
        raise ValueError("invalid body length")
    lengths = [int(value) for value in declared]
    if side == "resp" and record["status"] in (204, 205) and any(lengths):
        raise ValueError("nonzero length on no-content response")
    bodyless = side == "resp" and (record["status"] in (204, 205, 304) or record["method"] == "HEAD")
    if len(lengths) > 1 or any(h["name"].lower() == "transfer-encoding" for h in fields):
        raise ValueError("ambiguous or unsupported framing")
    item = record.get(side)
    if item:
        digest = item["sha256"]
        if not re.fullmatch("[a-f0-9]{64}", digest):
            raise ValueError("invalid artifact key")
        # Derive the filename inside the job directory. Ignore report-supplied paths.
        path = os.path.join(directory, digest)
        if os.path.islink(path):
            from lib.cuckoo.common import utils

            resolve = getattr(utils, "get_files_storage_path", None)
            if not resolve:
                raise ValueError("unknown storage layout")
            master = resolve(digest)
            if os.readlink(path) != master:
                raise ValueError("unexpected artifact link")
            path = master
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd, "rb") as source:
            if not stat.S_ISREG(os.fstat(source.fileno()).st_mode):
                raise ValueError("not a body file")
            data = source.read(LIMIT + 1)
        if len(data) > LIMIT or hashlib.sha256(data).hexdigest() != digest:
            raise ValueError("invalid body")
    elif side == "req" and "body" in record:
        data = record["body"].encode("ascii")
        if b"\\x" in data:
            raise ValueError("printable conversion")
    elif lengths == [0] or bodyless:
        data = b""
    elif side == "req" and not lengths:
        raw = record.get("request") or record.get("data")
        if isinstance(raw, bytes):
            raw = raw.decode("ascii")
        # HTTP/2 DATA frames need no Content-Length. Redirects can omit the artifact.
        if not raw.splitlines()[0].rstrip().endswith((" HTTP/1.0", " HTTP/1.1")):
            raise ValueError("unknown request body size")
        data = b""
    else:
        raise ValueError("body unavailable")
    if (bodyless and data) or (not bodyless and lengths and lengths != [len(data)]):
        raise ValueError("body length mismatch")
    return {"size": len(data), "encoding": "base64", "text": base64.b64encode(data).decode()}


ERRORS = (KeyError, ValueError, OSError, TypeError, AttributeError, OverflowError)


def exchange(r, directory, source):
    if not isinstance(r["method"], str):
        raise ValueError("invalid method")
    req = headers(r.get("request") or r.get("data"))
    url = r["uri"]
    host = r.get("host")
    if host is not None or url.startswith("/"):
        if not isinstance(host, str) or not re.fullmatch(r"[a-zA-Z0-9._-]+(?::[0-9]+)?|\[[a-fA-F0-9:.]+\](?::[0-9]+)?", host):
            raise ValueError("invalid authority")
    if url.startswith("/"):
        url = ("https" if source == "https_ex" else "http") + "://" + host + url
        if urlsplit(url).netloc != host:
            raise ValueError("invalid target")
    data = body(r, directory, "req", req)
    row = {"request": {"method": r["method"], "url": url, "headers": req,
                       "bodySize": data["size"], "postData": data}}
    try:
        resp = headers(r["response"])
        if type(r["status"]) is not int:
            raise ValueError("invalid status")
        row["response"] = {"status": r["status"], "headers": resp,
                           "content": body(r, directory, "resp", resp)}
    except ERRORS:
        pass  # Retain request hits and let the matcher report incomplete coverage.
    return row


class ArgonHTTPContract(Processing):
    order = 3

    def run(self):
        self.key = "argon_http"
        network = self.results.get("network")
        if not isinstance(network, dict) or not any(key in network for key in ("http_ex", "https_ex", "http")):
            return {"complete": False, "error": "network evidence unavailable"}
        if any(not isinstance(network.get(key, []), list) for key in ("http_ex", "https_ex", "http")):
            return {"complete": False, "error": "invalid network evidence"}
        total = sum(len(network.get(key, [])) for key in ("http_ex", "https_ex", "http"))
        try:
            from argon_http import scan
        except ImportError:
            return {"complete": False, "error": "missing argon-http-client", "skipped": total}
        entries, origins = [], []
        # Reserve the wrapper and bound separators in the fixed HAR shape.
        complexity = 262144 - 4
        remaining = 24 * 1024 * 1024
        for source in ("http_ex", "https_ex", "http"):
            for index, record in enumerate(network.get(source) or []):
                if len(entries) >= 4096 or remaining <= 0:
                    break
                try:
                    entry = exchange(record, self.network_path, source)
                except ERRORS:
                    entry = {}
                cost = 32 + 3 * sum(len(phase["headers"]) for phase in entry.values())
                if cost > complexity:
                    break
                complexity -= cost
                remaining -= len(json.dumps(entry))
                if remaining < 0:
                    break
                entries.append(entry)
                origins.append((source, index))
        try:
            output = scan(self.options["binary"], self.options["policy"], {"log": {"entries": entries}})
        except (*ERRORS, subprocess.SubprocessError):
            return {"complete": False, "error": "matcher unavailable", "skipped": total}
        for result, (source, index) in zip(output["entries"], origins):
            result.update(source=source, source_index=index)
        output["skipped"] = total - len(entries)
        output["complete"] &= not output["skipped"]
        return output
