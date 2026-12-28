"""`/api/v1/config` through the management app, against a real `hestia.yml`:
revisions, tiers, validation, D19 hot-swap, events, history."""

import asyncio
import contextlib
import errno
import os
import stat
import threading

import pytest
import yaml

from hestia.services import config_store
from hestia.services.lifecycle_service import LifecycleError
from hestia.services.registry import FIELD_TIERS, config_revision

from command_service import Marker, wait_for
from config_app import (
    file_client,
    gated_upstream,
    jdelete,
    jput,
    services_yaml,
    settle_boot,
)

PLAIN = {"upstream": "http://plain.test", "health_path": None, "readiness": "tcp"}


def text_with(tmp_path, **services) -> str:
    return services_yaml(
        {"plain": PLAIN, **services},
        header="# Hand-written header: kept.\n",
    )


async def get_config(c) -> dict:
    r = await c.get("/api/v1/config")
    assert r.status_code == 200, r.text
    assert r.headers["etag"] == f'"{r.json()["revision"]}"'
    return r.json()


async def drain(sub) -> list:
    events = []
    while True:
        try:
            events.append(await asyncio.wait_for(anext(sub), 0.2))
        except TimeoutError:
            return events


def file_bytes(tmp_path) -> bytes:
    return (tmp_path / "hestia.yml").read_bytes()


# --- reading ---------------------------------------------------------------------


async def test_get_config(tmp_path):
    m = Marker(tmp_path)
    text = text_with(tmp_path, cmd=m.service())
    async with file_client(tmp_path, text) as (c, _):
        cfg = await get_config(c)
    assert cfg["revision"] == config_revision(text.encode())
    assert cfg["running_revision"] == cfg["revision"]
    assert cfg["edit_level"] == "exec"
    assert cfg["tiers"] == FIELD_TIERS
    assert cfg["defaults"].keys() == FIELD_TIERS.keys() - {"upstream"}
    assert cfg["defaults"]["timeouts"] == {"connect_s": 10.0, "read_s": 600.0}
    assert cfg["defaults"]["idle_timeout_s"] == 900.0
    assert cfg["defaults"]["stopped_exit_codes"] == [3]
    assert cfg["defaults"]["readiness"] is None
    # As written: no defaults filled in.
    assert cfg["services"]["plain"] == PLAIN
    assert cfg["services"]["cmd"]["start"] == m.service()["start"]


async def test_env_values_never_appear(tmp_path, monkeypatch):
    monkeypatch.setenv("CMD_TOKEN", "s3cret-value")
    m = Marker(tmp_path)
    text = text_with(tmp_path, cmd=m.service(env=["CMD_TOKEN"]))
    async with file_client(tmp_path, text) as (c, _):
        cfg = await get_config(c)
        assert cfg["services"]["cmd"]["env"] == ["CMD_TOKEN"]
        r = await jput(
            c,
            "/api/v1/config/services/cmd",
            {**cfg["services"]["cmd"], "max_waiting": 3},
            cfg["revision"],
        )
        assert r.status_code == 200
        for body in (r.text, (await c.get("/api/v1/config")).text):
            assert "s3cret-value" not in body
    assert b"s3cret-value" not in file_bytes(tmp_path)


# --- revision preconditions -----------------------------------------------------


async def test_writes_need_a_current_revision(tmp_path):
    async with file_client(tmp_path, text_with(tmp_path)) as (c, _):
        cfg = await get_config(c)
        before = file_bytes(tmp_path)
        body = {**PLAIN, "timeouts": {"connect_s": 3}}
        url = "/api/v1/config/services/plain"

        r = await jput(c, url, body, None)
        assert r.status_code == 428 and r.json()["kind"] == "precondition_required"
        r = await jput(c, url, body, "0123456789abcdef")
        assert r.status_code == 412
        assert r.json()["kind"] == "stale_revision"
        assert r.json()["revision"] == cfg["revision"]
        r = await jdelete(c, url, None)
        assert r.status_code == 428
        assert file_bytes(tmp_path) == before

        # Bare (unquoted) revisions are accepted too.
        r = await c.put(
            "/api/v1/config",
            json={"services": {"plain": PLAIN}},
            headers={"If-Match": cfg["revision"]},
        )
        assert r.status_code == 200


async def test_hand_edit_makes_writes_stale_then_applies_on_top(tmp_path):
    m = Marker(tmp_path)
    async with file_client(tmp_path, text_with(tmp_path)) as (c, app):
        rt = app.state.runtime
        old = await get_config(c)
        # Someone edits the file by hand: adds a service.
        hand = text_with(tmp_path, cmd=m.service()) + "# hand comment\n"
        (tmp_path / "hestia.yml").write_text(hand)

        r = await jput(c, "/api/v1/config/services/plain", PLAIN, old["revision"])
        assert r.status_code == 412  # never overwrites the hand edit
        assert file_bytes(tmp_path) == hand.encode()

        cfg = await get_config(c)
        assert cfg["revision"] != cfg["running_revision"] == old["revision"]
        assert "cmd" in cfg["services"] and rt.instance("cmd") is None

        r = await jput(
            c,
            "/api/v1/config/services/plain",
            {**PLAIN, "timeouts": {"connect_s": 2}},
            cfg["revision"],
        )
        assert r.status_code == 200
        new = r.json()
        # Applied on top of the hand edit, which is now loaded too.
        assert new["running_revision"] == new["revision"] != cfg["revision"]
        assert rt.instance("cmd") is not None
        assert "# hand comment" in (tmp_path / "hestia.yml").read_text()
        await wait_for(lambda: rt.instance("cmd").lifecycle.state == "cold")


# --- edits ------------------------------------------------------------------------


async def test_put_service_keeps_comments_and_formatting(tmp_path):
    text = """\
# Header comment.
services:
  plain:   # the plain one
    upstream: http://plain.test   # where
    # no probing
    health_path: null
    readiness: tcp
    timeouts:
      connect_s: 10   # connect
      read_s: null   # never
  other:
    upstream: http://other.test   # untouched service
"""
    async with file_client(tmp_path, text) as (c, app):
        cfg = await get_config(c)
        body = cfg["services"]["plain"]
        body["timeouts"]["connect_s"] = 20
        r = await jput(c, "/api/v1/config/services/plain", body, cfg["revision"])
        assert r.status_code == 200, r.text
        assert r.json()["revision"] == config_revision(file_bytes(tmp_path))
        assert r.headers["etag"] == f'"{r.json()["revision"]}"'
        assert app.state.runtime.instance("plain").service.timeouts.connect_s == 20
    assert file_bytes(tmp_path).decode() == text.replace(
        "connect_s: 10", "connect_s: 20"
    )


