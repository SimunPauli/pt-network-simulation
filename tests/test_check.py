"""The config check command: exit codes, output and the optional OTP probe."""
import json

import pytest

from pt_network_simulation import check
from pt_network_simulation.otp import client
from pt_network_simulation.otp.errors import OtpConnectionError


def test_a_valid_config_exits_zero_and_summarizes(written_config, config, capsys):
	exit_code = check.main([str(written_config(config))])
	out = capsys.readouterr().out
	assert exit_code == 0
	assert "config OK" in out
	assert "40 OTP queries per trip" in out
	assert "routes_stops" in out


def test_the_json_output_is_machine_readable(written_config, config, capsys):
	path = written_config(config)
	assert check.main([str(path), "--json"]) == 0
	payload = json.loads(capsys.readouterr().out)
	assert payload["ok"] is True
	assert payload["errors"] == []
	assert payload["summary"]["queries_per_trip"] == 40


def test_an_invalid_config_exits_two(written_config, config, capsys):
	config["choice_set"]["alternative_key"] = "nope"
	path = written_config(config)
	assert check.main([str(path)]) == 2
	captured = capsys.readouterr()
	assert "alternative_key" in captured.err
	assert captured.out == ""


def test_an_invalid_config_reports_in_json(written_config, config, capsys):
	config["request"].pop("otp_url")
	assert check.main([str(written_config(config)), "--json"]) == 2
	payload = json.loads(capsys.readouterr().out)
	assert payload["ok"] is False
	assert any("otp_url" in error for error in payload["errors"])


def test_a_probe_that_reaches_otp_exits_zero(written_config, config, capsys, monkeypatch):
	monkeypatch.setattr(client, "get_response", lambda *args, **kwargs: {"data": {"__typename": "Query"}})
	assert check.main([str(written_config(config)), "--probe"]) == 0
	out = capsys.readouterr().out
	assert "root type Query" in out


def test_a_probe_that_cannot_reach_otp_exits_one(written_config, config, capsys, monkeypatch):
	def refuse(*args, **kwargs):
		raise OtpConnectionError("OTP request to http://localhost:8080/otp/gtfs/v1 failed: refused")

	monkeypatch.setattr(client, "get_response", refuse)
	assert check.main([str(written_config(config)), "--probe"]) == 1
	out = capsys.readouterr().out
	assert "refused" in out


def test_the_console_script_entry_point_is_callable():
	assert callable(check.main)
	parser = check.build_parser()
	assert parser.prog.startswith("python -m pt_network_simulation.check")
