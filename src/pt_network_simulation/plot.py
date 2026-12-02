"""
Choice-set plots: one trip's alternatives on a map over OpenStreetMap and on a timeline. Takes one trip's
rows of trip_choice_set / generate_choice_sets output; alt_id 0, if present, is drawn as the chosen.
Needs the plot extra (matplotlib, Pillow).

Map tiles come from TILE_URL, fetched with USER_AGENT: set both (plot.TILE_URL = ...) for heavy use,
which OSM's tile policy doesn't allow on its servers. Clock times are in TIMEZONE.
"""
import ast
import functools
import io
from collections import defaultdict

import matplotlib.dates as mdates
import matplotlib.pyplot as plt
import numpy as np
import pandas as pd
import requests
from matplotlib.collections import LineCollection
from matplotlib.lines import Line2D
from matplotlib.patches import Patch
from PIL import Image

from .choice_set.generate_alternatives import _itinerary_keys
from .otp.client import STREET_MODES
from .otp.parser import decode_polyline

TIMEZONE = "Europe/Copenhagen"
TILE_URL = "https://tile.openstreetmap.org/{z}/{x}/{y}.png"
USER_AGENT = "pt-network-simulation"  # OSM's tile policy requires one naming the app
MODE_COLORS = {"WALK": "#808080", "BICYCLE": "#a6d96a", "BUS": "#f2c94c", "RAIL": "#c0392b",
	"S_TRAIN": "#f28e2b", "SUBWAY": "#4e79a7", "TRAM": "#76b7b2", "FERRY": "#9c755f"}
OTHER_MODE_COLOR = "#999999"
HIGHLIGHT_COLOR = "#1f4e9c"  # plot_timeline's highlight row
MAP_PX = 1024  # OSM background's resolution across a map (×0.7–1.4, by zoom level)
MAX_ZOOM = 18
TILE_PX = 256
EARTH_RADIUS_M = 6378137  # Web Mercator's
HALF_WORLD_M = np.pi * EARTH_RADIUS_M
# Overlap map
CELL_M = 20  # overlap grid cell, ground m
CELLS_ACROSS = 1500  # at most this many cells across the map: coarser cells on large maps
MIN_LW, MAX_LW = 0.8, 14  # line width of 1 and of all alternatives
CHOSEN_LINE = {"color": "magenta", "lw": 1.2, "zorder": 5}
MAP_SIZE_IN = 12
TIMELINE_ROW_IN = 0.3
ONLY_HERE_COLOR = "#c0392b"  # timeline label of an alternative the other choice set lacks


def leg_points(geometry):
	"""
	leg_geometry as (lat, lon) tuples, [] if missing or unreadable. Outputs from before leg_geometry became
	an encoded polyline hold a list of (lat, lon) tuples.
	"""
	if not isinstance(geometry, str):
		return []
	try:
		points = ast.literal_eval(geometry) if geometry.startswith("[") else decode_polyline(geometry)
		return [tuple(point) for point in points]
	except (IndexError, ValueError, SyntaxError):
		return []


def mercator(points):
	"""(lat, lon) points as Web Mercator x and y arrays, m (OSM tiles' projection)."""
	lat, lon = np.radians(np.array(points)).T
	return EARTH_RADIUS_M * lon, EARTH_RADIUS_M * np.log(np.tan(np.pi / 4 + lat / 2))


def _clock(ms):
	"""Epoch ms as matplotlib dates in TIMEZONE."""
	local = pd.to_datetime(ms, unit="ms", utc=True).dt.tz_convert(TIMEZONE).dt.tz_localize(None)
	return mdates.date2num(local.to_numpy())


@functools.cache
def _tile(url, user_agent, z, x, y):
	"""One map tile as an RGB array, cached for the session."""
	response = requests.get(url.format(z=z, x=x, y=y), headers={"User-Agent": user_agent}, timeout=30)
	response.raise_for_status()
	return np.asarray(Image.open(io.BytesIO(response.content)).convert("RGB"))


