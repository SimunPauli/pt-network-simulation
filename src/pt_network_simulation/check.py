"""Check a config before a run: ``python -m pt_network_simulation.check config.json``.

Validates every key (naming the ones at fault), prints what a trip will query, and with
``--probe`` asks OTP for its root type so a wrong ``request.otp_url`` is caught here
instead of at the first trip.

Exit codes: 0 valid (and reachable, with --probe), 2 invalid config, 1 OTP unreachable.
"""
import argparse
import json
import sys

from . import otp
from .config import ConfigError, load_config, summarize_config
from .otp.errors import OtpError


def build_parser():
	parser = argparse.ArgumentParser(
		prog="python -m pt_network_simulation.check",
		description="Validate a pt-network-simulation config file.")
	parser.add_argument("config", help="path to the JSON config (see config.example.json)")
	parser.add_argument("--probe", action="store_true",
		help="also query OTP's GraphQL endpoint to check it answers")
	parser.add_argument("--timeout", type=float, default=10.0,
		help="probe timeout in seconds (default 10)")
	parser.add_argument("--json", action="store_true", help="print the result as JSON")
	return parser


def probe_otp(url, timeout=10.0):
	"""(reachable, message) for the GraphQL endpoint at url."""
	try:
		response = otp.client.get_response(url, "{ __typename }", {}, timeout=timeout)
	except OtpError as exc:
		return False, str(exc)
	root = (response.get("data") or {}).get("__typename")
	return True, f"OTP answered, root type {root}" if root else "OTP answered"


def format_summary(path, summary):
	rounds = summary["rounds"]
	return "\n".join([
		f"config OK: {path}",
		f"  OTP: {summary['otp_url']} (timeout {summary['request_timeout']} s, "
		f"at most {summary['max_itinerary_candidates']} itineraries per query)",
		f"  search window {summary['search_window']} around depart_dt, "
		f"alternative key {summary['alternative_key']}, debug profile {summary['debug_profile']}",
		f"  re-query rounds: stops {rounds['stops']}, routes {rounds['routes']}, "
		f"fixed costs {rounds['fixed_costs']}, random costs {rounds['random_costs']}, "
		f"only modes {rounds['only_modes']}, targeted {rounds['targeted']}",
		f"  {summary['queries_per_trip']} OTP queries per trip "
		f"(plain + direct walk + rounds), {summary['max_workers']} trip(s) at a time",
	])


def main(argv=None):
	args = build_parser().parse_args(argv)
	try:
		config = load_config(args.config)
	except ConfigError as exc:
		if args.json:
			print(json.dumps({"config": args.config, "ok": False, "errors": exc.errors or [str(exc)]}))
		else:
			print(str(exc), file=sys.stderr)
		return 2

	summary = summarize_config(config)
	result = {"config": args.config, "ok": True, "errors": [], "summary": summary}
	if args.probe:
		reachable, message = probe_otp(summary["otp_url"], args.timeout)
		result["probe"] = {"reachable": reachable, "message": message}

	if args.json:
		print(json.dumps(result))
	else:
		print(format_summary(args.config, summary))
		if args.probe:
			print(f"  probe: {result['probe']['message']}")
	if args.probe and not result["probe"]["reachable"]:
		return 1
	return 0


if __name__ == "__main__":
	sys.exit(main())
