# Vancouver Bus Tracker Handoff

## Start Here

- Repo: `HyperbolicStudios/YYJ-Bus-Speed-Tracker`. Work on `codex/vancouverr` for the Vancouver collector. The branch name ends in two r's.
- Check `git status --short --branch` and the latest GitHub Actions deployment before assuming the Blob writer is running. Pushing to `codex/vancouverr` triggers a deployment to Azure. Treat that push as a deployment decision.

## Collector

- The repo is a small Python Azure Functions app. `scraper.py` fetches and decodes the live positions feed. `function_app.py` owns the timers and calls the Blob writer. Static GTFS joins, reports, and map generation belong to separate analysis work.
- Vancouver uses TransLink `/v3/gtfsposition`. The `/v3/gtfsrealtime` endpoint serves trip updates. The positions endpoint returned HTTP 403 with Python's default HTTP headers. The scraper identifies itself with a `User-Agent` and requests protobuf with `Accept`. Those headers were verified locally, and subsequent Azure invocations wrote Vancouver observations successfully.
- `python scraper.py --bct` uses BC Transit operator 48 as a credential-free, read-only smoke test. The Victoria test snapshot was deleted from MongoDB after that test.
- The timer starts every 15 seconds. The Python gate polls from **3:00 p.m. inclusive to 7:00 p.m. exclusive** at UTC-07:00 year-round. A full window schedules 960 TransLink requests against the published 1,000-request daily key limit. In one observed 15-minute sample the feed timestamp advanced every 15 seconds and the median distinct timestamp interval for a vehicle was 29 seconds.
- Deployment uses Azure Functions v4 on Linux Flex Consumption, app `van-bsr-x`, and the existing GitHub OIDC identity. See `.github/workflows/codex-vancouverr_van-bsr-x.yml`. Keep `remote-build: true`. The earlier uploaded package omitted dependencies and Azure could not index the timer because `pymongo` was missing. Check the Function App's Log stream for separate TransLink and Blob success messages. Application Insights invocation history can lag.
- A **snapshot** means the complete set of vehicle rows from one GTFS response. Keep one row per vehicle entity for each distinct snapshot. Identical responses share a deterministic feed hash. A vehicle can have the same observation timestamp in several successive snapshots.

## Azure Blob collector

- The Blob branch replaces the MongoDB writer. Confirm deployment before assuming it is live. The private container is `vehicle-positions-van` in the Function App host storage account. Reuse the existing AzureWebJobsStorage connection string. Keep the TransLink setting. For local notebook downloads use POSITIONS_CONTAINER_URL with a read/list SAS.
- `positions.py` stores fleet-wide Parquet polls, merges completed Vancouver dates at 07:15 UTC (00:15 UTC−7), and retains daily observation files and snapshot logs. See README for paths and retry rules. The notebook reads daily files first, falling back to current polls. No static schedule is collected.
- The daily output collapses identical timed observations, keeps distinct stationary timestamps and retains all untimed observations. The snapshot log retains per-poll counts, not individual vehicle membership. Never apply age-based deletion to unverified polls.
- Test with Azurite and `python -m unittest test_positions`. Include positions.py in the staged remote-build package.

## Victoria collector

- Use the same Function App and deployment workflow as Vancouver. `collect_victoria_positions` polls BC Transit operator 48 every 15 seconds around the clock, independently of TransLink. Use the private `vehicle-positions-vic` container. `VICTORIA_POSITIONS_CONTAINER` can override its name. The two cities require distinct containers.
- `merge_victoria_positions` merges completed local dates at 07:30 UTC. Use `VICTORIA_POLL` for both individual polls and daily archives. `speed_mps` is measured in metres per second. Preserve reported zeros, missing speeds and changed speeds at the same timestamp. Leave Vancouver's schema unchanged.
- Use `VICTORIA_POSITIONS_CONTAINER_URL` with a read/list SAS for `download_positions(..., victoria=True)`. Filter by collection date to include after-midnight service. Keep BC Transit IDs separate from TransLink IDs.

## Historical MongoDB