async def test_replace_whole_config_adds_and_removes(tmp_path):
    m = Marker(tmp_path)
    async with file_client(tmp_path, text_with(tmp_path)) as (c, app):
        rt = app.state.runtime
        cfg = await get_config(c)
        r = await jput(
            c, "/api/v1/config", {"services": {"cmd": m.service()}}, cfg["revision"]
        )
        assert r.status_code == 200, r.text
        assert set(r.json()["services"]) == {"cmd"}
        assert list(rt.instances) == ["cmd"]
        assert [s.id for s in rt.registry.all()] == ["cmd"]
        # A new driver service is reconciled like at boot.
        await wait_for(lambda: rt.instance("cmd").lifecycle.state == "cold")
    on_disk = yaml.safe_load(file_bytes(tmp_path))
    assert list(on_disk["services"]) == ["cmd"]


async def test_delete_service(tmp_path):
    async with file_client(tmp_path, text_with(tmp_path)) as (c, app):
        cfg = await get_config(c)
        r = await jdelete(c, "/api/v1/config/services/nope", cfg["revision"])
        assert r.status_code == 404 and r.json()["kind"] == "unknown_service"
        r = await jdelete(c, "/api/v1/config/services/plain", cfg["revision"])
        assert r.status_code == 200
        assert r.json()["services"] == {}
        assert app.state.runtime.instance("plain") is None
        assert (await c.get("/services/plain/x")).status_code == 404


async def test_invalid_config_is_422_per_service(tmp_path, monkeypatch):
    monkeypatch.delenv("NOT_SET_HERE", raising=False)
    async with file_client(tmp_path, text_with(tmp_path)) as (c, _):
        cfg = await get_config(c)
        before = file_bytes(tmp_path)
        services = {
            "plain": PLAIN,
            "Bad": {"upstream": "http://b"},
            "newline\n": {"upstream": "http://b"},
            "typo": {"upstream": "http://t", "drvier": "command"},
            "noenv": {
                "upstream": "http://n",
                "driver": "command",
                "start": ["a"],
                "stop": ["b"],
                "env": ["NOT_SET_HERE"],
            },
        }
        r = await jput(c, "/api/v1/config", {"services": services}, cfg["revision"])
        assert r.status_code == 422
        body = r.json()
        assert body["kind"] == "invalid_config"
        assert set(body["errors"]) == {"Bad", "newline\n", "typo", "noenv"}
        assert "NOT_SET_HERE" in body["errors"]["noenv"]
        assert set(body["issues"]) == set(body["errors"])
        assert body["issues"]["noenv"] == [
            {
                "loc": ["env"],
                "msg": "env names not set in Hestia's environment: NOT_SET_HERE",
            }
        ]
        assert body["issues"]["typo"] == [
            {"loc": ["drvier"], "msg": "Extra inputs are not permitted"}
        ]
        assert [i["loc"] for i in body["issues"]["Bad"]] == [[]]

        r = await jput(
            c, "/api/v1/config/services/x", {"upstream": "nope"}, cfg["revision"]
        )
        assert r.status_code == 422 and set(r.json()["errors"]) == {"x"}
        assert file_bytes(tmp_path) == before


async def test_invalid_config_issues_locate_nested_list_and_model_errors(tmp_path):
    async with file_client(tmp_path, text_with(tmp_path)) as (c, _):
        cfg = await get_config(c)
        body = {
            "upstream": "http://x",
            "timeouts": {"read_s": -1},
            "health_ok_status": [200, "x"],
            "driver": "command",
            "start": ["a", 1],
            "env": ["bad name"],
        }
        r = await jput(c, "/api/v1/config/services/x", body, cfg["revision"])
        assert r.status_code == 422
        issues = r.json()["issues"]["x"]
        locs = {tuple(i["loc"]): i["msg"] for i in issues}
        assert ("timeouts", "read_s") in locs
        assert ("health_ok_status", "1") in locs  # a list item: index as a string
        assert ("start", "1") in locs
        assert locs[("env",)].startswith("env item 0 is not a variable name")
        assert not any("Value error" in m for m in locs.values())
        # What humans read is the same text, location-prefixed.
        assert "timeouts.read_s: " in r.json()["errors"]["x"]

        # A model-level error has no field: loc [].
        r = await jput(
            c,
            "/api/v1/config/services/y",
            {"upstream": "http://y", "start": ["a"]},
            cfg["revision"],
        )
        assert r.json()["issues"]["y"] == [
            {"loc": [], "msg": "start only apply with a driver (driver is 'none')"}
        ]

        # A malformed request is another 422: `errors` is a list, no `issues`.
        r = await jput(c, "/api/v1/config", {"services": "x"}, cfg["revision"])
        assert r.status_code == 422 and r.json()["kind"] == "invalid_request"
        assert isinstance(r.json()["errors"], list) and "issues" not in r.json()


async def test_config_edit_cannot_write_upstream_credentials(tmp_path):
    async with file_client(tmp_path, text_with(tmp_path)) as (c, _):
        cfg = await get_config(c)
        before = file_bytes(tmp_path)
        r = await jput(
            c,
            "/api/v1/config/services/plain",
            {"upstream": "http://private-user:private-password@plain.test"},
            cfg["revision"],
        )
        assert r.status_code == 422
        assert "upstream: must not include credentials" in r.json()["errors"]["plain"]
        assert "private-user" not in r.text and "private-password" not in r.text
        assert file_bytes(tmp_path) == before


# --- edit tiers (D27) --------------------------------------------------------------


@pytest.mark.parametrize(
    ("level", "edit", "status", "fields"),
    [
        ("exec", {"start": ["true"]}, 200, None),
        ("routing", {"start": ["true"]}, 403, ["cmd.start"]),
        ("routing", {"upstream": "http://moved.test"}, 200, None),
        ("tuning", {"upstream": "http://moved.test"}, 403, ["cmd.upstream"]),
        ("tuning", {"max_waiting": 3}, 200, None),
        ("off", {"max_waiting": 3}, 403, ["cmd.max_waiting"]),
    ],
)
async def test_edit_tiers(tmp_path, level, edit, status, fields):
    m = Marker(tmp_path)
    text = text_with(tmp_path, cmd=m.service())
    async with file_client(tmp_path, text, config_edits=level) as (c, app):
        await settle_boot(app)
        cfg = await get_config(c)
        assert cfg["edit_level"] == level
        body = {**cfg["services"]["cmd"], **edit}
        r = await jput(c, "/api/v1/config/services/cmd", body, cfg["revision"])
        assert r.status_code == status, r.text
        if status == 403:
            assert r.json()["kind"] == "edit_locked"
            assert r.json()["fields"] == fields
            assert r.json()["level"] == level
            assert file_bytes(tmp_path) == text.encode()


@pytest.mark.parametrize("level", ["tuning", "off"])
async def test_adding_or_removing_a_service_needs_routing(tmp_path, level):
    text = text_with(tmp_path)
    async with file_client(tmp_path, text, config_edits=level) as (c, _):
        cfg = await get_config(c)
        r = await jput(c, "/api/v1/config/services/new", PLAIN, cfg["revision"])
        assert r.status_code == 403
        locked = ["new", "new.upstream", "new.health_path", "new.readiness"]
        if level == "tuning":
            locked.remove("new.health_path")  # a tuning field (D27)
        assert r.json()["fields"] == locked
        r = await jdelete(c, "/api/v1/config/services/plain", cfg["revision"])
        assert r.status_code == 403 and r.json()["fields"] == ["plain"]
        assert file_bytes(tmp_path) == text.encode()


