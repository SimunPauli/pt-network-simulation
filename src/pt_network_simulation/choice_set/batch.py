import io
import multiprocessing
import sys
import threading
import time
from concurrent.futures import ProcessPoolExecutor
from contextlib import redirect_stdout
from datetime import timedelta
from itertools import repeat
import pandas as pd
from pt_network_simulation import otp
from .generate_alternatives import trip_choice_set, print_choice_set, choice_set_summary, CHOICE_SET_COLUMNS


class ThreadStdout(io.TextIOBase):
	"""Wraps a stream; a thread that set local.buffer prints into its buffer instead, so parallel trips don't interleave."""
	def __init__(self, real):
		self.real = real
		self.local = threading.local()

	def write(self, text):
		buffer = getattr(self.local, "buffer", None)
		return (self.real if buffer is None else buffer).write(text)

	def flush(self):
		self.real.flush()


def _location(location):
	"""An OTP query location as "lat lon" (5 decimals), or "stop <id>"."""
	if "coordinate" in location:
		return f"{location['coordinate']['latitude']:.5f} {location['coordinate']['longitude']:.5f}"
	return f"stop {location['stopLocation']['stopLocationId']}"


def _choice_set_one(trip, config):
	"""One trip's choice set, buffering its prints. Returns (output, choice set or None)."""
	buffer = io.StringIO()
	otp.client.trace.id = f"trip_id={trip['trip_id']}"
	with redirect_stdout(buffer):
		try:
			#Print trip details
			print(f"\n\n-------------------------------------------------------------------------------------------------------------------")
			print(f"\ntrip_id: {trip['trip_id']}")
			print(f"Origin (lat lon):      {_location(trip['origin'])}")
			print(f"Destination (lat lon): {_location(trip['destination'])}")
			chosen_legs = trip.get("chosen_legs")
			arrival = "" if chosen_legs is None else f". Chosen arrival: {chosen_legs['end_trip'].iloc[-1]}"
			label, key = ("Depart", "depart_dt") if trip.get("arrive_dt") is None else ("Arrive", "arrive_dt")
			print(f"{label}: {trip[key]:%Y-%m-%dT%H:%M:%S%z}{arrival}.")

			#Run choice-set generation
			choice_set = trip_choice_set(**trip, config=config)

			#Print choice-set
			print_choice_set(choice_set)

			#Last print number of alternatives
			n_alternatives = 0 if choice_set.empty else choice_set["alt_id"].max()
			besides = "" if chosen_legs is None else " besides the chosen"
			print(f"trip_id {trip['trip_id']}: {n_alternatives} alternative(s){besides}")
		except Exception as exc:
			print(f"Skipping trip_id {trip['trip_id']} due to unexpected error: {exc}")
			choice_set = None
	return buffer.getvalue(), choice_set


def generate_choice_sets(trips, config, max_workers=1, groups=None):
	"""
	Choice sets for trips (dicts of trip_choice_set's arguments except config), concatenated in trip order.
	Runs max_workers trips at a time in worker processes, printing each trip's output in trip order, then
	choice_set_summary per groups over all trips that didn't raise, with the run time (H:MM:SS). A trip that
	raises is skipped. Returns (choice sets, that summary).
	"""
	start = time.perf_counter()

	# Processes, not threads: each trip's Python work (parsing OTP responses, pandas) would otherwise share one
	# core under the GIL. Linux forks, so callers need no __main__ guard; elsewhere (no safe fork) workers import
	# the caller's script, which then needs one. map() yields in trip order.
	choice_sets = []
	trip_ids = []  # trips that didn't raise, incl. those without any alternative
	context = multiprocessing.get_context("fork" if sys.platform == "linux" else None)
	with ProcessPoolExecutor(max_workers=max_workers, mp_context=context) as executor:
		for trip, (output, choice_set) in zip(trips, executor.map(_choice_set_one, trips, repeat(config))):
			print(output, end="")
			if choice_set is not None:
				choice_sets.append(choice_set)
				trip_ids.append(trip["trip_id"])
	choice_sets = pd.concat(choice_sets, ignore_index=True) if choice_sets else pd.DataFrame(columns=CHOICE_SET_COLUMNS)
	summary = choice_set_summary(choice_sets, groups, trip_ids)
	summary["run_time"] = str(timedelta(seconds=round(time.perf_counter() - start)))
	print(f"\nChoice-set summary (alternative_key={config['choice_set']['alternative_key']}):")
	print(summary.to_string(index=False))
	return choice_sets, summary