def add_osm_background(ax):
	"""Map tiles behind ax's current (Web Mercator) extent; none, with a warning, if they can't be fetched."""
	(x0, x1), (y0, y1) = ax.get_xlim(), ax.get_ylim()
	# The zoom closest to MAP_PX pixels across the view
	z = min(MAX_ZOOM, round(np.log2(MAP_PX * 2 * HALF_WORLD_M / (TILE_PX * (x1 - x0)))))
	size = 2 * HALF_WORLD_M / 2 ** z
	# Tile columns from the west, rows from the north
	cols = range(int((x0 + HALF_WORLD_M) // size), int((x1 + HALF_WORLD_M) // size) + 1)
	rows = range(int((HALF_WORLD_M - y1) // size), int((HALF_WORLD_M - y0) // size) + 1)
	try:
		image = np.vstack([np.hstack([_tile(TILE_URL, USER_AGENT, z, col, row) for col in cols]) for row in rows])
	except requests.RequestException as exc:
		print(f"No OSM background: {exc}")
		return
	# Cropped to the view, lightened and at most 256 colours: a PDF stores it small (indexed), at full resolution
	west, north, px_m = cols[0] * size - HALF_WORLD_M, HALF_WORLD_M - rows[0] * size, size / TILE_PX
	c0, c1 = int((x0 - west) / px_m), int(np.ceil((x1 - west) / px_m))
	r0, r1 = int((north - y1) / px_m), int(np.ceil((north - y0) / px_m))
	image = Image.fromarray((image[r0:r1, c0:c1] * 0.6 + 255 * 0.4).astype(np.uint8)).quantize(256).convert("RGB")
	extent = (west + c0 * px_m, west + c1 * px_m, north - r1 * px_m, north - r0 * px_m)
	ax.imshow(np.asarray(image), extent=extent, interpolation="none", zorder=0)
	ax.set_xlim(x0, x1)
	ax.set_ylim(y0, y1)
	ax.text(0.99, 0.01, "© OpenStreetMap contributors", transform=ax.transAxes, ha="right", va="bottom", fontsize=6)


def map_extent(trip, shown):
	"""Square Web Mercator extent (x0, x1, y0, y1) around the shown alternatives' legs, 5 % margin; None without geometry."""
	points = [point for geometry in trip.loc[trip["alt_id"].isin(shown), "leg_geometry"] for point in leg_points(geometry)]
	if not points:
		return None
	x, y = mercator(points)
	half = max(np.ptp(x), np.ptp(y), 500) * 0.55
	x_mid, y_mid = (x.min() + x.max()) / 2, (y.min() + y.max()) / 2
	return x_mid - half, x_mid + half, y_mid - half, y_mid + half


def plot_timeline(ax, trip, shown, highlight=None):
	"""
	One row per shown alternative (alt_id -> label): legs as bars coloured by mode, labelled by km (and route,
	transit). The chosen's row, if shown, set apart and its start marked. highlight (an alt_id): its row
	banded, label bold.
	"""
	modes = set()
	for row, alt_id in enumerate(shown):
		legs = trip[trip["alt_id"] == alt_id].sort_values("leg_id")
		for leg, start, end in zip(legs.to_dict("records"), _clock(legs["start_leg"]), _clock(legs["end_leg"])):
			modes.add(leg["mode"])
			ax.barh(row, end - start, left=start, height=0.6, color=MODE_COLORS.get(leg["mode"], OTHER_MODE_COLOR),
				edgecolor="white")
			route = leg["route_short_name"] if isinstance(leg["route_short_name"], str) else leg["mode"]
			text = f"{leg['distance_km']:.1f} km" if leg["mode"] in STREET_MODES else f"{route}\n{leg['distance_km']:.1f} km"
			ax.text((start + end) / 2, row, text, ha="center", va="center", fontsize=8, clip_on=True)

	ax.set_yticks(range(len(shown)), list(shown.values()), fontsize=9)
	if highlight is not None:
		row = list(shown).index(highlight)
		ax.axhspan(row - 0.45, row + 0.45, color=HIGHLIGHT_COLOR, alpha=0.15, zorder=0)
		ax.get_yticklabels()[row].set(fontweight="bold", color=HIGHLIGHT_COLOR)
	ax.invert_yaxis()
	if 0 in shown:
		ax.axhline(0.5, color="black", lw=1)
		ax.axvline(_clock(trip.loc[trip["alt_id"] == 0, "start_leg"]).min(), color="black", lw=0.8, ls=":")
	ax.xaxis.set_major_formatter(mdates.DateFormatter("%H:%M"))
	ax.grid(axis="x", alpha=0.3)
	ax.legend(handles=[Patch(color=MODE_COLORS.get(mode, OTHER_MODE_COLOR), label=mode) for mode in sorted(modes)],
		fontsize=9, loc="upper center", bbox_to_anchor=(0.5, -0.08), ncol=len(modes))


def _densify(x, y, step):
	"""Points along the polyline x, y at most step apart."""
	along = np.concatenate([[0], np.cumsum(np.hypot(np.diff(x), np.diff(y)))])
	at = np.append(np.arange(0, along[-1], step), along[-1])
	return np.interp(at, along, x), np.interp(at, along, y)


def overlap_runs(trip, extent):
	"""
	Each leg with geometry as (alt_id, mode, runs): its polyline cut where the overlap count changes, a run
	being (points, count). count: alternatives with a point in both ends' grid cells.
	"""
	x0, x1, y0, y1 = extent
	# Web Mercator stretches ground distance by 1 / cos(latitude)
	stretch = 1 / np.cos(2 * np.arctan(np.exp((y0 + y1) / 2 / EARTH_RADIUS_M)) - np.pi / 2)
	cell = max(CELL_M * stretch, (x1 - x0) / CELLS_ACROSS)
	legs = []
	for leg in trip.sort_values(["alt_id", "leg_id"]).to_dict("records"):
		points = leg_points(leg["leg_geometry"])
		if len(points) < 2:
			continue
		x, y = _densify(*mercator(points), cell / 4)
		cells = list(zip((x // cell).astype(int), (y // cell).astype(int)))
		legs.append((leg["alt_id"], leg["mode"], x, y, cells))
	alts_in = defaultdict(set)
	for alt_id, _, _, _, cells in legs:
		for c in cells:
			alts_in[c].add(alt_id)

	result = []
	for alt_id, mode, x, y, cells in legs:
		counts = np.array([len(alts_in[c]) for c in cells])
		counts = np.minimum(counts[:-1], counts[1:])  # per segment: no bump where lines only cross
		cuts = np.flatnonzero(np.diff(counts)) + 1
		runs = [(np.column_stack([x[start:end + 1], y[start:end + 1]]), counts[start])
			for start, end in zip([0, *cuts], [*cuts, len(counts)])]
		result.append((alt_id, mode, runs))
	return result


def _width(count, n):
	return MIN_LW + (MAX_LW - MIN_LW) * (count - 1) / max(n - 1, 1)


def plot_overlap_map(ax, trip, extent, n, background=True):
	"""
	All alternatives' legs, as thick as their overlap (n alternatives: the thickest), coloured by mode; the
	chosen thin on top; transit stops named. background: map tiles underneath.
	"""
	runs = [(points, count, MODE_COLORS.get(mode, OTHER_MODE_COLOR))
		for _, mode, leg_runs in overlap_runs(trip, extent) for points, count in leg_runs]
	runs.sort(key=lambda run: -run[1])  # thick underneath
	ax.add_collection(LineCollection([points for points, _, _ in runs], colors=[color for _, _, color in runs],
		linewidths=[_width(count, n) for _, count, _ in runs], capstyle="round", joinstyle="round", alpha=0.85, zorder=2))

	stops = {}
	for leg in trip.sort_values(["alt_id", "leg_id"]).to_dict("records"):
		points = leg_points(leg["leg_geometry"])
		if not points:
			continue
		x, y = mercator(points)
		if leg["alt_id"] == 0:
			ax.plot(x, y, **CHOSEN_LINE)
		if leg["mode"] not in STREET_MODES:
			stops.setdefault(leg["from"], (x[0], y[0]))
			stops.setdefault(leg["to"], (x[-1], y[-1]))
	for name, (x, y) in stops.items():
		ax.plot(x, y, "o", ms=4, mfc="white", mec="black", zorder=6)
		ax.annotate(name, (x, y), xytext=(4, 4), textcoords="offset points", fontsize=6, zorder=7)

	ends = [leg_points(geometry) for geometry in trip.sort_values(["alt_id", "leg_id"])["leg_geometry"]]
	ends = [points for points in ends if points]
	if ends:
		x, y = mercator([ends[0][0], ends[-1][-1]])  # the first alternative's origin and the last's destination
		ax.plot(x[0], y[0], "^", ms=12, color="green", zorder=8)
		ax.plot(x[1], y[1], "s", ms=11, color="red", zorder=8)
	ax.set_aspect("equal")
	ax.set_xlim(extent[:2])
	ax.set_ylim(extent[2:])
	if background:
		add_osm_background(ax)
	ax.set_xticks([])
	ax.set_yticks([])
	ax.legend(handles=[
		Line2D([], [], color="black", lw=_width(1, n), label="1 alternative"),
		*([Line2D([], [], color="black", lw=_width((n + 1) // 2, n), label=f"{(n + 1) // 2} alternatives")] if n > 2 else []),
		*([Line2D([], [], color="black", lw=_width(n, n), label=f"{n} alternatives")] if n > 1 else []),
		*([Line2D([], [], **{k: v for k, v in CHOSEN_LINE.items() if k != "zorder"}, label="chosen")] if trip["alt_id"].eq(0).any() else []),
		Line2D([], [], marker="^", color="green", ls="", label="origin"),
		Line2D([], [], marker="s", color="red", ls="", label="destination"),
	], loc="upper left", fontsize=8, framealpha=0.9)


def timeline_labels(trip):
	"""alt_id -> timeline label: duration (× the fastest), transfers and the search round's kind."""
	alts = trip.groupby("alt_id")[["start_trip", "end_trip", "search_variation"]].first()
	duration = (pd.to_datetime(alts["end_trip"], utc=True) - pd.to_datetime(alts["start_trip"], utc=True)).dt.total_seconds() / 60
	transfers = ((~trip["mode"].isin(STREET_MODES)).groupby(trip["alt_id"]).sum() - 1).clip(lower=0)
	found_by = alts["search_variation"].fillna("").astype(str).str.split(":").str[0]
	return {alt_id: f"{'chosen' if alt_id == 0 else f'alt {alt_id}'}: {duration[alt_id]:.0f} min "
		f"(×{duration[alt_id] / duration.min():.1f}), {transfers[alt_id]} tr."
		+ (f" · {found_by[alt_id]}" if alt_id != 0 else "") for alt_id in alts.index}


def only_here(trips, key_columns):
	"""Per panel title, the alt_ids whose alternative key (key_columns) no other panel's alternatives have."""
	keys = {title: _itinerary_keys(trip.rename(columns={"alt_id": "iteration_id"}), key_columns) for title, trip in trips.items()}
	return {title: {alt_id for alt_id, key in own.items()
		if not any(key in set(other.values()) for other_title, other in keys.items() if other_title != title)}
		for title, own in keys.items()}


def plot_trip(trips, trip_id, key_columns=None, background=True):
	"""
	Every alternative of a trip's choice set on one map, to spot counter-intuitive itineraries and see how much
	they overlap. A line is as thick as the number of alternatives passing there, counted per grid cell (CELL_M,
	or coarser on large maps), so alternatives sharing only a stretch are thick there and thin apart; coloured
	by mode, the chosen drawn thin on top. Below it a timeline of all alternatives in alt_id order, labelled
	with duration (× the fastest), transfers and the search round that found it.

	trips: panel title -> that trip's choice-set rows, side by side at the same extent, time axis and line width
	scale (e.g. one trip under other settings). With several panels and key_columns (an ALTERNATIVE_KEYS
	entry), each timeline marks the alternatives no other panel has. background: map tiles underneath.
	Returns the figure.
	"""
	if any(trip.empty for trip in trips.values()):
		raise KeyError(f"Trip {trip_id} not in every choice set")
	labels = {title: timeline_labels(trip) for title, trip in trips.items()}
	only = only_here(trips, key_columns) if key_columns and len(trips) > 1 else {}
	for title, alt_ids in only.items():
		labels[title] = {alt_id: label + (" · only here" if alt_id in alt_ids else "") for alt_id, label in labels[title].items()}
	every = pd.concat(trips.values())
	extent = map_extent(every, every["alt_id"].unique())
	rows = max(len(shown) for shown in labels.values())
	timeline_in = max(3, TIMELINE_ROW_IN * rows) + 1
	fig = plt.figure(figsize=(MAP_SIZE_IN * len(trips), MAP_SIZE_IN + timeline_in), layout="constrained")
	grid = fig.add_gridspec(2, len(trips), height_ratios=[MAP_SIZE_IN, timeline_in])
	timeline = None
	for column, (title, trip) in enumerate(trips.items()):
		shown = labels[title]
		heading = (f"{title} · {len(shown) - (0 in shown)} alternatives" + (" besides the chosen" if 0 in shown else "")
			+ (f", {len(only[title])} only here" if title in only else "")
			+ (f" · coverage {trip['coverage'].iloc[0]}" if "coverage" in trip else ""))
		if extent:
			plot_overlap_map(map_ax := fig.add_subplot(grid[0, column]), trip, extent, rows, background)
			map_ax.set_title(heading, fontsize=12)
		timeline = fig.add_subplot(grid[1, column], sharex=timeline)
		plot_timeline(timeline, trip, shown)
		timeline.set_ylim(rows - 0.5, -0.5)  # same row height in every panel
		for tick, alt_id in zip(timeline.get_yticklabels(), shown):
			if alt_id in only.get(title, ()):
				tick.set(color=ONLY_HERE_COLOR, fontweight="bold")
	fig.suptitle(f"Trip {trip_id}", fontsize=14)
	return fig
