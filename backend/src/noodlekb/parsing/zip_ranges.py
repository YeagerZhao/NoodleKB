"""Give the standard ZIP reader bounded, seekable access to a remote object."""

import io
import re


class RangeUnsupported(Exception):
    """The server cannot provide ranges from a verifiably consistent object."""


class ZipRangeReader(io.RawIOBase):
    def __init__(self, request, *, limit, object_limit, protocol_error, network_error, limit_error):
        super().__init__()
        self._request = request
        self._limit = limit
        self._object_limit = object_limit
        self._protocol_error = protocol_error
        self._network_error = network_error
        self._limit_error = limit_error
        self._position = self._total = self._start = 0
        self._etag = None
        self._requests = self._bytes = 0
        self._window = b""
        self._fetch(None, 65536)

    def _fetch(self, start, end):
        if self._requests >= 16:
            raise self._limit_error()
        self._requests += 1
        range_header = f"bytes=-{end}" if start is None else f"bytes={start}-{end}"
        headers = {"Range": range_header, "Accept-Encoding": "identity"}
        if self._etag is not None:
            headers["If-Match"] = self._etag
        expected = 0

        def validate(response):
            nonlocal expected
            if response.status == 200 and self._etag is None:
                raise RangeUnsupported()
            if response.status in {200, 412, 416}:
                raise self._network_error()
            if response.status != 206 or response.getheader("Content-Encoding", "identity").lower() != "identity":
                raise self._protocol_error()
            tag = response.getheader("ETag", "")
            if not re.fullmatch(r'"[\x21\x23-\x7e]+"', tag):
                if self._etag is None:
                    raise RangeUnsupported()
                raise self._network_error()
            match = re.fullmatch(r"bytes (\d{1,20})-(\d{1,20})/(\d{1,20})", response.getheader("Content-Range", ""))
            if not match:
                raise self._protocol_error()
            first, last, total = map(int, match.groups())
            if total > self._object_limit:
                raise self._limit_error()
            if self._etag is not None and (tag != self._etag or total != self._total):
                raise self._network_error()
            target = (max(0, total - end), total - 1) if start is None else (start, end)
            if not 0 <= first <= last < total or (first, last) != target:
                raise self._protocol_error()
            expected = last - first + 1
            if self._bytes + expected > self._limit:
                raise self._limit_error()
            self._etag, self._total, self._start = tag, total, first
            return expected

        body = self._request(headers, validate)
        if len(body) != expected:
            raise self._network_error()
        self._bytes += len(body)
        self._window = body

    def prefetch_small(self, threshold):
        """Avoid spending the request budget on ZIP headers in a small pinned result."""
        if self._start and self._total <= min(threshold, self._limit - self._bytes):
            self._fetch(0, self._total - 1)

    def readable(self):
        return True

    def seekable(self):
        return True

    def tell(self):
        return self._position

    def seek(self, offset, whence=io.SEEK_SET):
        position = {io.SEEK_SET: 0, io.SEEK_CUR: self._position, io.SEEK_END: self._total}[whence] + offset
        if position < 0:
            raise OSError("negative archive offset")
        self._position = position
        return position

    def read(self, size=-1):
        start = self._position
        stop = self._total if size < 0 else min(self._total, start + size)
        if start >= stop:
            return b""
        if not self._start <= start <= stop <= self._start + len(self._window):
            self._fetch(start, stop - 1)
        self._position = stop
        return self._window[start - self._start:stop - self._start]
