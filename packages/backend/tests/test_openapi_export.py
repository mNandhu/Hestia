import json

from hestia.cli import main


def test_committed_openapi_is_current():
    assert main(["openapi", "--check"]) == 0


def test_openapi_export_is_deterministic(tmp_path, monkeypatch, capsys):
    output = tmp_path / "schema.json"
    monkeypatch.chdir(tmp_path)
    (tmp_path / "hestia.yml").write_text("invalid registry YAML [")
    (tmp_path / ".env").write_text("HESTIA_MAX_COMMANDS=invalid\n")
    monkeypatch.setenv("HESTIA_PORT", "invalid")
    args = ["openapi", "--output", str(output)]

    assert main([*args, "--check"]) == 1
    assert not output.exists()
    assert main(args) == 0
    data = output.read_bytes()
    schema = json.loads(data)
    assert data == (json.dumps(schema, indent=2, sort_keys=True) + "\n").encode()
    assert schema["paths"]["/api/v1/metrics"]["get"]["operationId"] == "get_metrics"
    assert all(not path.startswith("/services") for path in schema["paths"])
    assert main(args) == 0
    assert output.read_bytes() == data
    assert main([*args, "--check"]) == 0

    stale = data + b"\n"
    output.write_bytes(stale)
    capsys.readouterr()
    assert main([*args, "--check"]) == 1
    assert "stale" in capsys.readouterr().err
    assert output.read_bytes() == stale
