import pytest

from hestia import cli


@pytest.mark.parametrize(
    "args, expected",
    [([], 8111), (["serve"], 8111), (["serve", "--port", "0"], 0)],
)
def test_proxy_port_uses_cli_override(tmp_path, monkeypatch, args, expected):
    config = tmp_path / "hestia.yml"
    config.write_text("services: {}\n")
    monkeypatch.setenv("HESTIA_CONFIG_FILE", str(config))
    monkeypatch.setenv("HESTIA_PORT", "8111")
    monkeypatch.setenv("HESTIA_API_KEY", "test-key")
    chosen_ports = []

    async def serve(app, *, proxy, admin):
        chosen_ports.append(proxy[1])

    monkeypatch.setattr(cli, "serve_listeners", serve)
    assert cli.main(args) == 0
    assert chosen_ports == [expected]


@pytest.mark.parametrize(
    "args, expected",
    [(["serve"], 8112), (["serve", "--admin-port", "8113"], 8113)],
)
def test_admin_port_uses_cli_override(tmp_path, monkeypatch, args, expected):
    config = tmp_path / "hestia.yml"
    config.write_text("services: {}\n")
    monkeypatch.setenv("HESTIA_CONFIG_FILE", str(config))
    monkeypatch.setenv("HESTIA_ADMIN_PORT", "8112")
    monkeypatch.setenv("HESTIA_API_KEY", "test-key")
    chosen = []

    async def serve(app, *, proxy, admin):
        reserved = app.state.runtime.reserved_ports()
        chosen.append((admin[1], reserved[admin[1]]))

    monkeypatch.setattr(cli, "serve_listeners", serve)
    assert cli.main(args) == 0
    assert chosen == [(expected, "the dashboard")]


def test_trusted_proxies_setting_parses_ips_and_networks(monkeypatch):
    from ipaddress import ip_network

    from hestia.core.config import Settings

    monkeypatch.setenv("HESTIA_TRUSTED_PROXIES", " 10.0.0.1, 100.64.0.0/10 ,::1,")
    assert Settings().trusted_proxies == (
        ip_network("10.0.0.1/32"),
        ip_network("100.64.0.0/10"),
        ip_network("::1/128"),
    )
    monkeypatch.delenv("HESTIA_TRUSTED_PROXIES")
    assert Settings().trusted_proxies == ()


@pytest.mark.parametrize("value", ["nope", "10.0.0.1, 300.0.0.0/8", "10.0.0.0/33"])
def test_invalid_trusted_proxies_fail_startup_with_a_clear_error(
    tmp_path, monkeypatch, capsys, value
):
    config = tmp_path / "hestia.yml"
    config.write_text("services: {}\n")
    monkeypatch.setenv("HESTIA_CONFIG_FILE", str(config))
    monkeypatch.setenv("HESTIA_API_KEY", "test-key")
    monkeypatch.setenv("HESTIA_TRUSTED_PROXIES", value)
    assert cli.main(["serve"]) == 2
    err = capsys.readouterr().err
    assert "HESTIA_TRUSTED_PROXIES" in err and "Traceback" not in err