- Default namespace: `vancouver_transit.vehicle_positions`. The companion `vehicle_positions_snapshots` collection stores `feed_hash`, `feed_timestamp`, `fetched_at`, and `vehicle_count` once per snapshot. The new writer marks a snapshot `complete` after acknowledged vehicle writes.
- The historical compact row has `vehicle_id`, `trip_id`, `route_id`, `service_date`, `trip_start_time` when present, `vehicle_timestamp`, `latitude`, and `longitude`. Times use BSON datetimes in UTC. Optional absent fields may be omitted. Keep GTFS IDs as strings.
- Historical vehicle rows retain the string `_id` form `full_feed_hash:entity_index`. New rows use a 20-byte BSON binary `_id`, formed from the first 16 hash bytes and a four-byte big-endian entity index. To join a historical row to its snapshot, decode the first 32 hex characters of the string ID as bytes. For a binary row, use its first 16 bytes. The snapshot record stores the full feed hash. Historical snapshot counts reflect the rows present at migration rather than a verified count from the original source response.
- The in-place migration was verified with **975,254 vehicle rows**, **1,247 snapshot records**, and exact retained-field checks on 254 sampled rows. Document data plus indexes fell from approximately **495 MB to 254 MB**. A 52 MB compressed raw BSON backup with all original rows was verified before rewriting. Its filename is listed below.
- A day collected by the previously deployed writer after migration may contain the old nested schema. For a fresh Route 240 pull, query both `route_id: "6682"` and `trip.route_id: "6682"`, then normalize the results. Old rows may carry the poll times directly. Compact rows need a snapshot lookup when poll times are required. Use `vehicle_timestamp` for GPS analysis and `fetched_at` only for collection coverage or when explicitly marked as a fallback.
- Avoid clearing data or adding retention policies without the user's instruction. The four-hour fleet-wide window can still grow substantially with compact writes. Archive or study-route-only collection were discussed as possible next steps.

## Route 240 Analysis

The public Route 240, Lynn Valley / Downtown, maps to GTFS `route_id = "6682"` in the saved schedule. Look up public route numbers in `routes.txt` when working with a different feed version. Join by raw trip ID and service date to the static GTFS covering that date. Treat `direction_id=0` as **eastbound toward Lynn Valley** and `direction_id=1` as **westbound toward Downtown** for the Route 240 patterns used here.

- The last map refresh used data through **5:47 p.m. on December 6, 2026** in Vancouver. The export has **8,092 MongoDB rows**, **4,416 distinct GPS observations**, and **54 trip instances**. It is a saved extract, so check MongoDB before calling it current.
- Group and sort observations by service date, trip ID, vehicle ID, and vehicle timestamp. Deduplicate repeated copies of a vehicle timestamp within a trip. In the first export, repeated observations differed only in the feed timestamp, fetch time, and MongoDB ID. Preserve distinct stationary observations during the trip.
- For schedule adherence at a GPS point, project onto the corresponding static trip shape. Interpolate by distance along that shape between the previous stop's scheduled departure and the next stop's scheduled arrival. Use `scheduled time − actual vehicle time` in seconds. **Positive means ahead.** The existing export left points beyond 75 m from the shape without an estimate. The live stop field was a hint only. In the first export it usually identified the stop before the one implied by GPS. Never use the feed header or polling time in place of a supplied vehicle timestamp.
- In saved static feed `26SEP_20261204`, Route 240's arrival and departure times were identical. Some stop times are explicitly approximate (`timepoint=0`). Exact scheduled timepoints (`timepoint=1`) number four per direction in the sampled trips.
- For **change in delay**, compare consecutive distinct observations within the same trip. With the adherence sign above, `previous delta − current delta` is delay gained. Positive means more delay. Keep an unavailable comparison blank. Treat the dot as the end of a GPS interval rather than the exact spot where the whole change occurred. On the trace map, red is more than 15 s added, green is more than 15 s recovered, yellow is within ±15 s, and gray has no comparison. Dashed trace links indicate GPS gaps over 90 s.
- Review findings: the existing point-change export subtracts rounded deltas. A future refresh should use the unrounded timestamps for differences and round only for display. Long gaps, terminal layovers, and interpolation on long stop-to-stop sections can make local changes misleading. The proposal to start the in-service analysis at the first clear movement out of the origin terminal was discussed and parked. Do not silently apply it. Stationary time after a bus is in service can be a real source of delay.
- The earlier single-trip example is **trip 15517250, bus 9718, December 5**, eastbound. It has **128 distinct points** and **36 scheduled stops**. The schedule-adherence map uses a reversed Plasma palette, light for less delay. Under 10 minutes is one band and delays at or above 10 minutes use 2.5-minute bands. The adherence and trip-trace maps use TransLink T stop icons. The trace map supports selecting and clearing a trip by clicking a dot, closing its popup, or clicking the map background.

## Gate-to-Gate Study

