"""Shared fixtures: the example config, a fake OTP transport, a JSON config file on disk."""
import json
import sys
from pathlib import Path

import pytest

TESTS_DIR = Path(__file__).resolve().parent
if str(TESTS_DIR) not in sys.path:
	sys.path.insert(0, str(TESTS_DIR))

CONFIG_PATH = TESTS_DIR.parent / "config.example.json"


def read_config():
	with open(CONFIG_PATH, encoding="utf-8") as file:
		return json.load(file)


@pytest.fixture
def config():
	"""The example config the README points at, freshly loaded so tests cannot leak edits."""
	return read_config()


@pytest.fixture
def written_config(tmp_path):
	"""Write a config dict to a JSON file; returns its path."""
	def write(config, name="config.json"):
		path = tmp_path / name
		path.write_text(json.dumps(config), encoding="utf-8")
		return path
	return write


@pytest.fixture
def fake_otp(monkeypatch):
	"""Replace client.get_response; returns (calls, install).

	install(handler) takes either a payload or a callable(variables) -> payload.
	"""
	calls = []

	def install(handler):
		def get_response(url, query, variables, timeout=60):
			calls.append({"url": url, "query": query, "variables": variables})
			return handler(variables) if callable(handler) else handler
		monkeypatch.setattr("pt_network_simulation.otp.client.get_response", get_response)
		return calls

	return calls, install
