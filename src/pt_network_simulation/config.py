"""Validation of the JSON config that drives a run.

A typo in a key used to surface as a ``KeyError`` from the middle of a trip, or worse, as
a silently ignored setting. ``validate_config`` reports every problem with the dotted path
of the key, and ``python -m pt_network_simulation.check`` prints them without touching OTP.
"""
import json
import re
from pathlib import Path

import pandas as pd

# What makes two itineraries the same alternative (generate_alternatives.ALTERNATIVE_KEYS)
ALTERNATIVE_KEYS = ("routes", "routes_stops", "trip")

# OTP's itinerary filter debug profiles
DEBUG_PROFILES = ("LIST_ALL", "OFF", "LIMIT_TO_SEARCH_WINDOW", "LIMIT_TO_NUMBER_OF_ITINERARIES")

# Generalized-cost arguments a fixed_costs entry may set
COST_KEYS = ("walk_reluctance", "wait_reluctance", "transit_reluctance", "transfer_cost")

# Chains of exclude_targeted: which routes of the fastest itinerary to peel off
TARGETED_CHAINS = ("all", "first", "last")

# An OTP transit mode name
MODE = re.compile(r"^[A-Z][A-Z0-9_]*$")

REQUEST_KEYS = ("otp_url", "max_itinerary_candidates", "request_timeout")
CHOICE_SET_KEYS = ("search_window", "alternative_key", "exclude_stops", "exclude_routes",
	"fixed_costs", "random_costs", "only_modes", "exclude_targeted")


class ConfigError(ValueError):
	"""An invalid config; the message lists every problem found."""

	def __init__(self, message, errors=None):
		super().__init__(message)
		self.errors = list(errors or [])


def load_config(path):
	"""The JSON config at path, validated. An unreadable, malformed or invalid file raises ConfigError."""
	try:
		text = Path(path).expanduser().read_text(encoding="utf-8")
	except OSError as exc:
		raise ConfigError(f"{path}: cannot read the config file ({exc.strerror})") from exc
	try:
		config = json.loads(text)
	except json.JSONDecodeError as exc:
		raise ConfigError(f"{path}: not valid JSON ({exc.msg} at line {exc.lineno}, column {exc.colno})") from exc
	validate_config(config)
	return config


def validate_config(config):
	"""Raise ConfigError naming every invalid or missing key; returns config unchanged."""
	errors = find_config_errors(config)
	if errors:
		problems = "\n".join(f"  - {error}" for error in errors)
		raise ConfigError(f"invalid config ({len(errors)} problem(s)):\n{problems}", errors)
	return config


def find_config_errors(config):
	"""Every problem with config, as "dotted.path: what is wrong" strings."""
	errors = []
	if not isinstance(config, dict):
		return [f"config: must be a JSON object, got {type(config).__name__}"]

	request = _section(config, "request", errors)
	choice_set = _section(config, "choice_set", errors)

	if request is not None:
		_check_url(request.get("otp_url"), "request.otp_url", errors)
		_check_int(request.get("max_itinerary_candidates"), "request.max_itinerary_candidates", errors, minimum=1)
		_check_number(request.get("request_timeout"), "request.request_timeout", errors, minimum=0, exclusive=True)
		if "print_query" in request and not isinstance(request["print_query"], bool):
			errors.append(f"request.print_query: must be true or false, got {request['print_query']!r}")

	if choice_set is not None:
		_check_search_window(choice_set.get("search_window"), errors)
		_check_debug_profile(choice_set.get("debug_profile"), errors)
		_check_alternative_key(choice_set.get("alternative_key"), errors)
		_check_exclusions(choice_set.get("exclude_stops"), "choice_set.exclude_stops", "stops_per_round", errors)
		_check_exclusions(choice_set.get("exclude_routes"), "choice_set.exclude_routes", "routes_per_round", errors)
		_check_fixed_costs(choice_set.get("fixed_costs"), errors)
		_check_random_costs(choice_set.get("random_costs"), errors)
		_check_only_modes(choice_set.get("only_modes"), errors)
		_check_targeted(choice_set.get("exclude_targeted"), errors)

	if "run" in config:
		run = config["run"]
		if not isinstance(run, dict):
			errors.append(f"run: must be an object, got {type(run).__name__}")
		elif "max_workers" in run:
			_check_int(run["max_workers"], "run.max_workers", errors, minimum=1)

	return errors