async def test_routing_level_may_add_and_remove(tmp_path):
    async with file_client(tmp_path, text_with(tmp_path), config_edits="routing") as (
        c,
        _,
    ):
        cfg = await get_config(c)
        r = await jput(c, "/api/v1/config/services/new", PLAIN, cfg["revision"])
        assert r.status_code == 200
        r = await jdelete(c, "/api/v1/config/services/plain", r.json()["revision"])
        assert r.status_code == 200 and list(r.json()["services"]) == ["new"]


# --- D19: busy services, rebind, relinquish ------------------------------------------


async def test_lifecycle_change_on_a_busy_service_is_409_then_ok_when_idle(tmp_path):
    m = Marker(tmp_path)
    text = text_with(tmp_path, cmd=m.service())
    async with file_client(tmp_path, text) as (c, app):
        rt = app.state.runtime
        await settle_boot(app)
        old = rt.instance("cmd")
        lease = await old.lifecycle.acquire()  # a request in flight
        cfg = await get_config(c)
        body = {**cfg["services"]["cmd"], "upstream": "http://moved.test"}
        r = await jput(c, "/api/v1/config/services/cmd", body, cfg["revision"])
        assert r.status_code == 409
        assert r.json()["kind"] == "service_busy"
        assert r.json()["services"] == ["cmd"]
        assert file_bytes(tmp_path) == text.encode()
        assert rt.instance("cmd") is old

        lease.release()
        r = await jput(c, "/api/v1/config/services/cmd", body, cfg["revision"])
        assert r.status_code == 200, r.text
        new = rt.instance("cmd")
        assert new is not old and new.service.upstream_base == "http://moved.test"
        with pytest.raises(LifecycleError) as e:  # never starts it again
            await old.lifecycle.start()
        assert e.value.kind == "reconfigured"
        # The service was running: left as it is, and adopted by the new instance.
        assert m.up and m.stops == 0
        await wait_for(lambda: new.lifecycle.state == "ready")


async def test_slow_start_counts_as_busy(tmp_path):
    m = Marker(tmp_path)
    gate = tmp_path / "start.go"
    text = text_with(tmp_path, cmd=m.service(start_gate=gate))
    async with file_client(tmp_path, text) as (c, app):
        rt = app.state.runtime
        await settle_boot(app)
        waking = asyncio.create_task(c.get("/services/cmd/x"))
        await wait_for(
            lambda: rt.instance("cmd").lifecycle.current_operation == "start"
        )
        cfg = await get_config(c)
        body = {**cfg["services"]["cmd"], "start": ["true"]}
        r = await jput(c, "/api/v1/config/services/cmd", body, cfg["revision"])
        assert r.status_code == 409
        gate.touch()
        assert (await waking).status_code == 200


async def test_tuning_edit_rebinds_and_keeps_leases(tmp_path):
    m = Marker(tmp_path)
    text = text_with(tmp_path, cmd=m.service())
    async with file_client(tmp_path, text) as (c, app):
        rt = app.state.runtime
        await settle_boot(app)
        inst = rt.instance("cmd")
        lease = await inst.lifecycle.acquire()
        cfg = await get_config(c)
        body = {**cfg["services"]["cmd"], "max_waiting": 7, "idle_timeout_s": None}
        r = await jput(c, "/api/v1/config/services/cmd", body, cfg["revision"])
        assert r.status_code == 200, r.text
        assert rt.instance("cmd") is inst
        assert inst.service.max_waiting == 7 and inst.lifecycle.service is inst.service
        assert inst.lifecycle.in_flight == 1
        lease.release()
        assert inst.lifecycle.in_flight == 0


async def test_removed_service_in_flight_request_finishes(tmp_path):
    up, gate = gated_upstream()
    async with file_client(tmp_path, text_with(tmp_path), up) as (c, app):
        rt = app.state.runtime
        inst = rt.instance("plain")
        streaming = asyncio.create_task(c.get("/services/plain/stream"))
        await wait_for(lambda: inst.lifecycle.in_flight == 1)

        cfg = await get_config(c)
        with rt.events.subscribe() as sub:
            r = await jdelete(c, "/api/v1/config/services/plain", cfg["revision"])
            assert r.status_code == 200
            assert rt.instance("plain") is None

            gate.set()
            r = await asyncio.wait_for(streaming, 5)
            assert r.status_code == 200 and r.text == "first last"
            assert inst.lifecycle.in_flight == 0
            events = [(e.type, e.service_id) for e in await drain(sub)]
        # The relinquished instance no longer speaks for `plain`: its lease
        # release publishes nothing, and its request counts for nobody.
        assert ("service.removed", "plain") in events
        assert ("service.updated", "plain") not in events
        assert "plain" not in rt.metrics.snapshot()["services"]


# --- events and history ----------------------------------------------------------


async def test_writes_publish_events_and_history(tmp_path):
    m = Marker(tmp_path)
    async with file_client(tmp_path, text_with(tmp_path)) as (c, app):
        rt = app.state.runtime
        cfg = await get_config(c)
        with rt.events.subscribe() as sub:
            r = await jput(
                c, "/api/v1/config/services/cmd", m.service(), cfg["revision"]
            )
            assert r.status_code == 200
            rev1 = r.json()["revision"]
            r = await jput(
                c,
                "/api/v1/config/services/plain",
                {**PLAIN, "timeouts": {"connect_s": 4}},
                rev1,
            )
            rev2 = r.json()["revision"]
            r = await jdelete(c, "/api/v1/config/services/plain", rev2)
            rev3 = r.json()["revision"]
            events = await drain(sub)
        # `plain` (driver none) has no lifecycle events of its own.
        config_events = [
            (e.type, e.service_id)
            for e in events
            if e.type in ("config.changed", "service.removed")
            or (e.type == "service.updated" and e.service_id == "plain")
        ]
        assert config_events == [
            ("config.changed", None),
            ("config.changed", None),
            ("service.updated", "plain"),
            ("config.changed", None),
            ("service.removed", "plain"),
        ]
        added = next(e for e in events if e.type == "config.changed")
        assert added.data.added == ("cmd",)
        assert ("service.updated", "cmd") in [(e.type, e.service_id) for e in events]

        r = await c.get("/api/v1/config/history")
        assert r.status_code == 200
        hist = r.json()
        assert [h["revision_after"] for h in hist] == [rev1, rev2, rev3]
        assert hist[0]["revision_before"] == cfg["revision"]
        assert hist[0]["added"] == ["cmd"]
        assert hist[1]["changed"] == {"plain": ["timeouts"]}
        assert hist[2]["removed"] == ["plain"]


