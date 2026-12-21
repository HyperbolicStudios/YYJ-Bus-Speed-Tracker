"""Render Route 240 figures for Jupyter and export PNGs."""

import base64
import html
import json
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pandas as pd
from IPython.display import HTML, Image, display
from playwright.sync_api import sync_playwright

ROOT = Path(__file__).parent
FIGURES = ROOT / "figures"


def template(name):
    return (ROOT / "templates" / name).read_text(encoding="utf8")


def data_uri(filename, mime):
    encoded = base64.b64encode((ROOT / filename).read_bytes()).decode()
    return f"data:{mime};base64,{encoded}"


font = template("font.css").replace("FONT_URL", data_uri("data/noto-sans.woff2", "font/woff2"))
stop_icon = data_uri("data/stop.svg", "image/svg+xml")


def date_label(start, end):
    start_date, end_date = pd.Timestamp(start), pd.Timestamp(end)
    period = f"{start_date:%B} {start_date.day}–{end_date.day}, {end_date.year}"
    if start_date == end_date:
        period = f"{start_date:%B %d, %Y}"
    elif start_date.month != end_date.month or start_date.year != end_date.year:
        period = f"{start_date:%b %d, %Y} – {end_date:%b %d, %Y}"
    return period


def render_png(document, height, is_map):
    with sync_playwright() as engine:
        with engine.chromium.launch() as browser:
            page = browser.new_page(viewport={"width": 1240, "height": height}, device_scale_factor=2)
            page.set_content(document, wait_until="domcontentloaded", timeout=90000)
            page.evaluate("document.fonts.ready")
            if is_map:
                page.wait_for_selector(".leaflet-tile-loaded", state="attached", timeout=60000)
                page.wait_for_function("document.body.dataset.ready === 'yes'", timeout=60000)
            else:
                page.wait_for_selector("svg .gate-dot")
            return page.screenshot(full_page=True)


def figure(name, page, payload, caption, height):
    document = (page.replace("FONT_FACE", font).replace("STOP_ICON", stop_icon)
                .replace("DATE_LABEL", caption)
                .replace("PAYLOAD", json.dumps(payload, allow_nan=False).replace("</", "<\\/")))
    # Run Playwright outside Jupyter's event loop.
    with ThreadPoolExecutor(max_workers=1) as worker:
        png = worker.submit(render_png, document, height, name != "travel_times").result()
    FIGURES.mkdir(exist_ok=True)
    (FIGURES / f"{name}.png").write_bytes(png)
    frame = (f'<iframe title="{name.replace("_", " ").title()}" sandbox="allow-scripts" '
             f'style="display:block;border:0;width:100%;height:{height}px" '
             f'srcdoc="{html.escape(document, quote=True)}"></iframe>')
    if name == "travel_times":
        display(Image(data=png, width=1000))
        display(HTML(f"<details><summary>Interactive view</summary>{frame}</details>"))
    else:
        # Jupyter renders the map. Static viewers can select the PNG from the same output.
        display({"text/html": frame, "image/png": base64.b64encode(png).decode()},
                raw=True, metadata={"image/png": {"width": 1000}})


def map_data(frame, schedules, shapes, single, threshold, gap_limit):
    labels, markers, points = [], {}, []
    for index, (_, group) in enumerate(frame.groupby("trip")):
        first = group.iloc[0]
        labels.append(f"Trip {first.trip_id} · Bus {first.vehicle_id} · {first.local:%b %d}")
        for stop in schedules[first.trip_id].itertuples():
            marker = markers.setdefault(stop.stop_id, dict(
                id=stop.stop_id, name=stop.stop_name, lat=float(stop.stop_lat),
                lon=float(stop.stop_lon), trips={}
            ))
            marker["trips"][index] = [stop.sequence, stop.arrival_time.strip(), stop.departure_time.strip()]
        for row in group.itertuples():
            points.append([row.longitude, row.latitude, row.vehicle_id, row.local.strftime("%b %d %H:%M:%S"),
                           row.delay_s if pd.notna(row.delay_s) else None,
                           row.change_s if pd.notna(row.change_s) else None,
                           int(row.gap_s) if pd.notna(row.gap_s) else None,
                           row.previous.strftime("%b %d %H:%M:%S") if pd.notna(row.previous) else None,
                           index])
    lines = [[0, list(zip(group.shape_pt_lon.astype(float), group.shape_pt_lat.astype(float)))]
             for _, group in shapes.sort_values("sequence").groupby("shape_id")]
    return dict(points=points, trips=labels, stops=list(markers.values()), lines=lines,
                single=single, threshold=threshold, gapLimit=gap_limit)


def plot_map(frame, schedules, shapes, *, route, threshold, gap_limit, single=False):
    page = template("map.tmpl")
    first = frame.iloc[0]
    if single:
        title = f"Route {route} Schedule Adherence"
        caption = f"Trip {first.trip_id} · Bus {first.vehicle_id} · {first.local:%B %d, %Y}"
        name = "schedule_adherence"
        page = page.replace("colored by delay change since the previous observation", "colored by delay")
        bands = [("#f0f921", "Under 10 min"), ("#f89540", "10–<12.5 min"),
                 ("#cc4778", "12.5–<15 min"), ("#8b0aa5", "15–<17.5 min"), ("#4c02a1", "17.5 min or more")]
        swatches = "".join(f'<span class="swatch" style="--swatch:{color}">{html.escape(label)}</span>'
                           for color, label in bands)
        legend = "<span>Schedule delay</span>" + swatches
    else:
        title = f"Route {route} Delay Accumulation"
        caption = date_label(frame.local.min(), frame.local.max())
        name = "delay_accumulation"
        legend = """<span>Change in Delay since previous GPS observation</span>
    <span class="swatch" style="--swatch:#45db6e">Recovered &gt;THRESHOLD_MIN min</span>
    <span class="swatch" style="--swatch:#ffdf3d">Within ±THRESHOLD_MIN min</span>
    <span class="swatch" style="--swatch:#ff5151">Added &gt;THRESHOLD_MIN min</span>
    <span class="swatch" style="--swatch:#777b85">No comparison</span>""".replace("THRESHOLD_MIN", f"{threshold/60:g}")
    page = page.replace("MAP_TITLE", html.escape(title)).replace("MAP_LEGEND", legend)
    data = map_data(frame, schedules, shapes, single, threshold, gap_limit)
    figure(name, page, data, caption, 1040)


def clock(seconds):
    return str(pd.Timedelta(seconds=round(seconds))).split()[-1]


def plot_travel_times(runs, bins, step, start, end):
    chart_data = {"step": step}
    for direction, group in runs.groupby("direction"):
        rows = [[pd.Timestamp(r.date).strftime("%b %d"), r.trip, r.bus, clock(r.start),
                 r.observed, r.scheduled, round(r.planned_start)] for r in group.itertuples()]
        summary = bins[bins.direction == direction].rename(columns={"minute": "start"})
        chart_data[direction] = {"rows": rows, "bins": summary.to_dict("records")}

    figure("travel_times", template("travel_times.tmpl"), chart_data, date_label(start, end), 864)
