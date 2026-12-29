"""Services that can run on several nodes (D40)."""

import asyncio
import json

import httpx
import pytest

from hestia.services import service_nodes
from hestia.services.instance_set import ServiceBusyError
from hestia.services.registry import Registry, RegistryError, fill_in
from hestia.services.service_arguments import Choice
from hestia.services.state_store import StateStore

from command_service import wait_for
from fake_upstream import FakeUpstream

NAV = {"Accept": "text/html", "Sec-Fetch-Mode": "navigate"}
PICK = {"Origin": "http://hestia.test", "Sec-Fetch-Site": "same-origin"}


class Cluster:
    """One service whose nodes are files: `<node>.up` while it runs there. A
    node with a `<node>.down` file can't be asked (its commands exit 255), and
    starting on one with `<node>.broken` fails."""

    def __init__(self, tmp_path):
        self.dir = tmp_path / "cluster"
        self.dir.mkdir()
        self.log = self.dir / "log"

    def service(self, **over) -> dict:
        def sh(script):
            guard = f'cd "{self.dir}"; [ -e "$1.down" ] && exit 255; '
            return ["sh", "-c", guard + script, "sh", "{node}"]

        return {
            "upstream": "http://cmd.test",
            "driver": "command",
            "readiness": "command",
            "nodes": ["a", "b", "c"],
            "start": sh(
                'echo "start $1" >> log; [ -e "$1.broken" ] && exit 7; touch "$1.up"'
            ),
            "stop": sh('echo "stop $1" >> log; rm -f "$1.up"'),
            "status": sh('test -e "$1.up"'),
            "logs": ["echo", "log of {node}"],
            "stopped_exit_codes": [1],
            "start_timeout_s": 5,
            "stop_confirm_s": 1,
            "command_timeout_s": 5,
            **over,
        }

    def set(self, name: str) -> None:
        (self.dir / name).touch()

    def clear(self, name: str) -> None:
        (self.dir / name).unlink()

    @property
    def up(self) -> list[str]:
        return sorted(p.stem for p in self.dir.glob("*.up"))

    @property
    def ran(self) -> list[str]:
        return self.log.read_text().splitlines() if self.log.exists() else []


@pytest.fixture
def cluster(tmp_path):
    return Cluster(tmp_path)


@pytest.fixture
def web(tmp_path):
    d = tmp_path / "web" / "_hestia"
    d.mkdir(parents=True)
    (d / "wake.html").write_text('<meta name="hestia-service" content="" />')
    return d.parent


def app_upstream():
    return FakeUpstream(lambda r: httpx.Response(200, text="the app"))


def config(cluster, **over):
    return {"services": {"cmd": cluster.service(**over)}}


async def settled(app):
    inst = app.state.runtime.instance("cmd")
    await inst.lifecycle.reconcile()
    return inst


async def put_node(c, node):
    return await c.put("/api/v1/services/cmd/node", json={"node": node})


# --- definition ---


def test_the_placeholder_is_filled_in_only_with_nodes():
    assert fill_in(["ssh", "{node}", "run {node}"], {"node": "a"}) == [
        "ssh",
        "a",
        "run a",
    ]
    assert fill_in(["awk", "{node}"], {}) == ["awk", "{node}"]


@pytest.mark.parametrize(
    "over, message",
    [
        ({"nodes": ["-oProxyCommand=x"]}, "must be names"),
        ({"nodes": ["a b"]}, "must be names"),
        ({"nodes": ["a", "a"]}, "twice"),
        ({"nodes": [], "ask_node": True}, "ask_node needs nodes"),
        ({"ask_node": True, "wake_page": False}, "needs wake_page"),
        ({"status": ["true"]}, "status must contain {node}"),
        ({"status": None, "readiness": "tcp"}, "status must contain {node}"),
        ({"stop": ["true"]}, "stop must contain {node}"),
        (
            {"wake_on_lan": {"mac": "00:11:22:33:44:55", "wait_for": "a:22"}},
            "can't go with nodes",
        ),
    ],
)
def test_bad_definitions(cluster, over, message):
    with pytest.raises(RegistryError, match=message):
        Registry.from_dict(config(cluster, **over))


