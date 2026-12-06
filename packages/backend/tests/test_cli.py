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