# --- review regressions (phase 3 part A) -------------------------------------


@pytest.mark.parametrize("fault", ["replace", "directory_fsync"])
async def test_write_failure_before_and_after_the_rename(tmp_path, monkeypatch, fault):
    """Before the rename nothing changes; after it the running config and the
    history follow the file (a late fsync failure is only logged)."""
    path = tmp_path / "hestia.yml"
    async with file_client(tmp_path, text_with(tmp_path)) as (c, app):
        rt = app.state.runtime
        before = await get_config(c)
        real_fsync, real_replace = os.fsync, os.replace

        def fsync(fd):
            if fault == "directory_fsync" and stat.S_ISDIR(os.fstat(fd).st_mode):
                raise OSError(errno.EIO, "injected")
            return real_fsync(fd)

        def replace(src, dst, **kw):
            if fault == "replace" and str(dst) in (str(path), path.name):
                raise OSError(errno.EIO, "injected")
            return real_replace(src, dst, **kw)

        edited = {**PLAIN, "upstream": "http://new.test"}
        with monkeypatch.context() as mp:
            mp.setattr(os, "fsync", fsync)
            mp.setattr(os, "replace", replace)
            if fault == "replace":
                with pytest.raises(OSError, match="injected"):
                    await jput(
                        c, "/api/v1/config/services/plain", edited, before["revision"]
                    )
            else:
                r = await jput(
                    c, "/api/v1/config/services/plain", edited, before["revision"]
                )
                # Written and loaded, but maybe not durable: and it says so.
                assert r.status_code == 200 and r.json()["synced"] is False
        assert not list(tmp_path.glob(".hestia.yml.*.tmp"))
        after = await get_config(c)
        history = (await c.get("/api/v1/config/history")).json()
        upstream = rt.instance("plain").service.upstream_base
        if fault == "replace":
            assert after["revision"] == after["running_revision"] == before["revision"]
            assert upstream == "http://plain.test" and history == []
        else:
            assert after["revision"] == after["running_revision"] != before["revision"]
            assert upstream == "http://new.test" and len(history) == 1


async def test_a_save_racing_the_write_is_not_overwritten(tmp_path, monkeypatch):
    path = tmp_path / "hestia.yml"
    async with file_client(tmp_path, text_with(tmp_path)) as (c, app):
        rev = (await get_config(c))["revision"]
        real_fsync = os.fsync
        saved = services_yaml({"plain": PLAIN, "external": PLAIN})

        def editor_saves_meanwhile(fd):
            real_fsync(fd)
            if not path.read_text() == saved:
                path.write_text(saved)

        monkeypatch.setattr(os, "fsync", editor_saves_meanwhile)
        r = await jput(
            c,
            "/api/v1/config/services/plain",
            {**PLAIN, "upstream": "http://new.test"},
            rev,
        )
        monkeypatch.undo()
        assert r.status_code == 412 and r.json()["kind"] == "stale_revision"
        assert path.read_text() == saved
        assert not list(tmp_path.glob(".hestia.yml.*.tmp"))
        assert app.state.runtime.instance("external") is None


@pytest.mark.parametrize(
    "env", [{"TOKEN": "dummy-private-value"}, ["TOKEN=dummy-private-value"]]
)
async def test_hand_edited_env_values_are_never_shown(tmp_path, env):
    async with file_client(tmp_path, text_with(tmp_path)) as (c, _):
        (tmp_path / "hestia.yml").write_text(
            services_yaml({"plain": {**PLAIN, "env": env}})
        )
        r = await c.get("/api/v1/config")
        assert r.status_code == 200
        assert "dummy-private-value" not in r.text
        assert r.json()["services"]["plain"]["env"] == ["TOKEN"]
        # Nor in the 422 a write gets because of it.
        other = {"upstream": "http://other.test"}
        r = await jput(c, "/api/v1/config/services/other", other, r.json()["revision"])
        assert r.status_code == 422 and "plain" in r.json()["errors"]
        assert "dummy-private-value" not in r.text


async def test_health_path_is_tuning(tmp_path):
    svc = {"upstream": "http://plain.test", "health_path": "/health"}
    async with file_client(
        tmp_path, services_yaml({"plain": svc}), config_edits="tuning"
    ) as (c, app):
        inst = app.state.runtime.instance("plain")
        cfg = await get_config(c)
        r = await jput(
            c,
            "/api/v1/config",
            {"services": {"plain": {**svc, "health_path": "/ok"}}},
            cfg["revision"],
        )
        assert r.status_code == 200, r.text
        # Rebound, not rebuilt: the live instance carries the new path (its
        # health check reads the instance's definition at every look).
        assert app.state.runtime.instance("plain") is inst
        view = (await c.get("/api/v1/services/plain")).json()
        assert view["health_path"] == "/ok"


async def test_every_write_that_changes_the_file_is_recorded(tmp_path):
    # Spelling out a default changes the bytes (and revision), not the service.
    async with file_client(tmp_path, text_with(tmp_path)) as (c, app):
        cfg = await get_config(c)
        with app.state.runtime.events.subscribe() as sub:
            r = await jput(
                c,
                "/api/v1/config/services/plain",
                {**PLAIN, "timeouts": {}},
                cfg["revision"],
            )
            assert r.status_code == 200 and r.json()["revision"] != cfg["revision"]
            assert [e.type for e in await drain(sub)] == ["config.changed"]
        [row] = (await c.get("/api/v1/config/history")).json()
        assert row["revision_after"] == r.json()["revision"]
        assert row["changed"] == {} and row["added"] == row["removed"] == []


async def test_history_lists_services_a_write_actually_removed(tmp_path):
    # Removed by hand, then a write applies it: the record says so.
    async with file_client(tmp_path, text_with(tmp_path)) as (c, _):
        (tmp_path / "hestia.yml").write_text(services_yaml({}))
        fresh = await get_config(c)
        r = await jdelete(c, "/api/v1/config/services/plain", fresh["revision"])
        assert r.status_code == 200
        [row] = (await c.get("/api/v1/config/history")).json()
        assert row["removed"] == ["plain"]


async def test_yaml_1_1_ids_and_a_comment_only_file(tmp_path):
    async with file_client(tmp_path, "# Keep this header\n") as (c, app):
        cfg = await get_config(c)
        r = await jput(c, "/api/v1/config/services/yes", PLAIN, cfg["revision"])
        assert r.status_code == 200, r.text
        text = (tmp_path / "hestia.yml").read_text()
        assert text.startswith("# Keep this header\n")
        assert list(yaml.safe_load(text)["services"]) == ["yes"]
        assert app.state.runtime.instance("yes") is not None


# --- audit 2026-12-06: anchors, reload events, off-loop writes ---------------------


