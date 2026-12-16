"""Send open or close, optionally STOP after a delay, and log the stick's replies.

THIS MOVES THE REAL DOOR. Run it only on site, with the door and the way
clear and the remote control in hand.

Put this file in the ha-maveo folder (next to cli.py) and run, for example:

    python door_timing.py <device_id> open --stop-after 1.5
    python door_timing.py <device_id> open            # full opening, no STOP
    python door_timing.py <device_id> close           # back to closed

Everything goes through one MQTT session, so the delay before STOP is
exact (no login in between). Each packet is printed with the time since
the first command.
"""

import argparse
import asyncio
import time

from cli import _login
from maveo import MaveoIoTClient, Region, get_config

ACTIONS = {"open": {"AtoS_g": 1}, "close": {"AtoS_g": 2}}
STOP = {"AtoS_g": 0}


async def door_status(iot) -> int | None:
    """Ask for the door status and wait for the packet that carries it."""
    await iot.send({"AtoS_s": 0})
    end = time.monotonic() + 5
    while (left := end - time.monotonic()) > 0:
        pkt = await iot.receive(timeout=left)
        if pkt and "StoA_s" in (pkt.get("json") or {}):
            return pkt["json"]["StoA_s"]
    return None


async def run(device_id: str, action: str, stop_after: float | None, listen: float):
    config = get_config(Region.EU)
    auth = _login(config)
    async with MaveoIoTClient(auth, config, device_id) as iot:
        await iot.subscribe()
        print(f"door before: {await door_status(iot)}")

        t0 = time.monotonic()
        await iot.send(ACTIONS[action])
        print(f"  0.0 s  >> {ACTIONS[action]}")
        stop_at = t0 + stop_after if stop_after is not None else None
        end = t0 + listen
        while (now := time.monotonic()) < end:
            if stop_at is not None and now >= stop_at:
                await iot.send(STOP)
                print(f"{now - t0:5.1f} s  >> {STOP}")
                stop_at = None
                continue
            wait = min(end, stop_at or end) - now
            pkt = await iot.receive(timeout=max(wait, 0.05))
            if pkt and "json" in pkt:
                print(f"{time.monotonic() - t0:5.1f} s  << {pkt['json']}")

        print(f"door after: {await door_status(iot)}")


def main():
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("device_id")
    p.add_argument("action", choices=list(ACTIONS))
    p.add_argument("--stop-after", type=float, default=None, metavar="SECS",
                   help="send STOP this many seconds after the command")
    p.add_argument("--listen", type=float, default=40.0, metavar="SECS",
                   help="how long to log replies (default 40)")
    args = p.parse_args()
    print("This moves the real door. Door and way clear? Ctrl+C to cancel.")
    time.sleep(3)
    asyncio.run(run(args.device_id, args.action, args.stop_after, args.listen))


if __name__ == "__main__":
    main()
