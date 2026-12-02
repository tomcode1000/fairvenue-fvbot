"""Measure how the server treats signed READS whose expiry is computed from a
skewed local clock. Reads carry no nonce and place nothing, so this is safe
to run beside a live bot on the same key. Usage (Linux/WSL):

    python tools/clock_skew_probe.py KEY INSTALLATION CUSTODY_DB 0 45 85 120
"""
import asyncio
import sys
import time

from fairvenue_schema6 import AgentError, NativeTestnetClient, load_native_testnet_installation

REAL = time.time


async def probe(client, offset_s):
    time.time = lambda: REAL() + offset_s
    try:
        await client.account(with_context=False)
        return "accepted"
    except AgentError as e:
        return f"refused ({e.code})"
    finally:
        time.time = REAL


def main():
    key, inst, custody, *offsets = sys.argv[1:]
    installed = load_native_testnet_installation(
        inst, expected_sha256="ba25da81e3ebc9f6679a184993dbc4a64fd089684f54e174e8ad654b725232d4")
    client = NativeTestnetClient.from_credentials(
        key, policy=installed.policy, approved_api_url=installed.api_url,
        custody_path=custody, initialize=False)
    async def run_all():  # one event loop: the client is bound to the first loop it sees
        for off in offsets:
            res = await probe(client, float(off))
            print(f"local clock {float(off):+6.0f}s -> read expiry {float(off) + 30:+5.0f}s ahead: {res}")
            await asyncio.sleep(1)

    try:
        asyncio.run(run_all())
    finally:
        client.close()


if __name__ == "__main__":
    main()
