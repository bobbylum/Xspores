"""Weather logbook for Xpores.

While recording (Logbook tab), every sensor sample (1 per second) is appended
to /app/data/xpores_weather_log.csv like a weather station's log:

    timestamp, planet_hour, temperature, humidity, storm

"storm" is 1 while someone has marked that a spore storm is really happening.
Those marks are what the AI learns from.

The earlier prop-script recordings (xpores_log.csv, with day/step columns)
are kept and read as well, so nothing recorded before is lost.

download_zip() gives one file with the full weather log plus the three files
ready for Edge Impulse (every row made unique, labels as numbers, because
Edge Impulse's CSV import drops repeated rows and asks for numeric labels).
"""

import csv
import io
import os
import threading
import time
import zipfile

DATA_DIR = "/app/data"
LOG_PATH = os.path.join(DATA_DIR, "xpores_weather_log.csv")
OLD_LOG_PATH = os.path.join(DATA_DIR, "xpores_log.csv")  # prop-script recordings
FIELDS = ["timestamp", "planet_hour", "temperature", "humidity", "storm"]

DAY_S = 300  # one planet day = 5 real minutes
AHEAD_S = 30  # storm alert: "soon" = a storm starts within the next 30 s
CLEAR_S = 20  # storm alert: "calming" = the storm ends within the next 20 s
TREND_S = 20  # change over the last 20 s
CHANGE_S = 60  # change over the last 60 s

# Storm alert labels as numbers (Edge Impulse asks for numbers); main.py maps them back.
ALERT_LABELS = {"calm": 0, "storm": 1, "clearing": 2, "soon": 3}

# The first prop test (boiling water, ended when the board lost power) is far off a
# normal planet day (up to 40 C / 100 %), so the time-of-day forecasts leave it out.
WEATHER_SKIP_BEFORE_MS = 1795718489000

_lock = threading.Lock()
_state = {
    "recording": False,
    "storm": False,
    "session_start": None,
    "session_rows": 0,
    "totals": None,  # filled by _load_totals()
}


# --- Reading everything recorded ---------------------------------------------------
def _old_rows():
    """Prop-script recordings, with the planet hour rebuilt from the script's days."""
    if not os.path.exists(OLD_LOG_PATH):
        return []
    with open(OLD_LOG_PATH) as f:
        raw = list(csv.DictReader(f))
    out, start, prev = [], None, None
    for r in raw:
        ts, day, step = int(r["timestamp"]), r["day"], r["step"].strip()
        if prev is None or day != prev[0] or (step == "night" and prev[1] != "night"):
            start = ts  # a new planet day starts here
        pos = min(DAY_S - 1, (ts - start) / 1000)
        out.append({"t": ts, "hour": pos / DAY_S * 24, "temp": float(r["temperature"]),
                    "hum": float(r["humidity"]), "storm": r["storm"].strip() == "1"})
        prev = (day, step)
    return out


def _new_rows():
    if not os.path.exists(LOG_PATH):
        return []
    with open(LOG_PATH) as f:
        return [{"t": int(r["timestamp"]), "hour": float(r["planet_hour"]),
                 "temp": float(r["temperature"]), "hum": float(r["humidity"]),
                 "storm": r["storm"].strip() == "1"} for r in csv.DictReader(f)]


def all_rows():
    with _lock:
        rows = _old_rows() + _new_rows()
    rows.sort(key=lambda r: r["t"])
    return rows


def _load_totals():
    rows = all_rows()
    storms = sum(1 for i, r in enumerate(rows) if r["storm"] and (i == 0 or not rows[i - 1]["storm"]))
    _state["totals"] = {"rows": len(rows), "storms": storms,
                        "last_storm": rows[-1]["storm"] if rows else False}


_load_totals()


# --- Recording ---------------------------------------------------------------------
def add_sample(temperature, humidity, planet_hour):
    """Called once per sensor sample from main.py."""
    with _lock:
        if not _state["recording"]:
            return
        os.makedirs(DATA_DIR, exist_ok=True)
        new_file = not os.path.exists(LOG_PATH)
        with open(LOG_PATH, "a", newline="") as f:
            w = csv.writer(f)
            if new_file:
                w.writerow(FIELDS)
            w.writerow([int(time.time() * 1000), round(planet_hour, 3), round(temperature, 2),
                        round(humidity, 2), 1 if _state["storm"] else 0])
        tot = _state["totals"]
        tot["rows"] += 1
        if _state["storm"] and not tot["last_storm"]:
            tot["storms"] += 1
        tot["last_storm"] = _state["storm"]
        _state["session_rows"] += 1


def status():
    with _lock:
        tot = _state["totals"]
        size = sum(os.path.getsize(p) for p in (LOG_PATH, OLD_LOG_PATH) if os.path.exists(p))
        start = _state["session_start"]
        return {
            "recording": _state["recording"],
            "storm": _state["storm"],
            "session_s": round(time.time() - start) if start else 0,
            "session_rows": _state["session_rows"],
            "total_s": tot["rows"],  # one reading per second
            "planet_days": round(tot["rows"] / DAY_S, 1),
            "storms": tot["storms"],
            "size_kb": round(size / 1024),
        }


def start():
    with _lock:
        if not _state["recording"]:
            _state.update(recording=True, storm=False, session_start=time.time(), session_rows=0)
    return status()


def stop():
    with _lock:
        _state.update(recording=False, storm=False)
    return status()


