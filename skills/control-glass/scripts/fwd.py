#!/usr/bin/env python3
"""Minimal SOCKS5(auth) -> local HTTP CONNECT forwarder.

Chrome has no SOCKS5-auth on the command line; point it at
http://127.0.0.1:<localPort> and let this forward to the authed upstream.
Ported-down from bvmigrate LocalProxyForwarder (CONNECT path only, single
upstream, pure stdlib asyncio — no deps). Run it backgrounded while you spawn
your own Chrome to reproduce a flow that needs the profile's proxy.

Usage: python fwd.py <localPort> <socks5://user:pass@host:port>
Then : chrome --proxy-server=http://127.0.0.1:<localPort> ...
"""
import asyncio, struct, sys
from urllib.parse import urlparse

LOCAL = int(sys.argv[1])
UP = urlparse(sys.argv[2])
UH, UPORT, UU, UPW = UP.hostname, UP.port or 1080, UP.username, UP.password

async def socks5(th, tp):
    r, w = await asyncio.open_connection(UH, UPORT)
    w.write(b'\x05\x01\x02' if UU else b'\x05\x01\x00'); await w.drain()
    resp = await r.readexactly(2)
    if resp[1] == 0x02:
        u, p = (UU or '').encode(), (UPW or '').encode()
        w.write(b'\x01' + bytes([len(u)]) + u + bytes([len(p)]) + p); await w.drain()
        if (await r.readexactly(2))[1] != 0:
            raise RuntimeError('socks auth rejected')
    hb = th.encode()
    w.write(b'\x05\x01\x00\x03' + bytes([len(hb)]) + hb + struct.pack('!H', tp)); await w.drain()
    rep = await r.readexactly(4)
    if rep[1] != 0:
        raise RuntimeError(f'socks connect failed rep={rep[1]}')
    atyp = rep[3]
    await r.readexactly({1: 6, 4: 18}.get(atyp, 0) or ((await r.readexactly(1))[0] + 2))
    return r, w

async def pipe(a, b):
    try:
        while (d := await a.read(65536)):
            b.write(d); await b.drain()
    except Exception:
        pass
    finally:
        try: b.close()
        except Exception: pass

async def handle(cr, cw):
    try:
        line = (await asyncio.wait_for(cr.readline(), 30)).decode('latin1').strip()
        if not line.upper().startswith('CONNECT '):
            cw.write(b'HTTP/1.1 405 only CONNECT\r\n\r\n'); await cw.drain(); cw.close(); return
        hp = line.split()[1]
        while (await asyncio.wait_for(cr.readline(), 10)) not in (b'\r\n', b'\n', b''):
            pass
        th, tp = hp.rsplit(':', 1) if ':' in hp else (hp, '443')
        ur, uw = await asyncio.wait_for(socks5(th, int(tp)), 30)
        cw.write(b'HTTP/1.1 200 Connection Established\r\n\r\n'); await cw.drain()
        await asyncio.gather(pipe(cr, uw), pipe(ur, cw))
    except Exception as e:
        try:
            cw.write(b'HTTP/1.1 502 ' + str(e).encode('latin1')[:80] + b'\r\n\r\n'); await cw.drain(); cw.close()
        except Exception:
            pass

async def main():
    srv = await asyncio.start_server(handle, '127.0.0.1', LOCAL)
    print(f'[fwd] 127.0.0.1:{LOCAL} -> {UH}:{UPORT} (auth={bool(UU)})', flush=True)
    async with srv:
        await srv.serve_forever()

asyncio.run(main())
