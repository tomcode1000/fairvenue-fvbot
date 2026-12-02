"""Record public FairVenue native_market snapshots (no key needed).

Usage: python tools/sample_market.py OUT.jsonl SECONDS INTERVAL
"""
import json, ssl, sys, time, urllib.request

try:
    import certifi
    CTX = ssl.create_default_context(cafile=certifi.where())
except ImportError:
    CTX = ssl.create_default_context()

URL = "https://app.fairvenue.xyz/api/v1/info"


def fetch():
    req = urllib.request.Request(URL, data=b'{"type":"native_market"}',
                                 headers={"content-type": "application/json"})
    with urllib.request.urlopen(req, timeout=15, context=CTX) as r:
        return json.load(r)


def main(out, seconds, interval):
    end = time.time() + seconds
    with open(out, "a", encoding="utf-8") as f:
        while time.time() < end:
            t = time.time()
            try:
                m = fetch()
                row = {"t": t, "mark": m["mark_price"], "mark_ms": m["mark_observed_at_ms"],
                       "proto_ms": m["protocol_time_ms"], "bids": m["bids"], "asks": m["asks"],
                       "batch": m["batch"], "admission": m["admission"],
                       "trades": m["trades"][:20],
                       "n_trades": len(m["trades"])}
            except Exception as e:  # keep sampling through transient errors
                row = {"t": t, "error": repr(e)}
            f.write(json.dumps(row) + "\n"); f.flush()
            time.sleep(max(0, interval - (time.time() - t)))


if __name__ == "__main__":
    main(sys.argv[1], float(sys.argv[2]), float(sys.argv[3]))