async def test_edit_next_to_a_yaml_anchor(tmp_path):
    text = """\
x-base: &base
  health_path: null
  readiness: tcp
  timeouts:
    connect_s: 3
services:
  a:
    <<: *base
    upstream: http://a.test
  b:
    <<: *base
    upstream: http://b.test
"""
    async with file_client(tmp_path, text) as (c, app):
        rt = app.state.runtime
        b = rt.instance("b")
        cfg = await get_config(c)
        body = {**cfg["services"]["a"], "timeouts": {"connect_s": 9}}
        r = await jput(c, "/api/v1/config/services/a", body, cfg["revision"])
        assert r.status_code == 200, r.text
        written = yaml.safe_load(file_bytes(tmp_path))
        assert written["services"]["a"]["timeouts"] == {"connect_s": 9}
        assert written["services"]["b"] == cfg["services"]["b"]
        assert rt.instance("b") is b and b.service.timeouts.connect_s == 3


async def test_reloading_a_comment_only_hand_edit_publishes_the_revision(tmp_path):
    async with file_client(tmp_path, text_with(tmp_path)) as (c, app):
        rt = app.state.runtime
        loaded = rt.registry.revision
        hand = text_with(tmp_path) + "# a comment, nothing else\n"
        (tmp_path / "hestia.yml").write_text(hand)
        cfg = await get_config(c)
        assert cfg["revision"] != cfg["running_revision"]
        with rt.events.subscribe() as sub:
            # Saving the form unchanged: the file stays byte for byte.
            r = await jput(c, "/api/v1/config/services/plain", PLAIN, cfg["revision"])
            assert r.status_code == 200, r.text
            events = await drain(sub)
        assert file_bytes(tmp_path) == hand.encode()
        assert r.json()["running_revision"] == cfg["revision"]
        [changed] = [e for e in events if e.type == "config.changed"]
        # The transition: from the revision running before to the file's.
        assert loaded != cfg["revision"]
        assert changed.data.revision_before == loaded
        assert changed.data.revision_after == cfg["revision"]
        assert rt.registry.revision == cfg["revision"]
        [row] = (await c.get("/api/v1/config/history")).json()
        assert (row["revision_before"], row["revision_after"]) == (
            loaded,
            cfg["revision"],
        )


@contextlib.contextmanager
def held_render(monkeypatch):
    """Hold every render (it runs while a write prepares) until `release` is
    set; `entered` says one is held. The wait is bounded so a render on the
    event loop fails the test instead of hanging it, and fails it loudly: a
    render that ran on unreleased would lose the interleaving under test."""
    entered, release = threading.Event(), threading.Event()
    real = config_store.render

    def render(*args):
        entered.set()
        if not release.wait(5):
            raise AssertionError("a held render was never released")
        return real(*args)

    with monkeypatch.context() as mp:
        mp.setattr(config_store, "render", render)
        yield entered, release


async def until(event: threading.Event) -> None:
    for _ in range(500):
        if event.is_set():
            return
        await asyncio.sleep(0.01)
    raise AssertionError("never happened")


def temp_files(tmp_path) -> list:
    return list(tmp_path.glob(".*.yml.*.tmp"))


class SpyLock(asyncio.Lock):
    """`Runtime.config_lock` that says when a writer has to wait for it."""

    def __init__(self):
        super().__init__()
        self.contended = asyncio.Event()

    async def acquire(self):
        if self.locked():
            self.contended.set()
        return await super().acquire()


@contextlib.contextmanager
def held_fsync(monkeypatch):
    """Hold the first fsync (staging the temp file) until `release`; record
    whether any fsync ran on a thread with an event loop running."""
    entered, release = threading.Event(), threading.Event()
    on_loop: list[int] = []
    real = os.fsync

    def fsync(fd):
        try:
            asyncio.get_running_loop()
            on_loop.append(fd)
        except RuntimeError:
            pass
        if not entered.is_set():
            entered.set()
            if not release.wait(5):
                raise AssertionError("a held fsync was never released")
        return real(fd)

    with monkeypatch.context() as mp:
        mp.setattr(os, "fsync", fsync)
        yield entered, release, on_loop


@pytest.mark.parametrize("held", [held_render, held_fsync])
async def test_a_write_does_not_block_the_event_loop(tmp_path, monkeypatch, held):
    async with file_client(tmp_path, text_with(tmp_path)) as (c, _):
        cfg = await get_config(c)
        with held(monkeypatch) as (entered, release, *rest):
            body = {**PLAIN, "timeouts": {"connect_s": 2}}
            put = asyncio.create_task(
                jput(c, "/api/v1/config/services/plain", body, cfg["revision"])
            )
            await until(entered)
            # The loop still serves other requests while the write prepares.
            assert (await c.get("/api/v1/config")).status_code == 200
            assert (await c.get("/services/plain/x")).status_code == 200
            assert not put.done()
            release.set()
            r = await put
        assert r.status_code == 200, r.text
        if rest:
            [on_loop] = rest
            assert not on_loop  # neither the temp file's nor the directory's


@pytest.mark.parametrize("noop", [False, True])
async def test_a_hand_edit_while_a_write_prepares_is_412(tmp_path, monkeypatch, noop):
    async with file_client(tmp_path, text_with(tmp_path)) as (c, app):
        rt = app.state.runtime
        cfg = await get_config(c)
        # (noop: the write wouldn't change the file; the commit checks anyway.)
        body = PLAIN if noop else {**PLAIN, "upstream": "http://new.test"}
        hand = services_yaml({"plain": PLAIN, "external": PLAIN})
        with held_render(monkeypatch) as (entered, release):
            put = asyncio.create_task(
                jput(c, "/api/v1/config/services/plain", body, cfg["revision"])
            )
            await until(entered)
            (tmp_path / "hestia.yml").write_text(hand)
            release.set()
            r = await put
        assert r.status_code == 412 and r.json()["kind"] == "stale_revision"
        assert r.json()["revision"] == config_revision(hand.encode())
        assert file_bytes(tmp_path) == hand.encode() and not temp_files(tmp_path)
        assert rt.registry.revision == cfg["revision"]
        assert rt.instance("external") is None
        assert rt.instance("plain").service.upstream_base == "http://plain.test"


async def test_a_hand_edit_while_instances_build_is_412(tmp_path, monkeypatch):
    """Building probes executables on disk: the revision check comes after it,
    right before the rename, so an editor saving meanwhile isn't overwritten."""
    async with file_client(tmp_path, text_with(tmp_path)) as (c, app):
        rt = app.state.runtime
        cfg = await get_config(c)
        hand = services_yaml({"plain": PLAIN, "external": PLAIN})
        inner = rt.instance_set._build

        def build(service):
            (tmp_path / "hestia.yml").write_text(hand)
            return inner(service)

        monkeypatch.setattr(rt.instance_set, "_build", build)
        body = {**PLAIN, "upstream": "http://moved.test"}  # a new instance
        r = await jput(c, "/api/v1/config/services/plain", body, cfg["revision"])
        assert r.status_code == 412 and r.json()["kind"] == "stale_revision"
        assert file_bytes(tmp_path) == hand.encode() and not temp_files(tmp_path)
        assert rt.registry.revision == cfg["revision"]
        assert rt.instance("plain").service.upstream_base == "http://plain.test"