def summarize_config(config):
	"""How many queries a trip will make and what it searches, for the check command's output."""
	request, choice_set = config["request"], config["choice_set"]
	rounds = {"stops": 0, "routes": 0, "fixed_costs": len(choice_set["fixed_costs"]),
		"random_costs": choice_set["random_costs"].get("rounds", 0), "only_modes": len(choice_set["only_modes"]),
		"targeted": sum(choice_set["exclude_targeted"].values())}
	for step in choice_set["exclude_stops"].get("steps", []):
		rounds["stops"] += step.get("rounds", 0)
	for step in choice_set["exclude_routes"].get("steps", []):
		rounds["routes"] += step.get("rounds", 0)
	return {
		"otp_url": request["otp_url"],
		"request_timeout": request["request_timeout"],
		"max_itinerary_candidates": request["max_itinerary_candidates"],
		"search_window": choice_set["search_window"],
		"alternative_key": choice_set["alternative_key"],
		"debug_profile": choice_set.get("debug_profile", "LIST_ALL"),
		"rounds": rounds,
		# The plain query, the direct-walk query, and every re-query round
		"queries_per_trip": 2 + sum(rounds.values()),
		"max_workers": config.get("run", {}).get("max_workers", 1),
	}


def _section(config, key, errors):
	value = config.get(key)
	if not isinstance(value, dict):
		errors.append(f"{key}: missing or not an object (keys: {', '.join(config) or 'none'})")
		return None
	missing = [name for name in (REQUEST_KEYS if key == "request" else CHOICE_SET_KEYS) if name not in value]
	for name in missing:
		errors.append(f"{key}.{name}: missing")
	return value


def _check_url(value, path, errors):
	if not isinstance(value, str) or not value:
		errors.append(f"{path}: must be a URL string, got {value!r}")
	elif not value.startswith(("http://", "https://")):
		errors.append(f"{path}: must start with http:// or https://, got {value!r}")


def _check_int(value, path, errors, minimum=None):
	if isinstance(value, bool) or not isinstance(value, int):
		errors.append(f"{path}: must be an integer, got {value!r}")
		return False
	if minimum is not None and value < minimum:
		errors.append(f"{path}: must be >= {minimum}, got {value}")
		return False
	return True


def _check_number(value, path, errors, minimum=None, exclusive=False):
	if isinstance(value, bool) or not isinstance(value, (int, float)) or pd.isna(value):
		errors.append(f"{path}: must be a number, got {value!r}")
		return False
	if minimum is not None and (value <= minimum if exclusive else value < minimum):
		comparison = f"> {minimum}" if exclusive else f">= {minimum}"
		errors.append(f"{path}: must be {comparison}, got {value}")
		return False
	return True


def _check_search_window(value, errors):
	if not isinstance(value, str):
		errors.append(f"choice_set.search_window: must be an ISO 8601 duration string, got {value!r}")
		return
	try:
		delta = pd.Timedelta(value)
	except (ValueError, TypeError):
		errors.append(f"choice_set.search_window: not an ISO 8601 duration, got {value!r} (e.g. 'PT60M')")
		return
	if delta <= pd.Timedelta(0):
		errors.append(f"choice_set.search_window: must be positive, got {value!r}")


def _check_debug_profile(value, errors):
	if value is not None and value not in DEBUG_PROFILES:
		errors.append(f"choice_set.debug_profile: must be one of {', '.join(DEBUG_PROFILES)}, got {value!r}")


def _check_alternative_key(value, errors):
	if value not in ALTERNATIVE_KEYS:
		errors.append(f"choice_set.alternative_key: must be one of {', '.join(ALTERNATIVE_KEYS)}, got {value!r}")


def _check_exclusions(section, path, per_round_key, errors):
	if not isinstance(section, dict):
		errors.append(f"{path}: must be an object with 'steps' and 'seed', got {type(section).__name__}")
		return
	_check_int(section.get("seed"), f"{path}.seed", errors)
	steps = section.get("steps")
	if not isinstance(steps, list):
		errors.append(f"{path}.steps: must be a list, got {type(steps).__name__}")
		return
	for index, step in enumerate(steps):
		step_path = f"{path}.steps[{index}]"
		if not isinstance(step, dict):
			errors.append(f"{step_path}: must be an object, got {type(step).__name__}")
			continue
		_check_int(step.get("rounds"), f"{step_path}.rounds", errors)
		if per_round_key not in step:
			errors.append(f"{step_path}.{per_round_key}: missing")
		else:
			_check_int(step[per_round_key], f"{step_path}.{per_round_key}", errors, minimum=1)


