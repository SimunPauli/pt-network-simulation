"""Config validation: every key is named when it is wrong or missing."""
import copy
import json

import pytest

from conftest import read_config
from pt_network_simulation import config as config_module
from pt_network_simulation.config import (ALTERNATIVE_KEYS, ConfigError, find_config_errors,
	load_config, summarize_config, validate_config)


@pytest.fixture
def example():
	return read_config()


def errors_after(config, change):
	config = copy.deepcopy(config)
	change(config)
	return find_config_errors(config)


def test_the_shipped_example_config_is_valid(example):
	assert find_config_errors(example) == []
	assert validate_config(example) is example


def test_the_alternative_keys_match_the_implementation():
	from pt_network_simulation.choice_set.generate_alternatives import ALTERNATIVE_KEYS as implemented
	assert set(ALTERNATIVE_KEYS) == set(implemented)


@pytest.mark.parametrize("change,expected", [
	(lambda c: c.pop("request"), "request: missing or not an object"),
	(lambda c: c["request"].pop("otp_url"), "request.otp_url: missing"),
	(lambda c: c["request"].update(otp_url="localhost:8080/otp"), "request.otp_url: must start with http"),
	(lambda c: c["request"].update(max_itinerary_candidates=0), "request.max_itinerary_candidates: must be >= 1"),
	(lambda c: c["request"].update(request_timeout=0), "request.request_timeout: must be > 0"),
	(lambda c: c["choice_set"].update(search_window="PT0M"), "choice_set.search_window: must be positive"),
	(lambda c: c["choice_set"].update(search_window="PT-5M"), "choice_set.search_window: must be positive"),
	(lambda c: c["choice_set"].update(search_window="half an hour"), "choice_set.search_window: not an ISO 8601 duration"),
	(lambda c: c["choice_set"].update(debug_profile="ALL"), "choice_set.debug_profile: must be one of"),
	(lambda c: c["choice_set"].update(alternative_key="route"), "choice_set.alternative_key: must be one of"),
])
def test_broken_settings_are_reported_with_their_path(example, change, expected):
	errors = errors_after(example, change)
	assert any(expected in error for error in errors), errors


def test_a_zero_sized_exclusion_round_is_refused(example):
	errors = errors_after(example,
		lambda c: c["choice_set"]["exclude_stops"]["steps"][0].update(stops_per_round=0))
	assert any("choice_set.exclude_stops.steps[0].stops_per_round: must be >= 1" in error for error in errors)


def test_a_missing_action_round_key_is_named(example):
	errors = errors_after(example, lambda c: c["choice_set"]["exclude_routes"]["steps"][0].pop("routes_per_round"))
	assert any("choice_set.exclude_routes.steps[0].routes_per_round: missing" in error for error in errors)


def test_a_reversed_cost_range_is_refused(example):
	errors = errors_after(example, lambda c: c["choice_set"]["random_costs"].update(wait_reluctance=[4, 1]))
	assert any("min 4 is above max 1" in error for error in errors)


def test_a_non_positive_log_uniform_minimum_is_refused(example):
	errors = errors_after(example, lambda c: c["choice_set"]["random_costs"].update(transit_reluctance=[0, 5]))
	assert any("choice_set.random_costs.transit_reluctance[0]: must be > 0" in error for error in errors)


def test_a_wrong_random_cost_type_is_refused(example):
	errors = errors_after(example, lambda c: c["choice_set"]["random_costs"].update(rounds="5"))
	assert any("choice_set.random_costs.rounds: must be an integer" in error for error in errors)


def test_an_empty_modes_entry_is_refused(example):
	errors = errors_after(example, lambda c: c["choice_set"].update(only_modes=[[]]))
	assert any("choice_set.only_modes[0]: must be a non-empty list" in error for error in errors)


def test_a_lowercase_mode_is_refused(example):
	errors = errors_after(example, lambda c: c["choice_set"].update(only_modes=[["bus"]]))
	assert any("'bus' is not an OTP transit mode name" in error for error in errors)


def test_an_unknown_targeted_chain_is_refused(example):
	errors = errors_after(example, lambda c: c["choice_set"].update(exclude_targeted={"everything": 2}))
	assert any("choice_set.exclude_targeted.everything: must be one of" in error for error in errors)


def test_a_negative_targeted_round_count_is_refused(example):
	errors = errors_after(example, lambda c: c["choice_set"]["exclude_targeted"].update(all=-1))
	assert any("choice_set.exclude_targeted.all: must be >= 0" in error for error in errors)


def test_an_unknown_fixed_cost_key_is_refused(example):
	errors = errors_after(example, lambda c: c["choice_set"].update(fixed_costs=[{"walk_reluctance": 2, "foo": 1}]))
	assert any("unknown key(s) foo" in error for error in errors)


def test_a_per_mode_transit_reluctance_is_checked(example):
	errors = errors_after(example, lambda c: c["choice_set"].update(
		fixed_costs=[{"transit_reluctance": {"BUS": 0, "rail": 2}}]))
	assert any("transit_reluctance.BUS: must be > 0" in error for error in errors)
	assert any("'rail' is not an OTP transit mode name" in error for error in errors)


def test_zero_workers_is_refused(example):
	errors = errors_after(example, lambda c: c.update(run={"max_workers": 0}))
	assert any("run.max_workers: must be >= 1" in error for error in errors)


def test_every_problem_is_collected_not_just_the_first(example):
	config = copy.deepcopy(example)
	del config["request"]["otp_url"]
	config["choice_set"]["alternative_key"] = "nope"
	config["choice_set"]["random_costs"]["rounds"] = -1
	errors = find_config_errors(config)
	assert len(errors) == 3


def test_validate_config_raises_with_every_error(example):
	config = copy.deepcopy(example)
	del config["choice_set"]["search_window"]
	with pytest.raises(ConfigError) as raised:
		validate_config(config)
	assert "choice_set.search_window: missing" in str(raised.value)
	assert raised.value.errors


def test_load_config_reads_and_validates(written_config, example):
	path = written_config(example)
	assert load_config(path) == example


def test_load_config_names_a_missing_file(tmp_path):
	with pytest.raises(ConfigError, match="cannot read the config file"):
		load_config(tmp_path / "absent.json")


def test_load_config_reports_a_json_error_position(tmp_path):
	broken = tmp_path / "broken.json"
	broken.write_text('{"request": ', encoding="utf-8")
	with pytest.raises(ConfigError, match="not valid JSON"):
		load_config(broken)


def test_summarize_config_counts_the_queries(example):
	summary = summarize_config(example)
	rounds = summary["rounds"]
	assert rounds == {"stops": 8, "routes": 8, "fixed_costs": 0, "random_costs": 5,
		"only_modes": 2, "targeted": 15}
	# plain query + direct walk + every round
	assert summary["queries_per_trip"] == 2 + 8 + 8 + 0 + 5 + 2 + 15
	assert summary["max_workers"] == 4
	assert summary["debug_profile"] == "LIST_ALL"


def test_summarize_config_defaults_a_missing_worker_count(example):
	example.pop("run")
	assert summarize_config(example)["max_workers"] == 1


def test_a_config_without_choice_set_reports_the_section_name():
	errors = find_config_errors({"request": {}})
	assert any(error.startswith("choice_set: missing or not an object") for error in errors)


def test_a_non_object_config_is_refused():
	assert find_config_errors([]) == ["config: must be a JSON object, got list"]