async def test_a_lease_taken_while_a_write_prepares_is_409(tmp_path, monkeypatch):
    text = text_with(tmp_path)
    async with file_client(tmp_path, text) as (c, app):
        inst = app.state.runtime.instance("plain")
        cfg = await get_config(c)
        body = {**PLAIN, "upstream": "http://moved.test"}  # a lifecycle field
        with held_render(monkeypatch) as (entered, release):
            put = asyncio.create_task(
                jput(c, "/api/v1/config/services/plain", body, cfg["revision"])
            )
            await until(entered)
            lease = await inst.lifecycle.acquire()
            release.set()
            r = await put
        lease.release()
        assert r.status_code == 409 and r.json()["services"] == ["plain"]
        assert file_bytes(tmp_path) == text.encode() and not temp_files(tmp_path)
        assert app.state.runtime.instance("plain") is inst


async def test_a_stale_write_to_a_busy_service_is_412(tmp_path, monkeypatch):
    """The revision check comes before the busy check: reload first."""
    async with file_client(tmp_path, text_with(tmp_path)) as (c, app):
        inst = app.state.runtime.instance("plain")
        cfg = await get_config(c)
        hand = services_yaml({"plain": PLAIN, "external": PLAIN})
        body = {**PLAIN, "upstream": "http://moved.test"}  # a lifecycle field
        with held_render(monkeypatch) as (entered, release):
            put = asyncio.create_task(
                jput(c, "/api/v1/config/services/plain", body, cfg["revision"])
            )
            await until(entered)
            (tmp_path / "hestia.yml").write_text(hand)
            lease = await inst.lifecycle.acquire()
            release.set()
            r = await put
        lease.release()
        assert r.status_code == 412 and r.json()["kind"] == "stale_revision"
        assert file_bytes(tmp_path) == hand.encode()


async def test_racing_writes_with_the_same_revision(tmp_path, monkeypatch):
    async with file_client(tmp_path, text_with(tmp_path)) as (c, app):
        lock = app.state.runtime.config_lock = SpyLock()
        cfg = await get_config(c)
        url = "/api/v1/config/services/plain"
        with held_render(monkeypatch) as (entered, release):
            first = asyncio.create_task(
                jput(c, url, {**PLAIN, "upstream": "http://one.test"}, cfg["revision"])
            )
            await until(entered)
            second = asyncio.create_task(
                jput(c, url, {**PLAIN, "upstream": "http://two.test"}, cfg["revision"])
            )
            # The second write waits for the lock while the first one holds it.
            await asyncio.wait_for(lock.contended.wait(), 5)
            assert not first.done()
            release.set()
            r1, r2 = await first, await second
        assert r1.status_code == 200 and r2.status_code == 412
        assert r2.json()["revision"] == r1.json()["revision"]
        services = yaml.safe_load(file_bytes(tmp_path))["services"]
        assert services["plain"]["upstream"] == "http://one.test"
        assert not temp_files(tmp_path)


async def test_a_cancelled_write_leaves_nothing_behind(tmp_path, monkeypatch):
    text = text_with(tmp_path)
    async with file_client(tmp_path, text) as (c, app):
        rt = app.state.runtime
        cfg = await get_config(c)
        body = {**PLAIN, "upstream": "http://new.test"}
        staged = threading.Event()
        real_stage = config_store.stage_write

        def stage_write(*args, **kw):
            out = real_stage(*args, **kw)
            staged.set()
            return out

        monkeypatch.setattr(config_store, "stage_write", stage_write)
        with held_render(monkeypatch) as (entered, release):
            write = asyncio.create_task(
                config_store.apply_edit(
                    rt,
                    f'"{cfg["revision"]}"',
                    lambda s: {**s, "plain": body},
                    io=app.state.admin.state.config_io,
                )
            )
            await until(entered)
            write.cancel()
            with pytest.raises(asyncio.CancelledError):
                await write
            release.set()  # the thread runs on and stages its temp file...
            await until(staged)
        for _ in range(100):  # ...which is then discarded
            if not temp_files(tmp_path):
                break
            await asyncio.sleep(0.01)
        assert not temp_files(tmp_path)
        assert file_bytes(tmp_path) == text.encode()
        assert rt.registry.revision == cfg["revision"]
        # The lock was released.
        r = await jput(c, "/api/v1/config/services/plain", body, cfg["revision"])
        assert r.status_code == 200, r.text


# --- audit 2026-12-06, second pass -------------------------------------------------


async def test_a_write_that_outlives_shutdown_is_refused(tmp_path, monkeypatch):
    text = text_with(tmp_path)
    async with file_client(tmp_path, text) as (c, app):
        rt = app.state.runtime
        cfg = await get_config(c)
        body = {**PLAIN, "upstream": "http://new.test"}
        with held_render(monkeypatch) as (entered, release):
            put = asyncio.create_task(
                jput(c, "/api/v1/config/services/plain", body, cfg["revision"])
            )
            await until(entered)
            # The proxy's lifespan ends while the write prepares.
            await rt.aclose()
            release.set()
            r = await put
        assert r.status_code == 503 and r.json()["kind"] == "shutting_down"
        assert file_bytes(tmp_path) == text.encode() and not temp_files(tmp_path)
        assert rt.registry.revision == cfg["revision"]
        # And a write after shutdown doesn't get as far as reading the file.
        r = await jput(c, "/api/v1/config/services/plain", body, cfg["revision"])
        assert r.status_code == 503


async def test_a_repointed_config_symlink_is_412(tmp_path, monkeypatch):
    # Both files have the same bytes, so the revision alone can't tell.
    text = text_with(tmp_path)
    (tmp_path / "a.yml").write_text(text)
    (tmp_path / "b.yml").write_text(text)
    link = tmp_path / "hestia.yml"
    link.symlink_to("a.yml")
    async with file_client(tmp_path, text) as (c, app):
        cfg = await get_config(c)
        body = {**PLAIN, "upstream": "http://new.test"}
        with held_render(monkeypatch) as (entered, release):
            put = asyncio.create_task(
                jput(c, "/api/v1/config/services/plain", body, cfg["revision"])
            )
            await until(entered)
            link.unlink()
            link.symlink_to("b.yml")
            release.set()
            r = await put
        assert r.status_code == 412 and r.json()["kind"] == "stale_revision"
        for name in ("a.yml", "b.yml"):
            assert (tmp_path / name).read_text() == text
        assert link.readlink().name == "b.yml" and not temp_files(tmp_path)
        assert app.state.runtime.registry.revision == cfg["revision"]
        # Retried, it writes the file the link points to now.
        r = await jput(c, "/api/v1/config/services/plain", body, cfg["revision"])
        assert r.status_code == 200, r.text
        assert (tmp_path / "a.yml").read_text() == text
        assert "http://new.test" in (tmp_path / "b.yml").read_text()