def test_nodes_need_the_command_driver():
    svc = {"upstream": "http://x.test", "nodes": ["a"]}
    with pytest.raises(RegistryError, match="only apply with a driver"):
        Registry.from_dict({"services": {"x": svc}})
    with pytest.raises(RegistryError, match="only applies with driver 'command'"):
        Registry.from_dict(
            {"services": {"x": {**svc, "driver": "docker", "container": "x"}}}
        )


# --- choosing ---


async def test_requests_use_the_node_chosen_last(make_client, cluster):
    async with make_client(app_upstream(), config(cluster)) as (c, app):
        await settled(app)
        view = (await c.get("/api/v1/services/cmd")).json()
        assert view["nodes"] == ["a", "b", "c"] and view["node"] == "a"
        assert view["node_locked"] is False

        r = await put_node(c, "b")
        assert r.status_code == 200 and r.json()["node"] == "b"
        assert (await c.get("/services/cmd/")).text == "the app"
        assert cluster.up == ["b"]
        logs = (await c.get("/api/v1/services/cmd/logs")).json()
        assert logs["output"] == "log of b"


async def test_the_choice_survives_a_restart_of_hestia(make_client, cluster, tmp_path):
    async with make_client(app_upstream(), config(cluster)) as (c, app):
        await settled(app)
        await put_node(c, "c")
    saved = tmp_path / "hestia.state.json"
    assert json.loads(saved.read_text()) == {"nodes": {"cmd": "c"}}
    async with make_client(app_upstream(), config(cluster)) as (c, _):
        assert (await c.get("/api/v1/services/cmd")).json()["node"] == "c"
    # A node no longer listed: back to the first.
    async with make_client(app_upstream(), config(cluster, nodes=["b", "a"])) as (c, _):
        assert (await c.get("/api/v1/services/cmd")).json()["node"] == "b"


@pytest.mark.parametrize("content", ["", "[]", '{"nodes": 3}', "{}", "\xff"])
def test_an_unreadable_state_file_is_ignored(tmp_path, content):
    path = tmp_path / "s.json"
    path.write_text(content, encoding="latin-1")
    store = StateStore(path)
    store.load()
    assert store.node("cmd") is None


async def test_a_state_file_that_cannot_be_written_is_only_a_warning(tmp_path):
    store = StateStore(tmp_path / "missing" / "s.json")
    assert store.set_node("cmd", "a")
    await store.save()
    assert store.node("cmd") == "a"


async def test_a_running_service_only_moves_with_a_restart(make_client, cluster):
    async with make_client(app_upstream(), config(cluster)) as (c, app):
        await settled(app)
        await c.post("/api/v1/services/cmd/start")
        r = await put_node(c, "b")
        assert (r.status_code, r.json()["kind"]) == (409, "node_in_use")
        assert (await put_node(c, "a")).status_code == 200  # where it is already

        r = await c.post("/api/v1/services/cmd/restart", params={"node": "b"})
        assert r.json()["ok"] and r.json()["service"]["node"] == "b"
        assert cluster.up == ["b"]
        assert cluster.ran == ["start a", "stop a", "start b"]


async def test_unknown_nodes_are_refused_before_anything_runs(make_client, cluster):
    async with make_client(app_upstream(), config(cluster)) as (c, app):
        await settled(app)
        await c.post("/api/v1/services/cmd/start")
        for r in (
            await put_node(c, "nope"),
            await c.post("/api/v1/services/cmd/restart", params={"node": "nope"}),
        ):
            assert (r.status_code, r.json()["kind"]) == (400, "unknown_node")
        assert cluster.up == ["a"]


async def test_a_request_during_a_move_never_restarts_the_old_node(
    make_client, cluster
):
    async with make_client(app_upstream(), config(cluster)) as (c, app):
        inst = await settled(app)
        await c.post("/api/v1/services/cmd/start")
        # The stop alone, with requests already waiting for the next start: it
        # drains until the lease goes.
        lease = await inst.lifecycle.acquire()
        stop = asyncio.create_task(inst.lifecycle.stop(choice=Choice("c")))
        await wait_for(lambda: inst.lifecycle.state == "stopping")
        waiting = [asyncio.create_task(c.get("/services/cmd/")) for _ in range(3)]
        await wait_for(lambda: inst.lifecycle.waiting == 3)
        lease.release()
        await stop
        assert [r.result().status_code for r in (await asyncio.wait(waiting))[0]] == [
            200
        ] * 3
        assert cluster.ran == ["start a", "stop a", "start c"]