def toggle_storm():
    with _lock:
        if _state["recording"]:
            _state["storm"] = not _state["storm"]
    return status()


# --- Files for Edge Impulse ----------------------------------------------------------
def _unique(value, seen, step):
    """Nudge a repeated value by a tiny step so every row is different
    (Edge Impulse's CSV import silently drops repeated rows)."""
    k = seen.get(value, 0)
    seen[value] = k + 1
    return value + k * step


def _value_ago(rows, i, seconds, key):
    """Value of `key` about `seconds` before row i (None if not recorded)."""
    t = rows[i]["t"] - seconds * 1000
    j = i
    while j > 0 and rows[j - 1]["t"] >= t:
        j -= 1
    if j == i or rows[i]["t"] - rows[j]["t"] < seconds * 1000 * 0.75:
        return None  # not enough history (start of a recording or a pause)
    return rows[j][key]


def storm_alert_csv(rows):
    """Readings + how fast they change -> 0 calm, 1 storm, 2 calming, 3 storm coming."""
    starts = [r["t"] for i, r in enumerate(rows) if r["storm"] and (i == 0 or not rows[i - 1]["storm"])]
    ends = [r["t"] for i, r in enumerate(rows) if i and not r["storm"] and rows[i - 1]["storm"]]
    out = io.StringIO()
    w = csv.writer(out)
    w.writerow(["temperature", "humidity", "temp_trend", "humid_trend",
                "temp_change_60s", "humid_change_60s", "label"])
    k = e = 0
    for i, r in enumerate(rows):
        t20, h20 = _value_ago(rows, i, TREND_S, "temp"), _value_ago(rows, i, TREND_S, "hum")
        t60, h60 = _value_ago(rows, i, CHANGE_S, "temp"), _value_ago(rows, i, CHANGE_S, "hum")
        if None in (t20, h20, t60, h60):
            continue
        while k < len(starts) and starts[k] <= r["t"]:
            k += 1
        while e < len(ends) and ends[e] <= r["t"]:
            e += 1
        if r["storm"]:
            label = "clearing" if e < len(ends) and ends[e] - r["t"] <= CLEAR_S * 1000 else "storm"
        elif k < len(starts) and starts[k] - r["t"] <= AHEAD_S * 1000:
            label = "soon"
        else:
            label = "calm"
        w.writerow([r["temp"], r["hum"], round(r["temp"] - t20, 2), round(r["hum"] - h20, 2),
                    round(r["temp"] - t60, 2), round(r["hum"] - h60, 2), ALERT_LABELS[label]])
    return out.getvalue()


def storm_forecast_csv(rows):
    """Time of day -> 1 storm / 0 no storm (the model's confidence = storm chance)."""
    out = io.StringIO()
    w = csv.writer(out)
    w.writerow(["planet_hour", "weather"])
    seen = {}
    for r in rows:
        if r["t"] >= WEATHER_SKIP_BEFORE_MS:
            w.writerow([f"{_unique(round(r['hour'], 2), seen, 0.0001):.4f}", 1 if r["storm"] else 0])
    return out.getvalue()


def temperature_forecast_csv(rows):
    """Time of day -> temperature."""
    out = io.StringIO()
    w = csv.writer(out)
    w.writerow(["planet_hour", "temperature"])
    seen_h, seen_t = {}, {}
    for r in rows:
        if r["t"] >= WEATHER_SKIP_BEFORE_MS:
            w.writerow([f"{_unique(round(r['hour'], 2), seen_h, 0.0001):.4f}",
                        f"{_unique(r['temp'], seen_t, 0.0001):.4f}"])
    return out.getvalue()


def weather_log_csv(rows):
    out = io.StringIO()
    w = csv.writer(out)
    w.writerow(["time", "planet_time", "temperature", "humidity", "spore_storm"])
    for r in rows:
        h = r["hour"] % 24
        w.writerow([time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(r["t"] / 1000)),
                    f"{int(h):02d}:{int((h % 1) * 60):02d}", r["temp"], r["hum"],
                    "yes" if r["storm"] else "no"])
    return out.getvalue()


def download_zip():
    """One file: the weather log plus the three Edge Impulse files."""
    rows = all_rows()
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("xpores-logbook/weather-log.csv", weather_log_csv(rows))
        z.writestr("xpores-logbook/for-edge-impulse/storm-alert.csv", storm_alert_csv(rows))
        z.writestr("xpores-logbook/for-edge-impulse/spore-storm-forecast.csv", storm_forecast_csv(rows))
        z.writestr("xpores-logbook/for-edge-impulse/temperature-forecast.csv", temperature_forecast_csv(rows))
        z.writestr("xpores-logbook/README.txt", (
            "weather-log.csv: everything Xpores recorded, one row per second.\n\n"
            "for-edge-impulse/ (CSV Wizard: not time-series)\n"
            "  storm-alert.csv: label column 'label', all other columns are values.\n"
            "    Classification. 0 = clear, 1 = storm, 2 = calming, 3 = storm coming.\n"
            "  spore-storm-forecast.csv: label 'weather', value 'planet_hour'.\n"
            "    Classification. 0 = no storm, 1 = storm.\n"
            "  temperature-forecast.csv: label 'temperature', value 'planet_hour'.\n"
            "    Regression.\n"
            "Deploy as Arduino UNO Q, float32.\n"
        ))
    return buf.getvalue()