async def test_a_symlink_swapped_in_while_staging_never_redirects_the_write(
    tmp_path, monkeypatch
):
    """The file read is the file renamed over: a path that briefly becomes a
    symlink to another file while the write stages can't send the rename
    there."""
    text = text_with(tmp_path)
    a, b = tmp_path / "a.yml", tmp_path / "b.yml"
    a.write_text(text)
    b.write_text(text)
    (tmp_path / "hestia.yml").symlink_to("a.yml")
    real_render, real_fsync = config_store.render, os.fsync
    swapped = []

    def render(*args):
        out = real_render(*args)
        a.rename(tmp_path / "a.bak")
        a.symlink_to("b.yml")
        swapped.append(True)
        return out

    def fsync(fd):
        real_fsync(fd)
        if a.is_symlink():
            (tmp_path / "a.bak").rename(a)  # restored before the commit

    async with file_client(tmp_path, text) as (c, app):
        cfg = await get_config(c)
        monkeypatch.setattr(config_store, "render", render)
        monkeypatch.setattr(os, "fsync", fsync)
        body = {**PLAIN, "upstream": "http://new.test"}
        r = await jput(c, "/api/v1/config/services/plain", body, cfg["revision"])
        monkeypatch.undo()
        assert swapped and not a.is_symlink()
        assert b.read_text() == text
        assert r.status_code == 200, r.text
        assert "http://new.test" in a.read_text()
        assert app.state.runtime.registry.revision == config_revision(a.read_bytes())
        assert not temp_files(tmp_path)


async def test_hand_edited_upstream_credentials_are_never_shown(tmp_path):
    async with file_client(tmp_path, text_with(tmp_path)) as (c, _):
        hand = PLAIN | {"upstream": "http://admin:hunter2@plain.test"}
        (tmp_path / "hestia.yml").write_text(services_yaml({"plain": hand}))
        r = await c.get("/api/v1/config")
        assert r.status_code == 200 and "hunter2" not in r.text
        shown = r.json()["services"]["plain"]["upstream"]
        assert shown == "http://***@plain.test"
        # Sending the view back is refused rather than rewriting the upstream.
        r2 = await c.put(
            "/api/v1/config",
            json={"services": r.json()["services"]},
            headers={"If-Match": r.headers["etag"]},
        )
        assert r2.status_code == 422 and "hunter2" not in r2.text
        assert b"hunter2" in file_bytes(tmp_path)


async def test_a_list_valued_upstream_never_shows_its_credentials(tmp_path):
    async with file_client(tmp_path, text_with(tmp_path)) as (c, _):
        hand = PLAIN | {"upstream": ["http://admin:hunter2@plain.test"]}
        (tmp_path / "hestia.yml").write_text(services_yaml({"plain": hand}))
        r = await c.get("/api/v1/config")
        assert r.status_code == 200 and "hunter2" not in r.text
        # Sending the view back is refused, and says nothing of the value.
        r2 = await c.put(
            "/api/v1/config",
            json={"services": r.json()["services"]},
            headers={"If-Match": r.headers["etag"]},
        )
        assert r2.status_code == 422 and "hunter2" not in r2.text
        # So is a write to another service, which validates the file's too.
        r3 = await jput(c, "/api/v1/config/services/new", PLAIN, r.json()["revision"])
        assert r3.status_code == 422 and "hunter2" not in r3.text
        assert b"hunter2" in file_bytes(tmp_path)


async def test_a_duplicate_key_error_never_echoes_either_value(tmp_path):
    async with file_client(tmp_path, text_with(tmp_path)) as (c, _):
        (tmp_path / "hestia.yml").write_text(
            "services:\n  plain:\n"
            "    upstream: http://admin:hunter2@plain.test\n"
            "    upstream: http://plain.test\n"
            "    health_path: null\n    readiness: tcp\n"
        )
        cfg = await get_config(c)  # PyYAML: the last one wins
        body = {**PLAIN, "upstream": "http://new.test"}
        r = await jput(c, "/api/v1/config/services/plain", body, cfg["revision"])
        assert r.status_code == 422 and "hunter2" not in r.text
        assert "line 4, column 5" in r.json()["detail"], r.text


@pytest.mark.parametrize(
    "broken",
    [
        '    upstream: "http://admin:hunter2@plain.test\n',
        "    upstream: {u: http://admin:hunter2@plain.test: y}\n",
    ],
)
async def test_a_yaml_error_never_echoes_the_broken_line(tmp_path, broken):
    async with file_client(tmp_path, text_with(tmp_path)) as (c, _):
        (tmp_path / "hestia.yml").write_text("services:\n  plain:\n" + broken)
        r = await c.get("/api/v1/config")
        assert r.status_code == 422 and "hunter2" not in r.text
        assert "line " in r.json()["detail"]


@pytest.mark.parametrize("services", ["false", "0", "''"])
async def test_a_falsy_services_value_is_not_an_empty_registry(tmp_path, services):
    async with file_client(tmp_path, text_with(tmp_path)) as (c, app):
        (tmp_path / "hestia.yml").write_text(f"services: {services}\n")
        r = await c.get("/api/v1/config")
        assert r.status_code == 422 and r.json()["kind"] == "invalid_config"
        # Nor can a write treat it as one (and remove every service).
        etag = config_revision(file_bytes(tmp_path))
        r = await jput(c, "/api/v1/config/services/new", PLAIN, etag)
        assert r.status_code == 422
        assert app.state.runtime.instance("plain") is not None


# --- B20 and H8: racing editors, odd files, durability, worker threads -------------


async def test_delete_422_describes_only_the_resulting_config(tmp_path):
    """DELETE has no body: its 422 is always `invalid_config`."""
    async with file_client(tmp_path, text_with(tmp_path)) as (_, app):
        paths = app.state.admin.openapi()["paths"]
    item = paths["/api/v1/config/services/{service_id}"]
    delete = item["delete"]["responses"]["422"]["description"]
    assert "invalid_config" in delete and "request body" not in delete
    assert "invalid_request" not in delete
    assert "request body" in item["put"]["responses"]["422"]["description"]


async def test_a_write_reports_that_it_was_synced(tmp_path):
    async with file_client(tmp_path, text_with(tmp_path)) as (c, _):
        cfg = await get_config(c)
        assert "synced" not in cfg
        body = {**PLAIN, "upstream": "http://new.test"}
        r = await jput(c, "/api/v1/config/services/plain", body, cfg["revision"])
        assert r.status_code == 200 and r.json()["synced"] is True
        # A write that leaves the bytes alone has nothing to sync.
        r = await jput(c, "/api/v1/config/services/plain", body, r.json()["revision"])
        assert r.status_code == 200 and r.json()["synced"] is True


