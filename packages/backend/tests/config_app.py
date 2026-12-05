"""An app whose registry is a real `hestia.yml` (config edits, control routes).

`file_client(tmp_path, text, upstream?, **settings)` writes `text` to
`tmp_path/hestia.yml`, builds the app from it (like `hestia serve`) and yields
(client, app); the client reaches both listeners, as `make_client`'s does.
"""

import asyncio
import contextlib
from pathlib import Path

import httpx
import yaml

from hestia.core.config import Settings
from hestia.main import create_app

from conftest import API_KEY, SplitTransport
from fake_upstream import FakeUpstream, Stream


def services_yaml(services: dict, header: str = "# Hestia test config\n") -> str:
    return header + yaml.safe_dump({"services": services}, sort_keys=False)


@contextlib.asynccontextmanager
async def file_client(
    tmp_path: Path, text: str, up: FakeUpstream | None = None, **settings
):
    (tmp_path / "hestia.yml").write_text(text)
    settings.setdefault("api_key", API_KEY)
    app = create_app(Settings(home=tmp_path, **settings), None, up or FakeUpstream())
    async with app.router.lifespan_context(app):
        async with httpx.AsyncClient(
            transport=SplitTransport(app), base_url="http://hestia.test"
        ) as c:
            yield c, app


def gated_upstream() -> tuple[FakeUpstream, asyncio.Event]:
    """Upstream whose responses stream until the returned event is set: a
    proxied request holds its lease until then."""
    gate = asyncio.Event()

    async def body():
        yield b"first "
        await gate.wait()
        yield b"last"

    up = FakeUpstream(lambda r: httpx.Response(200, stream=Stream(body())))
    return up, gate


async def settle_boot(app) -> None:
    """Wait out boot reconciliation (an observation in progress counts as
    busy): every driver service decided, nothing running. Services here have
    a working `status`, so they never stay `unknown`."""
    rt = app.state.runtime

    def settled(i) -> bool:
        lc = i.lifecycle
        decided = lc.state != "unknown" or not lc.manages_lifecycle
        return decided and lc.current_operation is None

    for _ in range(500):
        if all(settled(i) for i in rt.instances.values()):
            return
        await asyncio.sleep(0.01)
    raise AssertionError("boot reconciliation never finished")


def jput(c: httpx.AsyncClient, url: str, body, revision: str | None, **kw):
    headers = {} if revision is None else {"If-Match": f'"{revision}"'}
    return c.put(url, json=body, headers=headers, **kw)


def jdelete(c: httpx.AsyncClient, url: str, revision: str | None):
    # JSON content type on every mutating request (the management guard).
    headers = {"Content-Type": "application/json"}
    if revision is not None:
        headers["If-Match"] = f'"{revision}"'
    return c.request("DELETE", url, headers=headers)


def jpost(c: httpx.AsyncClient, url: str, **kw):
    return c.post(url, json={}, **kw)
