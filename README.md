# Train Tracker

## What This Project Does

This project has 2 runtime parts:

1. `watch_trains.py` (backend worker)
- Connects to Network Rail STOMP feed (`/topic/TD_ALL_SIG_AREA`)
- Converts signal movements into segment occupancy data using `segment_maker.py`
- Publishes segment updates to MQTT

2. `app.py` (web server)
- Serves the UI from `web/` on port `1857`
- `web/index.html` + `web/assets/dist/js/main.js` connect to MQTT over WebSocket and show the Desborough board, the trains on a track diagram or a map (see [Live page](#live-page)), and a list of them
- `web/busy.html` and `web/unusual.html` show what has been recorded (see [Busy times](#busy-times) and [Unusual trains](#unusual-trains))

`train_info.py` adds who each train is. It downloads Network Rail's daily SCHEDULE files (East Midlands Railway and freight by default) and listens to the Train Movements topic on the same account, then publishes origin, destination, stops, booked times at each place and lateness to the retained MQTT topic `trains/info`. The next passenger or other timetabled train booked past Desborough, up to a week ahead, goes to `trains/next`, for the board to show when nothing is about. Set `TRAIN_INFO=0` to turn it off, or `SCHEDULE_FILES` to a comma-separated list of file types to change what is downloaded.

## Setup

1. `cd ~/your-project-folder`
2. `python3 -m venv venv`
3. `source venv/bin/activate`
4. `pip3 install -r requirements.txt`

## Configuration

### 1) Backend environment (`.env`)

Copy `.env.sample` to `.env` and set:

- `NETWORK_RAIL_USERNAME`
- `NETWORK_RAIL_PASSWORD`
- `MQTT_HOST`
- `MQTT_USERNAME`
- `MQTT_PASSWORD`
- Optional: `MQTT_PORT` (defaults to `1883`)

### 2) Web UI

`app.py` generates `assets/config.js` from the same `.env`: it reuses `MQTT_HOST`, `MQTT_USERNAME` and `MQTT_PASSWORD` and connects over WebSockets.

- Optional: `MQTT_WS_PORT` (defaults to `1884`), `MQTT_WS_SECURE` (`true` for `wss`)
- Optional overrides if the browser needs different details: `MQTT_WS_HOST`, `MQTT_WS_USERNAME`, `MQTT_WS_PASSWORD`
- Optional: `WEB_PORT` (defaults to `1857`: Desborough station and the line through Kettering and Wellingborough opened 8 May 1857)

Build the front-end assets once (and after editing `web/assets/src`):

```bash
cd web/assets && npm ci && npm run build
```

### 3) Segment layout

`web/segments.json` is the single source of truth for which signal berths make up each segment. The backend and the UI both read it, and segment ids (`SEG00`, `SEG01`, ...) are numbered in file order.

## Run

Use 2 terminals.

### Terminal 1: backend worker

```bash
source venv/bin/activate
python3 watch_trains.py
```

The text map of every line is printed when run in a terminal. Set `PRINT_SEGMENTS=0` or `PRINT_SEGMENTS=1` to override.

### Terminal 2: web server

```bash
source venv/bin/activate
python3 app.py
```

Open:

- `http://localhost:1857`

## Asking Claude about the trains

The web server has an MCP endpoint, `/mcp`, so a Claude chat on any device can answer "what's that train?", "what went past at 3am?", "when is Desborough busiest?" and "anything unusual this week?". The tools are in `mcp_server.py` and only read: live trains from the MQTT broker, and the rest from `passings.db`. The [Mac app](#mac-app) gets its board from the same endpoint.

Claude calls connectors from Anthropic's servers, so `/mcp` has to be on the internet. It is off until you set it up:

1. Make a token, put it in `.env` as `MCP_TOKEN` and restart the web server:
   ```bash
   python3 -c "import secrets; print(secrets.token_urlsafe(32))"
   ```
2. In a Cloudflare Tunnel, add a public hostname for `http://<server-ip>:1857` with the path `^/mcp$`, so it forwards nothing else.
3. In Claude, open Settings → Connectors → Add custom connector. The URL is `https://<your-hostname>/mcp`; add a request header `Authorization` with the value `Bearer <your token>`.

The web server must be running for Claude to get an answer, so under Docker turn on autostart for its container.

The rest of the web server has no sign-in, and `/assets/config.js` gives out the MQTT password, so three things protect it. `/mcp` doesn't exist without a token of at least 32 characters. Every request must carry the token. And any request that came through Cloudflare gets a 404 for everything but `/mcp`, even if the tunnel is pointed at the whole site. To turn it off, clear `MCP_TOKEN` and restart.

## Android app

`android/` is a small app that shows the Desborough board as an ongoing notification and a home-screen widget. It connects straight to the MQTT broker (port `1883`), so it does not need the web server.

- It only runs at home: on Wi-Fi with the broker answering, or on a VPN that reaches the broker. It never tries bare mobile data. It stops when that network drops and a scheduled check starts it again when the phone is back.
- It disconnects while the screen is off, so the backend's 5-second publishes don't keep waking the phone. The topics are retained, so the board is current again a moment after the screen comes on.
- The broker details are read from `.env` at build time and end up inside the APK, so don't share the APK.
- The widget is 4 × 3 cells. Made shorter, it puts each train on one line.
- The board logic in `android/app/src/main/java/.../Board.kt` is a port of the board in `web/assets/src/js/main.js`. Keep the two in step.

Build, test and install over USB (needs Android Studio's SDK and JDK):

```bash
cd android
export JAVA_HOME="/Applications/Android Studio.app/Contents/jbr/Contents/Home"
./gradlew testDebugUnitTest assembleDebug
~/Library/Android/sdk/platform-tools/adb install -r app/build/outputs/apk/debug/app-debug.apk
```

## Mac app

`macos/` is a small app that shows a departure board in the Mac's menu bar as a Live Activity (macOS 27.3 or later). The menu bar shows a train and a few characters: `Passing`, `Calling`, the time the next train is due, or its headcode. Click it for the full board.

It asks the tracker's `/mcp` endpoint (see [Asking Claude about the trains](#asking-claude-about-the-trains)) for the board, so it works on any Mac with internet, at home or away. `/mcp` has to be set up first.

- The tracker's address and token are entered in the app: Train Tracker > Settings (⌘,), or "Tracker Settings…" in its window. They are the same two as for the connector in Claude. They are kept in the app's preferences on this Mac, the token included.
- The board is for the nearest of the tracker's five places: Wellingborough, Kettering, Desborough, Market Harborough or Corby. To use one all the time, choose it under "Trains at" in the app's window.
- To find the nearest, macOS asks whether Train Tracker may use your location. The app looks when it starts, when the Mac wakes and when the network changes. The position is used on the Mac and forgotten: the server is only told the place's name. Without permission the board is for the last place found, or Desborough.
- The server works out which trains are heading for a place and when they are due there. Desborough's times are estimated, as no train is booked there; the other four come from the timetable. A train with no known timetable shows how many segments away it is.
- It asks every 15 seconds, and not at all while the Mac or its display is asleep. Without internet the board says it is paused, and the app tries again every minute and whenever the network changes.
- To save battery the board is only redrawn when it changes, or every 5 minutes to show it is still looked after. If the app crashes, the board it leaves in the menu bar says it is waiting for Train Tracker after about 11 minutes.
- macOS only starts a Live Activity for an app with a window on screen, and ends every one after 8 hours. So the app keeps one board up for as long as it runs and replaces it every 7½ hours. It usually has no window open then, so for that moment it puts a clear one-point window in the corner of the screen. Nothing is seen and the app you are using keeps the keyboard. If macOS still refuses, the app's window says so, and opening it tries again.
- Closing the window leaves the board in the menu bar. Quit the app (⌘Q with its window open), or turn off "Show the board in the menu bar", to remove it. "Open at login" starts it with the Mac, with no window.
- The app is signed without an Apple developer account, so each newly installed build is a stranger to macOS and it asks about your location again. That is also why the token is not in the keychain: macOS asked for the Mac's password every time the app read its own item.
- It is a menu bar app: it is in the Dock only while one of its windows is open, unless "Keep Train Tracker in the Dock" is on. To get the window back, open the app again or click the board that drops down from the menu bar.
- Each row says which way the train is booked to go, North or South.
- The rows and their wording in `macos/Board/Board.swift` match the board in `web/assets/src/js/main.js` and `Board.kt` in the Android app. Keep the three in step, and `Board.swift` with `get_trains_now` in `mcp_server.py`, which it reads.

Build and install (needs Xcode 27.3 or later):

```bash
macos/install.sh
```

That builds the app, moves it to `/Applications` and opens it. Keep to one copy of the app: with a second (one left in a build folder, say) macOS can load the board from the wrong one and then takes it down.

To put it on another Mac without Xcode, copy `TrainTracker.app` from `/Applications` to the same folder there. macOS blocks it the first time you open it; allow it in System Settings > Privacy & Security, with "Open Anyway". Then enter the address and token.

Tests of the board, the nearest place and the reading of the tracker's answers, which run without Xcode's project:

```bash
cd macos && swift test
```

The Xcode project is written by hand. The folders `App`, `Board`, `BoardActivity` and `Shared` are synchronised, so a new Swift file in one of them needs no change to the project. `Config/embed.sh` copies the font and the icon into the app at build time.

## Busy times

`watch_trains.py` records every train at each named place on the map in a SQLite file, `data/passings.db`: Wellingborough and Kettering (all four lines), Desborough and Market Harborough (fast lines) and Corby (slow lines). Each row has the place, line, time, weekday, hour, headcode, kind (express, stopping, freight...), direction, and the operator, origin, destination and lateness when `train_info.py` knows them, plus the booked time at Desborough. A train crossing between lines at a place counts once. A train that turns round in a platform under a new headcode counts as an arrival and a departure, but a headcode that only exists between two renames in place (1Y03 → 1H03 → 1H10 at Kettering) is dropped, so a signaller's correction isn't counted as a train. The places and their berths are in `passing_log.py` and must match `places` in `web/assets/src/js/lib/tracker.js` (a test checks). It also records each minute the TD feed was sending (the `coverage` table) and each 10-minute block our own TD areas sent anything, heartbeats included (`area_coverage`), so the figures count only hours the tracker saw in full and an outage, of the whole feed or just our areas, doesn't read as a quiet spell.

- Rows are held in memory and saved in one batch every 2 minutes (`PASSING_FLUSH_SECONDS`) and when the container stops (including Unraid restarts and updates), to keep writes to the cache SSD down. A crash, power cut or `docker kill` loses at most the unsaved batch. A row from a rename in place is held up to 3 minutes before it is saved, in case it is renamed again.
- `DATA_DIR` moves the file; `DATA_DIR=off` stops logging.

The web server shows the figures at `http://localhost:1857/busy` (linked from the header): the busiest and quietest hours, a weekday × hour table with the trains in a whole day, and the trains each day a month at a time (days with less than 22 hours recorded are striped), for any place and for all trains, passenger or freight. The filters are kept in the URL (`/busy?place=Kettering&kind=freight`). The same summary is at `/api/busy?place=...&kind=all|passenger|freight`, and in the terminal:

```bash
python3 busy.py                      # Desborough: trains a day per weekday, and a weekday x hour grid
python3 busy.py --place Kettering    # any place on the map
python3 busy.py path/to/passings.db  # a copy from the server
python3 busy.py --freight            # or --passenger
```

For anything else, query the tables directly (DB Browser for SQLite, `sqlite3`, pandas):

```sql
SELECT place, weekday, hour, COUNT(*) FROM passings GROUP BY place, weekday, hour;
```

## Unusual trains

`http://localhost:1857/unusual` (linked from the header) is a log of the trains out of the ordinary, newest first, a day at a time: the last week, month or year (`?days=30`), with a button for each reason below. It is worked out from `passings.db` each time the page loads, so it needs no extra storage and reaches back as far as the busy times do. The rows of one headcode at each place are one run of that train, and a run is unusual if it is:

- a one-off: Z in the headcode (1Z50, 6Z94), a special or a train planned at short notice
- a test train: 1Q, 2Q or 3Q
- a light engine: headcodes starting 0
- not in the timetable: no schedule matched it, at two places or more. Diversions from other operators show up this way, as `train_info.py` only loads East Midlands Railway and freight. Freight is left out: plenty of ordinary freight goes unmatched.
- a new route: a passenger train between two places no passenger train ran between on any other day in the previous 4 weeks, once the log has 2 weeks of history. Test trains don't get this too, as their routes are always new.

A train whose route or headcode ran on 4 or more other days in the previous 4 weeks is a regular and is left out, so an engineers' train that runs every night (6Z08 at Wellingborough) drops out after its fourth night. The rules and their numbers are at the top of `unusual.py`. The same log is at `/api/unusual?days=30`, and in the terminal:

```bash
python3 unusual.py                       # the last 30 days
python3 unusual.py --days 365 path/to/passings.db
```

## Live page

`http://localhost:1857/` has the Desborough board, then the trains on a track diagram or on a map (`/?view=map`; the old `/map` address goes there), then a list of them, nearest to Desborough first. On a phone the list, diagram and map take turns. Click a train anywhere to see its service, operator, lateness and where it calls, with the stops it has passed greyed out. On the map the line it has come along is lit in its type colour.

With no trains about, the board shows the last train past Desborough and the next one booked, and the page lists the last few. Those come from `/api/recent?place=...`, which reads `passings.db`, and `trains/next`.

- The board gives the way a train is booked to go, so one on the wrong line still shows the right direction.
- The diagram is `web/assets/src/js/lib/diagram.js` and the map is `lib/map.js`.

- A train is only known to the signal section it is in, so each segment has one spot on the line. The named places sit where they really are; the segments between two places are spaced evenly between them. A train can be a mile or so from its marker.
- From Wellingborough to the junction for Corby all four tracks run together, so fast-line trains are drawn west of the line and slow-line trains east of it.
- The stops come from the train's schedule (`train_info.py`) and are published with the rest of `trains/info`. Which ones it has passed is worked out from where it is on the map, not from the clock: `mark_stops` in `watch_trains.py`.
- `web/map_route.json` holds where the lines and places are. It is built from OpenStreetMap by `tools/make_map_route.py` (instructions at the top of the script) and only needs rebuilding if the tracked area grows. New segments in `web/segments.json` are placed automatically.
- The lit line is worked out in `lib/map.js` (`renderTrail`), not recorded: it runs from the edge of the map, or from the train's first stop if that is on the map, to where the train is now. A southbound train south of the junction is taken to have come from Corby if its timetable calls there, otherwise down the main line.
- The background is Esri's grey canvas map (light or dark to match the page) from `server.arcgisonline.com`, which needs no key. The browser needs internet access for it. The trains still come from your broker. To use another tile server, change `TILES` in `web/assets/src/js/lib/map.js`.

## Tests

```bash
pip install pytest
pytest -q tests
```

CI runs these before every image build.

## Notes / Gotchas

- `watch_trains.py` publishes a retained per-line snapshot every 5 seconds to
  `trains/segments/line_1` ... `trains/segments/line_4`. The UI subscribes to `trains/segments/+`.

## Docker (Unraid)

Every push to `main` runs the tests, then builds `ghcr.io/aaronf/train-tracker:latest` via `.github/workflows/build.yml`. One image runs two containers:

| Container | Command | Port |
|---|---|---|
| `train-tracker` | default (`python watch_trains.py`) | none |
| `train-tracker-web` | `python app.py` (Unraid "Post Arguments") | 1857 |

- Mount your `.env` read-only at `/app/.env` in both (or pass the variables as plain env vars).
- Map a host folder (e.g. `/mnt/user/appdata/train-tracker/data`) to `/app/data` on `train-tracker`, or `passings.db` is lost whenever the container is updated. Map the same folder read-only on `train-tracker-web` for the `/busy` page.
- Logs go to stdout: `docker logs train-tracker`.
- To update: Unraid Docker tab, container menu, **Update**. "Check for Updates" can wrongly report up-to-date.

## Troubleshooting

- Logs go to stdout (`docker logs train-tracker` under Docker). Set `LOG_FILE=path` to write a file instead.
- Every 10 minutes the backend logs a `status` line (`STATUS_INTERVAL_SECONDS` to change). It is a WARNING when no TD frames arrived, some could not be read (`bad_frames`) or MQTT is down: that is the first thing to check when no trains show.
- Every reconnect to Network Rail uses a new `stomp.Connection`. Connecting the same one twice can leave two threads reading one socket, which cuts every frame in pieces (`stomp_bad_json` on every line, empty map). If 20 frames in a row can't be read anyway, the backend logs `stomp_garbled` and reconnects.
- A train that vanishes partway along a line and comes back logs a `train_gap` WARNING with the berths it used while off the map (`via=KG:0193,...`). Add those berths to `web/segments.json`. `train_replaced` lines show a train taking over a segment from another headcode, which is normal at Corby when trains turn round.
- If STOMP cannot connect to `publicdatafeeds.networkrail.co.uk:61618`, live train data will not flow even if MQTT and the web UI are running.