@contextlib.contextmanager
def unblock_fifo(path):
    """If a read of the FIFO at `path` blocks (the bug under test), end it
    after a while with EOF, so the test fails instead of hanging."""
    stop = threading.Event()

    def writer():
        if stop.wait(2):
            return
        while not stop.is_set():
            try:
                os.close(os.open(path, os.O_WRONLY | os.O_NONBLOCK))
            except OSError:  # no reader yet, or not a FIFO
                stop.wait(0.05)

    t = threading.Thread(target=writer, daemon=True)
    t.start()
    try:
        yield
    finally:
        stop.set()
        t.join(5)


@pytest.mark.parametrize("kind", ["fifo", "directory"])
async def test_a_config_path_that_is_no_longer_a_file_is_412(
    tmp_path, monkeypatch, kind
):
    """Repointed to a FIFO or a directory while a write prepares: a 412 that
    neither blocks the event loop on the FIFO nor raises on the directory."""
    path = tmp_path / "hestia.yml"
    async with file_client(tmp_path, text_with(tmp_path)) as (c, app):
        rt = app.state.runtime
        cfg = await get_config(c)
        body = {**PLAIN, "upstream": "http://new.test"}
        with held_render(monkeypatch) as (entered, release):
            put = asyncio.create_task(
                jput(c, "/api/v1/config/services/plain", body, cfg["revision"])
            )
            await until(entered)
            path.unlink()
            if kind == "fifo":
                os.mkfifo(path)
            else:
                path.mkdir()
            release.set()
            with unblock_fifo(path):
                r = await put
        assert r.status_code == 412 and r.json()["kind"] == "stale_revision"
        assert r.json()["revision"] is None
        assert not temp_files(tmp_path)
        assert rt.registry.revision == cfg["revision"]
        # Reading or writing it now is refused, without blocking either.
        with unblock_fifo(path):
            r = await c.get("/api/v1/config")
        assert r.status_code == 422 and r.json()["kind"] == "invalid_config"
        with unblock_fifo(path):
            r = await jput(c, "/api/v1/config/services/plain", body, cfg["revision"])
        assert r.status_code == 422 and r.json()["kind"] == "invalid_config"


async def test_a_chmod_while_the_write_stages_is_kept(tmp_path, monkeypatch):
    path = tmp_path / "hestia.yml"
    async with file_client(tmp_path, text_with(tmp_path)) as (c, _):
        path.chmod(0o644)
        cfg = await get_config(c)
        body = {**PLAIN, "upstream": "http://new.test"}
        with held_render(monkeypatch) as (entered, release):
            put = asyncio.create_task(
                jput(c, "/api/v1/config/services/plain", body, cfg["revision"])
            )
            await until(entered)
            path.chmod(0o600)
            release.set()
            r = await put
        assert r.status_code == 200, r.text
        assert "http://new.test" in path.read_text()
        assert stat.S_IMODE(path.stat().st_mode) == 0o600


async def test_a_directory_swapped_while_staging_is_412_without_leftovers(
    tmp_path, monkeypatch
):
    """The write works through the directory it read from: swapped for
    another (holding the very same file), it's refused, and the temp file
    staged in the old one is removed."""
    text = text_with(tmp_path)
    conf, old = tmp_path / "conf", tmp_path / "conf.old"
    conf.mkdir()
    (tmp_path / "hestia.yml").symlink_to("conf/hestia.yml")
    async with file_client(tmp_path, text) as (c, app):
        cfg = await get_config(c)
        real_fsync = os.fsync

        def fsync(fd):  # staging: the temp file exists by now
            real_fsync(fd)
            if not old.exists():
                conf.rename(old)
                conf.mkdir()
                os.link(old / "hestia.yml", conf / "hestia.yml")

        monkeypatch.setattr(os, "fsync", fsync)
        body = {**PLAIN, "upstream": "http://new.test"}
        r = await jput(c, "/api/v1/config/services/plain", body, cfg["revision"])
        monkeypatch.undo()
        assert r.status_code == 412 and r.json()["kind"] == "stale_revision"
        assert not temp_files(old) and not temp_files(conf)
        assert (conf / "hestia.yml").read_text() == text
        assert app.state.runtime.registry.revision == cfg["revision"]


async def test_startup_sweeps_stale_temp_files(tmp_path):
    conf = tmp_path / "conf"
    conf.mkdir()
    (tmp_path / "hestia.yml").symlink_to("conf/hestia.yml")
    stale = [conf / ".hestia.yml.ab12_xyz.tmp", conf / ".hestia.yml.k3zpq0w9.tmp"]
    for p in stale:
        p.write_text("left over")
    victim = tmp_path / "victim"
    victim.write_text("kept")
    kept = [
        conf / ".hestia.yml.short.tmp",
        conf / ".other.yml.ab12_xyz.tmp",
        conf / ".hestia.yml.ab12_xyz.tmp.bak",
        tmp_path / ".hestia.yml.ab12_xyz.tmp",  # not where the file is
    ]
    for p in kept:
        p.write_text("not ours")
    link = conf / ".hestia.yml.linkname.tmp"
    link.symlink_to(victim)
    folder = conf / ".hestia.yml.dirname0.tmp"
    folder.mkdir()
    async with file_client(tmp_path, text_with(tmp_path)) as (c, _):
        assert not any(p.exists() for p in stale)
        assert all(p.read_text() == "not ours" for p in kept)
        assert link.is_symlink() and victim.read_text() == "kept"
        assert folder.is_dir()
        assert (await c.get("/api/v1/config")).status_code == 200


async def test_abandoned_writes_hold_a_bounded_number_of_threads(tmp_path, monkeypatch):
    """Writes cancelled while a stuck fsync holds their thread: the threads
    stay within the pool's bound, and the next write waits for one to end."""

    def live() -> int:
        return sum(t.name == "hestia-config-io" for t in threading.enumerate())

    text = text_with(tmp_path)
    async with file_client(tmp_path, text) as (c, app):
        rt = app.state.runtime
        cfg = await get_config(c)
        io = app.state.admin.state.config_io
        bound = io.size
        release, real_fsync = threading.Event(), os.fsync

        def fsync(fd):
            if not release.wait(10):
                raise AssertionError("a held fsync was never released")
            return real_fsync(fd)

        monkeypatch.setattr(os, "fsync", fsync)
        try:
            for i in range(bound + 2):
                body = {**PLAIN, "upstream": f"http://new{i}.test"}
                write = asyncio.create_task(
                    config_store.apply_edit(
                        rt,
                        f'"{cfg["revision"]}"',
                        lambda s, body=body: {**s, "plain": body},
                        io=io,
                    )
                )
                await asyncio.sleep(0.2)
                assert not write.done()
                write.cancel()
                with pytest.raises(asyncio.CancelledError):
                    await write
                assert live() <= bound
        finally:
            release.set()
        monkeypatch.undo()
        for _ in range(500):
            if not live() and not temp_files(tmp_path):
                break
            await asyncio.sleep(0.01)
        assert not live() and not temp_files(tmp_path)
        assert file_bytes(tmp_path) == text.encode()
        r = await jput(c, "/api/v1/config/services/plain", PLAIN, cfg["revision"])
        assert r.status_code == 200, r.text
