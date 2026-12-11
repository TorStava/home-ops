"""Forward local WebSocket requests to Browserless with an authorization header."""
import asyncio
import os

TOKEN = os.environ["BROWSERLESS_TOKEN"]
if not TOKEN or any(c.isspace() or ord(c) < 33 or ord(c) > 126 for c in TOKEN):
    raise SystemExit("Invalid Browserless token")


async def copy(reader, writer):
    while data := await reader.read(65536):
        writer.write(data)
        await writer.drain()


async def handle(reader, writer):
    upstream = None
    try:
        request = await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), 10)
        lines = request[:-4].split(b"\r\n")
        method, path, version = lines[0].split(b" ")
        if method != b"GET" or not path.startswith(b"/chromium") or version != b"HTTP/1.1":
            raise ValueError("Unsupported request")
        headers = [line for line in lines[1:] if line.split(b":", 1)[0].lower() != b"authorization"]
        upstream_reader, upstream = await asyncio.open_connection("browserless", 80)
        upstream.write(b"\r\n".join([lines[0], *headers, b"Authorization: Bearer " + TOKEN.encode(), b"", b""]))
        await upstream.drain()
        tasks = [asyncio.create_task(copy(reader, upstream)), asyncio.create_task(copy(upstream_reader, writer))]
        done, pending = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
        for task in pending:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
    except (ValueError, OSError, asyncio.TimeoutError, asyncio.IncompleteReadError, asyncio.LimitOverrunError):
        pass
    finally:
        if upstream:
            upstream.close()
        writer.close()


async def main():
    server = await asyncio.start_server(handle, "127.0.0.1", 3001, limit=16384)
    async with server:
        await server.serve_forever()


asyncio.run(main())