def _check_fixed_costs(entries, errors):
	if not isinstance(entries, list):
		errors.append(f"choice_set.fixed_costs: must be a list, got {type(entries).__name__}")
		return
	for index, entry in enumerate(entries):
		entry_path = f"choice_set.fixed_costs[{index}]"
		if not isinstance(entry, dict):
			errors.append(f"{entry_path}: must be an object, got {type(entry).__name__}")
			continue
		unknown = sorted(set(entry) - set(COST_KEYS))
		if unknown:
			errors.append(f"{entry_path}: unknown key(s) {', '.join(unknown)}; allowed: {', '.join(COST_KEYS)}")
		if "walk_reluctance" in entry:
			_check_number(entry["walk_reluctance"], f"{entry_path}.walk_reluctance", errors, minimum=0)
		if "wait_reluctance" in entry:
			_check_number(entry["wait_reluctance"], f"{entry_path}.wait_reluctance", errors, minimum=0, exclusive=True)
		if "transfer_cost" in entry:
			_check_number(entry["transfer_cost"], f"{entry_path}.transfer_cost", errors, minimum=0)
		if "transit_reluctance" in entry:
			_check_transit_reluctance(entry["transit_reluctance"], f"{entry_path}.transit_reluctance", errors)


def _check_transit_reluctance(value, path, errors):
	if isinstance(value, dict):
		if not value:
			errors.append(f"{path}: must name at least one transit mode")
		for mode, reluctance in value.items():
			if not MODE.match(str(mode)):
				errors.append(f"{path}: {mode!r} is not an OTP transit mode name")
			_check_number(reluctance, f"{path}.{mode}", errors, minimum=0, exclusive=True)
	else:
		_check_number(value, path, errors, minimum=0, exclusive=True)


def _check_random_costs(section, errors):
	if not isinstance(section, dict):
		errors.append(f"choice_set.random_costs: must be an object, got {type(section).__name__}")
		return
	_check_int(section.get("rounds"), "choice_set.random_costs.rounds", errors)
	_check_int(section.get("seed"), "choice_set.random_costs.seed", errors)
	for key, integer in (("walk_reluctance", True), ("wait_reluctance", False),
			("transit_reluctance", False), ("transfer_cost", False)):
		if key not in section:
			errors.append(f"choice_set.random_costs.{key}: missing")
			continue
		_check_range(section[key], f"choice_set.random_costs.{key}", errors,
			integer=integer, positive=key in ("wait_reluctance", "transit_reluctance"))


def _check_range(value, path, errors, integer=False, positive=False):
	"""A [min, max] range: two numbers, min <= max, and min above 0 for log-uniform draws."""
	if not isinstance(value, (list, tuple)) or len(value) != 2:
		errors.append(f"{path}: must be a [min, max] pair, got {value!r}")
		return
	low, high = value
	if integer:
		low_ok = _check_int(low, f"{path}[0]", errors, minimum=1 if positive else 0)
		high_ok = _check_int(high, f"{path}[1]", errors)
	else:
		low_ok = _check_number(low, f"{path}[0]", errors, minimum=0, exclusive=positive)
		high_ok = _check_number(high, f"{path}[1]", errors)
	if low_ok and high_ok and low > high:
		errors.append(f"{path}: min {low} is above max {high}")


def _check_only_modes(entries, errors):
	if not isinstance(entries, list):
		errors.append(f"choice_set.only_modes: must be a list of mode lists, got {type(entries).__name__}")
		return
	for index, modes in enumerate(entries):
		entry_path = f"choice_set.only_modes[{index}]"
		if not isinstance(modes, list) or not modes:
			errors.append(f"{entry_path}: must be a non-empty list of OTP transit modes, got {modes!r}")
			continue
		for mode in modes:
			if not isinstance(mode, str) or not MODE.match(mode):
				errors.append(f"{entry_path}: {mode!r} is not an OTP transit mode name")


def _check_targeted(section, errors):
	if not isinstance(section, dict):
		errors.append(f"choice_set.exclude_targeted: must be an object, got {type(section).__name__}")
		return
	for chain, rounds in section.items():
		if chain not in TARGETED_CHAINS:
			errors.append(f"choice_set.exclude_targeted.{chain}: must be one of {', '.join(TARGETED_CHAINS)}")
		else:
			_check_int(rounds, f"choice_set.exclude_targeted.{chain}", errors, minimum=0)