async def test_a_failed_move_stays_where_it_is(make_client, cluster):
    async with make_client(app_upstream(), config(cluster)) as (c, app):
        await settled(app)
        await c.post("/api/v1/services/cmd/start")
        cluster.set("a.down")
        r = await c.post("/api/v1/services/cmd/restart", params={"node": "b"})
        assert r.json()["ok"] is False
        assert r.json()["service"]["node"] == "a" and cluster.up == ["a"]


async def test_another_node_gets_a_clean_slate_after_a_failed_start(
    make_client, cluster
):
    cluster.set("a.broken")
    async with make_client(app_upstream(), config(cluster)) as (c, app):
        await settled(app)
        assert (await c.get("/services/cmd/")).json()["kind"] == "start_failed"
        assert (await c.get("/services/cmd/")).json()["kind"] == "start_cooldown"
        r = (await put_node(c, "b")).json()
        assert r["state"] == "cold" and r["last_error"] is None and not r["cooldown_s"]
        assert (await c.get("/services/cmd/")).status_code == 200


async def test_leaving_a_node_that_does_not_answer(make_client, cluster):
    cluster.set("a.down")
    async with make_client(app_upstream(), config(cluster)) as (c, app):
        inst = await settled(app)
        assert inst.lifecycle.state == "unknown"
        assert (await c.get("/services/cmd/")).json()["kind"] == "state_unknown"
        assert (await put_node(c, "b")).status_code == 200
        assert (await c.get("/services/cmd/")).status_code == 200
        assert cluster.up == ["b"]


# --- a copy started elsewhere ---


async def test_a_start_takes_over_a_copy_on_another_node(make_client, cluster):
    async with make_client(app_upstream(), config(cluster)) as (c, app):
        await settled(app)
        cluster.set("c.up")  # by hand
        cluster.set("b.down")  # one that can't say doesn't matter
        r = await c.post("/api/v1/services/cmd/start")
        assert r.json()["ok"] and r.json()["service"]["node"] == "c"
        assert cluster.ran == [] and cluster.up == ["c"]
        await c.post("/api/v1/services/cmd/stop")
        assert cluster.ran == ["stop c"] and cluster.up == []


async def test_boot_finds_the_node_it_runs_on(make_client, cluster):
    cluster.set("b.up")
    async with make_client(app_upstream(), config(cluster)) as (c, app):
        inst = await settled(app)
        assert inst.lifecycle.state == "ready" and inst.nodes.current == "b"


async def test_a_shared_address_does_not_hide_the_node(make_client, cluster):
    # The health path answers whichever node runs it.
    cluster.set("b.up")
    services = config(cluster, readiness="http", health_path="/")
    async with make_client(app_upstream(), services) as (c, app):
        inst = await settled(app)
        assert inst.lifecycle.state == "ready" and inst.nodes.current == "b"
        await c.post("/api/v1/services/cmd/stop")
        assert cluster.up == []


async def test_a_copy_on_the_node_in_use_is_not_started_again(make_client, cluster):
    async with make_client(app_upstream(), config(cluster)) as (c, app):
        await settled(app)
        cluster.set("a.up")  # by hand
        assert (await c.post("/api/v1/services/cmd/start")).json()["ok"]
        assert cluster.ran == [] and cluster.up == ["a"]


async def test_waiting_for_a_command_slot_is_not_a_silent_node(
    make_client, cluster, monkeypatch
):
    monkeypatch.setattr(service_nodes, "NODE_LOOK_S", 0.3)
    async with make_client(app_upstream(), config(cluster)) as (c, app):
        await settled(app)
        cluster.set("b.up")
        slots = app.state.runtime.runner._non_stop_slots
        for _ in range(3):
            await slots.acquire()
        start = asyncio.create_task(c.post("/api/v1/services/cmd/start"))
        await asyncio.sleep(0.6)
        for _ in range(3):
            slots.release()
        assert (await start).json()["service"]["node"] == "b"
        assert cluster.ran == [] and cluster.up == ["b"]