- West gate: **W Keith Road and Forbes Avenue**, longitude `-123.08486540`, latitude `49.32002256`.
- East gate: **East Grand Boulevard and E 17th Street**, longitude `-123.05632328`, latitude `49.32397985`. Use the intersection on East Grand Boulevard where the bus runs. There is a separate intersection at West Grand Boulevard.
- Use eastbound **Forbes to East Grand** and westbound **East Grand to Forbes**. First-gate departure in the chart means estimated passage through the entry intersection.
- Locate intersections from the City's street centrelines and project them onto each directional GTFS shape. Estimate passage time by interpolating between consecutive vehicle timestamps which bracket the gate in forward route order. The prior run required both points within 75 m of the shape, within 1 km along the shape of the gate, with a gap no longer than 90 s. Do not extrapolate an unbracketed gate. Subtract entry from exit time. Calculate scheduled gate-to-gate duration by interpolating the GTFS stop schedules at the same two shape locations.
- Study results for December 5–6: **33 usable traversals out of 54 trip instances**. There were **17 westbound** and **16 eastbound**. Five trips had one usable gate and sixteen had neither. Scheduled durations ranged from 7.9 to 9.2 min westbound and 8.9 to 9.8 min eastbound. Static stop times differed by trip even on the same shape.
- The latest chart plots raw observed trips against actual first-gate departure time. Within each direction and half-hour of local time of day, it computes the observed median and P10/P90 plus the median scheduled duration for the same trips. Smooth curves connect the bin midpoints. The solid line and shading describe observed durations, and the dashed line describes scheduled duration. Some bins have very few trips. Pooling December 5 and 6 uses clock time, with trip dates retained in the tooltips.

## Figures in Git

Open [analysis.ipynb](analysis.ipynb) for the interactive maps and travel-time chart. The maps need internet access for Leaflet and Mapbox tiles. Keep [figures](figures/) for the three PNG exports.

## Local Analysis Files

The analysis inputs and editable originals below are on the original Windows device in `C:\Users\marki\.codex\visualizations\2026\12\05\01a247cf-1fe1-7c02-b6eb-0d73a3d69db3`. The Git figure pages already contain the data needed for display. Use the original extracts and schedule when recomputing the analysis.

| File | Purpose |
| --- | --- |
| `route-240.ndjson` | Last raw Route 240 analysis export |
| `route-240-schedule-deltas.ndjson` | Matching GPS rows with scheduled-position timestamps, deltas, and shape-match diagnostics |
| `translink-static-analysis.zip` | Exact static GTFS used for these service dates |
| `route-240-gate-centrelines.json` | City street geometries used to locate the gates |
| `route-240-gate-travel-times.html` and `route-240-gate-travel-times-preview.html` | Editable chart fragment and standalone side-by-side chart. The embedded JSON contains the 33 paired trip results. |
| `route-240-trip-traces.html` | Route-wide delay-change map with selectable trip traces and stop icons |
| `route-240-trip-15517250.html` and `route-240-trip-15517250-delay-change.html` | Single-trip adherence and delay-change maps |
| `route-240-leaflet.html`, `route-240-timing-points.html` | Raw route positions and exact scheduled timepoints |
| `vehicle-positions-before-compaction.bson.gz` | Verified pre-migration backup of the whole vehicle collection, including retired fields. Uncompressed BSON SHA-256: `32ebd7ec6b0463bc7fc49f090b0f8837cbb10c55a75060e76e7e05a070fdc095`. |

The notebook reproduces all three figures using the bundled December 5–7 sample in [data](data/). The original extracts above are historical references.

## Presentation Preferences

- Give clickable links for charts and maps. The user asked to stop posting images or inline visuals in chat.
- Use Leaflet and the user's existing Mapbox Dark 2D raster style for interactive maps. The public Mapbox token may be included in figure files. Keep the TransLink API key and MongoDB connection string out of Git.
- The travel-time chart uses Urban Systems colors and regular-weight Noto Sans. Center the title-case title, direction subtitles, and legend. The user asked to remove the logo, trip-count captions, and “Vancouver time” from the subtitle. Use **Departure from E 17th St** westbound and **Departure from Forbes Ave** eastbound.

## References

- [TransLink GTFS Realtime API](https://www.translink.ca/about-us/doing-business-with-translink/app-developer-resources/gtfs/gtfs-realtime)
- [TransLink static GTFS](https://www.translink.ca/about-us/doing-business-with-translink/app-developer-resources/gtfs/gtfs-data)
- [TransLink API terms and quota](https://www.translink.ca/about-us/doing-business-with-translink/app-developer-resources/terms-of-use)
- [City of North Vancouver road centrelines](https://gisext2.cnv.org/arcgis/rest/services/BaseMapServices/grey_w_dnv_street/MapServer/119)
