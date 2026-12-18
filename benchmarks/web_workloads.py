"""Naxus-only sustained DB and streaming checks. Uses the private test cluster."""
import argparse
import asyncio
import contextlib
import runpy
import statistics
import subprocess
import time

from http_languages import ROOT, sample

cluster = runpy.run_path(str(ROOT/'scripts/test-web-pg.py'))['cluster']


@contextlib.contextmanager
def launch(app, env=None):
    server = subprocess.Popen([ROOT/'out/web'/app], env=env)
    try:
        yield server
    finally:
        if server.poll() is None:
            server.terminate()
            try:
                assert server.wait(timeout=5) == 0
            except subprocess.TimeoutExpired:
                server.kill()
                server.wait()
                raise


async def measure(server, mode, clients, seconds):
    replies = []
    start = asyncio.Event()
    ready = asyncio.Queue()
    port = 19084 if mode in ('sse', 'ws') else 19085

    async def client():
        for _ in range(150):
            try:
                read, write = await asyncio.open_connection('127.0.0.1', port)
                break
            except ConnectionRefusedError:
                assert server.poll() is None
                await asyncio.sleep(.02)
        else:
            raise RuntimeError('startup timeout')
        try:
            if mode in ('sse', 'ws'):
                if mode == 'ws':
                    write.write(b'GET /feed/echo HTTP/1.1\r\nHost: localhost\r\nConnection: Upgrade\r\n'
                                b'Upgrade: websocket\r\nSec-WebSocket-Version: 13\r\n'
                                b'Sec-WebSocket-Key: dGhlIHNhbXBsZSBub25jZQ==\r\n\r\n')
                    assert (await read.readuntil(b'\r\n\r\n')).startswith(b'HTTP/1.1 101 ')
                else:
                    write.write(b'GET /feed/events HTTP/1.1\r\nHost: localhost\r\n\r\n')
                    assert (await read.readuntil(b'\r\n\r\n')).startswith(b'HTTP/1.1 200 ')
                    assert await read.readuntil(b'\n\n') == b'data: connected\n\n'
            ready.put_nowait(None)
            await start.wait()
            count = 0
            while count < 10 if mode == 'sse' else time.monotonic() < end:
                t = time.monotonic()
                if mode == 'sse':
                    assert await read.readuntil(b'\n\n') == b'data: tick\n\n'
                elif mode == 'ws':
                    write.write(b'\x81\x82abcd\x0e\x09')
                    assert await read.readexactly(4) == b'\x81\x02ok'
                else:
                    write.write(b'GET /db/probe HTTP/1.1\r\nHost: localhost\r\n\r\n' if mode == 'query' else
                                b'POST /db/pair HTTP/1.1\r\nHost: localhost\r\nContent-Length: 2\r\n\r\nok')
                    header = await read.readuntil(b'\r\n\r\n')
                    assert header.startswith(b'HTTP/1.1 200 '), header
                    assert await read.readexactly(2) == b'ok'
                replies.append((time.monotonic()-t)*1000)
                count += 1
        finally:
            write.close()
            await write.wait_closed()

    tasks = [asyncio.create_task(client()) for _ in range(clients)]
    for _ in tasks:
        await asyncio.wait_for(ready.get(), 5)
    cpu, rss = sample(server.pid)
    begin = time.monotonic()
    end = begin + seconds
    start.set()
    await asyncio.wait_for(asyncio.gather(*tasks), seconds+8)
    elapsed = time.monotonic()-begin
    used, final = sample(server.pid)
    replies.sort()
    return [len(replies), len(replies)/elapsed, *(replies[len(replies)*p//100] for p in (50, 95, 99)),
            100*(used-cpu)/elapsed, max(rss, final)]


async def benchmark(server, name, n, runs):
    await measure(server, name, n, .3)
    rows = [await measure(server, name, n, 1) for _ in range(runs)]
    print(name, n, *[round(statistics.median(v), 3) for v in zip(*rows)], flush=True)


async def main(runs):
    print('load clients successes rate p50_ms p95_ms p99_ms cpu_pct rss_MiB')
    with launch('app') as server:
        for mode in ['sse', 'ws']:
            await benchmark(server, mode, 32, runs)
    with cluster() as (env, sql):
        sql('CREATE TABLE m24 (value text, pid int)')
        with launch('pg', env) as server:
            for mode in ['query', 'transaction']:
                await benchmark(server, mode, 8, runs)


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--runs', type=int, default=3)
    asyncio.run(main(parser.parse_args().runs))
