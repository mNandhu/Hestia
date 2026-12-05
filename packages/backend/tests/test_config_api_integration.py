"""`/api/v1/config` through the management app, against a real `hestia.yml`:
revisions, tiers, validation, D19 hot-swap, events, history."""

import asyncio
import errno
import os
import stat

import pytest
import yaml
from config_app import (
    file_client,
    gated_upstream,
    jdelete,
    jput,
    services_yaml,
    settle_boot,
)

from hestia.services.registry import FIELD_TIERS, config_revision

from command_service import Marker, wait_for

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
        assert set(body["errors"]) == {"Bad", "typo", "noenv"}
        assert "NOT_SET_HERE" in body["errors"]["noenv"]

        r = await jput(
            c, "/api/v1/config/services/x", {"upstream": "nope"}, cfg["revision"]
        )
        assert r.status_code == 422 and set(r.json()["errors"]) == {"x"}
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
        assert old.lifecycle.relinquished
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
        r = await jdelete(c, "/api/v1/config/services/plain", cfg["revision"])
        assert r.status_code == 200
        assert rt.instance("plain") is None and inst.lifecycle.relinquished

        gate.set()
        r = await asyncio.wait_for(streaming, 5)
        assert r.status_code == 200 and r.text == "first last"
        assert inst.lifecycle.in_flight == 0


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

        def replace(src, dst):
            if fault == "replace" and str(dst) == str(path):
                raise OSError(errno.EIO, "injected")
            return real_replace(src, dst)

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
                assert r.status_code == 200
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
        # Rebound, not rebuilt: the probe reads the path from the live service.
        assert app.state.runtime.instance("plain") is inst
        assert inst.health._service.health_path == "/ok"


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
