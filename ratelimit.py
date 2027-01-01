"""Simple rate limits: at most N requests per time window for one person or one address.

Counts live in the memory of one server process. On a host that runs several copies of the app
(Vercel does) each copy counts on its own, so a determined attacker gets a few times the limit;
that is still enough to stop scripts hammering sign-up, the AI assistant or link downloads. A
shared limit needs the host's firewall (see docs/SECURITY-REVIEW.md).
"""
import os
import threading
import time

from flask import jsonify, request

MAX_KEYS = 50_000                       # forget the oldest entries past this, so memory stays small


class Limiter:
    def __init__(self, clock=time.monotonic):
        self.clock, self.hits, self.lock = clock, {}, threading.Lock()

    def allow(self, bucket, key, limit, seconds):
        """Records one request; False when `key` already made `limit` requests in the last `seconds`."""
        now = self.clock()
        name = (bucket, key)
        with self.lock:
            recent = [t for t in self.hits.get(name, ()) if t > now - seconds]
            if len(recent) >= limit:
                self.hits[name] = recent
                return False
            recent.append(now)
            self.hits[name] = recent
            if len(self.hits) > MAX_KEYS:
                for old in list(self.hits)[:len(self.hits) - MAX_KEYS]:
                    del self.hits[old]
            return True

    def reset(self):
        with self.lock:
            self.hits.clear()


def client_address():
    """The visitor's address. Vercel puts the real one in X-Real-IP; elsewhere headers can be faked."""
    if os.environ.get("VERCEL"):
        return request.headers.get("X-Real-IP") or request.remote_addr or "?"
    return request.remote_addr or "?"


def too_many(message="Too many requests. Please wait a minute and try again."):
    resp = jsonify({"error": message})
    resp.status_code = 429
    return resp