async def test_a_replaced_instance_does_not_save_its_node(
    make_client, cluster, tmp_path
):
    async with make_client(app_upstream(), config(cluster)) as (_, app):
        old = await settled(app)
        rt = app.state.runtime
        edited = Registry.from_dict(config(cluster, nodes=["a", "c"]))
        rt.instance_set.reconfigure(edited, lambda: None)
        old.nodes.use("b")
        assert rt.choices.node("cmd") is None
    assert not (tmp_path / "hestia.state.json").exists()


async def test_a_silent_node_does_not_use_up_the_start(make_client, cluster):
    slow = cluster.service()["status"]
    slow[2] = slow[2].replace("test -e", '[ "$1" = b ] && exec sleep 30; test -e')
    services = config(cluster, status=slow, start_timeout_s=2)
    async with make_client(app_upstream(), services) as (c, app):
        inst = app.state.runtime.instance("cmd")
        await asyncio.sleep(0)
        cluster.set("a.up")  # the one in use answers: nobody waits for b
        async with asyncio.timeout(1):
            await inst.lifecycle.reconcile()
        assert inst.lifecycle.state == "ready"
        await c.post("/api/v1/services/cmd/stop")
        r = (await c.post("/api/v1/services/cmd/start")).json()
        assert r["ok"] and cluster.up == ["a"]


async def test_an_edit_cannot_drop_the_node_it_is_up_on(make_client, cluster):
    async with make_client(app_upstream(), config(cluster)) as (c, app):
        await settled(app)
        await c.post("/api/v1/services/cmd/start")
        instances = app.state.runtime.instance_set
        without_a = Registry.from_dict(config(cluster, nodes=["b", "c"]))
        with pytest.raises(ServiceBusyError):
            instances.reconfigure(without_a, lambda: None)
        # Dropping another one is fine, and it is still found on `a`.
        instances.reconfigure(
            Registry.from_dict(config(cluster, nodes=["b", "a"])), lambda: None
        )
        assert (await settled(app)).nodes.current == "a"
        await c.post("/api/v1/services/cmd/stop")
        instances.reconfigure(without_a, lambda: None)
        assert (await settled(app)).nodes.current == "b" and cluster.up == []


# --- the starting-up page ---


async def status_of(c):
    return (await c.get("/_hestia/status/cmd")).json()


async def pick(c, node, headers=PICK, sid="cmd"):
    return await c.post(f"/_hestia/start/{sid}", json={"node": node}, headers=headers)


async def test_the_page_asks_and_starts_on_the_pick(make_client, cluster, web):
    services = config(cluster, ask_node=True)
    async with make_client(app_upstream(), services, web_dir=web) as (c, app):
        inst = await settled(app)
        assert (await c.get("/services/cmd/", headers=NAV)).status_code == 503
        s = await status_of(c)
        assert s["node"] == "a" and s["nodes"] == ["a", "b", "c"]
        assert s["waking"] is False and cluster.ran == []

        assert (await pick(c, "c")).status_code == 202
        await wait_for(lambda: inst.lifecycle.state == "ready")
        s = await status_of(c)
        assert s["node"] == "c" and s["nodes"] is None
        assert cluster.ran == ["start c"]
        assert (await c.get("/services/cmd/", headers=NAV)).text == "the app"
        assert (await pick(c, "a")).status_code == 409  # too late


async def test_other_requests_do_not_wait_for_a_pick(make_client, cluster, web):
    services = config(cluster, ask_node=True)
    async with make_client(app_upstream(), services, web_dir=web) as (c, app):
        await settled(app)
        await put_node(c, "b")
        assert (await c.get("/services/cmd/", headers=NAV)).status_code == 503
        assert (await c.get("/services/cmd/")).text == "the app"
        assert cluster.up == ["b"]
        assert (await status_of(c))["nodes"] is None


async def test_the_page_looks_before_it_asks(make_client, cluster, web):
    cluster.set("a.down")
    services = config(cluster, ask_node=True)
    async with make_client(app_upstream(), services, web_dir=web) as (c, app):
        inst = await settled(app)
        assert inst.lifecycle.state == "unknown"
        cluster.clear("a.down")
        cluster.set("b.up")
        await c.get("/services/cmd/", headers=NAV)
        await wait_for(lambda: inst.lifecycle.state == "ready")
        assert inst.nodes.current == "b" and cluster.ran == []


async def test_no_question_without_the_setting_or_the_page(make_client, cluster, web):
    async with make_client(app_upstream(), config(cluster), web_dir=web) as (c, app):
        await settled(app)
        s = await status_of(c)
        assert s["node"] is None and s["nodes"] is None
        assert (await pick(c, "b")).status_code == 400
        await c.get("/services/cmd/", headers=NAV)
        await wait_for(lambda: cluster.up == ["a"])
    cluster.clear("a.up")
    services = config(cluster, ask_node=True)
    missing = web / "missing"  # the plain page can't ask
    async with make_client(app_upstream(), services, web_dir=missing) as (c, app):
        await settled(app)
        await c.get("/services/cmd/", headers=NAV)
        await wait_for(lambda: cluster.up == ["a"])


@pytest.mark.parametrize(
    "headers, status",
    [
        ({}, 403),
        ({"Origin": "http://evil.test"}, 403),
        ({"Origin": "null"}, 403),
        ({"Origin": "http://hestia.test", "Sec-Fetch-Site": "cross-site"}, 403),
        ({"Origin": "https://hestia.test"}, 202),  # behind an HTTPS front
        ({"Origin": "http://hestia.test"}, 202),  # plain HTTP: no Sec-Fetch-*
    ],
)
async def test_only_the_page_itself_may_pick(
    make_client, cluster, web, headers, status
):
    services = config(cluster, ask_node=True)
    async with make_client(app_upstream(), services, web_dir=web) as (c, app):
        await settled(app)
        assert (await pick(c, "b", headers)).status_code == status


async def test_picks_that_make_no_sense(make_client, cluster, web):
    services = config(cluster, ask_node=True)
    async with make_client(app_upstream(), services, web_dir=web) as (c, app):
        inst = await settled(app)
        for node in ("nope", None, ["a"], {"a": 1}, "x" * 5000):
            assert (await pick(c, node)).status_code == 400
        for raw in (b"", b"[]", b"3", b"\xff"):
            r = await c.post("/_hestia/start/cmd", content=raw, headers=PICK)
            assert r.status_code == 400
        assert (await pick(c, "a", sid="nope")).status_code == 404
        inst.lifecycle.hold()
        assert (await status_of(c))["nodes"] is None
        assert (await pick(c, "a")).status_code == 409
        assert cluster.ran == []


def unready():
    return FakeUpstream(lambda r: httpx.Response(503))


async def test_a_pick_only_stops_a_service_that_is_up_to_move_it(
    make_client, cluster, web
):
    cluster.set("a.up")
    services = config(
        cluster, ask_node=True, readiness="http", health_path="/", start_timeout_s=0.5
    )
    async with make_client(unready(), services, web_dir=web) as (c, app):
        inst = await settled(app)
        rt = app.state.runtime
        assert inst.lifecycle.state == "failed"
        await pick(c, "a")
        await wait_for(
            lambda: not (rt.waking(inst) or inst.lifecycle.current_operation)
        )
        assert cluster.ran == []
        await pick(c, "b")
        await wait_for(lambda: not rt.waking(inst))
        assert cluster.ran == ["stop a", "start b"]


async def test_a_pick_is_dropped_once_the_service_is_kept_off(
    make_client, cluster, web
):
    services = config(cluster, ask_node=True)
    async with make_client(app_upstream(), services, web_dir=web) as (_, app):
        inst = await settled(app)
        rt = app.state.runtime
        rt.wake_soon(inst, Choice("b"))
        inst.lifecycle.hold()
        await wait_for(lambda: not rt.waking(inst))
        assert cluster.ran == [] and inst.nodes.current == "a"


async def test_a_pick_is_checked_against_the_definition_after_its_body(
    make_client, cluster, web
):
    services = config(cluster, ask_node=True)
    async with make_client(app_upstream(), services, web_dir=web) as (c, app):
        await settled(app)

        async def body():
            yield b'{"node": '
            edited = config(cluster, ask_node=True, nodes=["a", "c"])
            app.state.runtime.instance_set.reconfigure(
                Registry.from_dict(edited), lambda: None
            )
            yield b'"b"}'

        r = await c.post("/_hestia/start/cmd", content=body(), headers=PICK)
        assert r.status_code == 400
