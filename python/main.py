"""Spore Detector and Forecaster.

Reads temperature, humidity and light from the sketch, works out whether it is
day or night on the planet, estimates how active the spores are right now and
forecasts the spore risk for the next 30 minutes (one full day/night cycle).

The model adapts to the live sensors: day/night light thresholds follow the
observed light range, the forecast projects the current temperature and
humidity trends forward, and daytime light is learned from real sunrises.
"""

import math
import os
import threading
import time
from collections import deque

from arduino.app_bricks.web_ui import WebUI
from arduino.app_utils import App, Bridge, Logger
from fastapi.responses import Response

import recorder
from eim import EimModel

logger = Logger("spore-detector")

# --- Planet model (tune these to your environment) ---------------------------
DAY_LENGTH_S = 20 * 60  # 20 human minutes of daylight
NIGHT_LENGTH_S = 10 * 60  # 10 human minutes of night

# Fallback light thresholds, used until the sensor has seen a real light range
DAY_LUX = 300  # above this it is daytime (hysteresis upper bound)
NIGHT_LUX = 60  # below this it is night (hysteresis lower bound)
FULL_SUN_LUX = 1500  # light level at which spores are fully deployed

MIN_LUX_SPAN = 100  # observed max-min needed before thresholds adapt
DAY_FRACTION = 0.6  # day starts at 60 % of the observed light range
NIGHT_FRACTION = 0.3  # night starts below 30 % of the observed light range
LUX_FORGET_S = 2 * 3600  # light extremes fade out over ~2 hours

# Spore risk follows the "felt" temperature: the real temperature shifted by
# humidity (humid air makes spores grow as if it were warmer, dry air as if
# it were cooler). Each 10 % above HUMID_NEUTRAL counts as +1 °C.
HUMID_NEUTRAL = 50.0  # % - no shift at this humidity
HUMID_C_PER_PCT = 0.1  # °C of felt temperature per % humidity
# Felt temperature (°C) -> risk score. The scale's bands line up with LEVELS:
# under 15 °C Safe, 15-25 °C Low, 25-35 °C High, 35 °C and above Danger.
RISK_CURVE = [(5.0, 0.0), (15.0, 20.0), (25.0, 45.0), (35.0, 70.0), (45.0, 100.0)]

DEPLOY_TIME_S = 120  # spores need ~2 min of sun to unfurl their tendrils

TREND_WINDOW_S = 5 * 60  # trends are fitted over the last 5 minutes
TREND_MAX_AHEAD_S = 10 * 60  # never extrapolate a trend further than this

FORECAST_HORIZON_S = 30 * 60
FORECAST_STEP_S = 60

LEVELS = [(20, "SAFE"), (45, "LOW"), (70, "HIGH"), (101, "DANGER")]

# Long-term stay: how many (Earth) days a person can stay here before the
# spore exposure builds up. Exposure is the average risk over one full
# day/night cycle (the forecast window); at or below SAFE_AVG_RISK a stay of
# LONG_STAY_DAYS is safe, and the safe stay shrinks as exposure grows.
LONG_STAY_DAYS = 14
SAFE_AVG_RISK = 10.0

# --- State -------------------------------------------------------------------
lock = threading.Lock()
history = deque(maxlen=FORECAST_HORIZON_S)  # one sample per second, 30 min
state = {
    "phase": None,  # "day" | "night"
    "phase_start": None,  # time the current phase was observed to start
    "phase_start_known": False,  # True once we saw a real transition
    "day_lengths": [],
    "night_lengths": [],
    "lux_lo": None,  # slowly-fading observed light minimum
    "lux_hi": None,  # slowly-fading observed light maximum
    "day_lux_avg": None,  # learned typical light level in full daylight
}
last_level = -1


def clip(v, lo=0.0, hi=1.0):
    return max(lo, min(hi, v))


def risk_level(score):
    for i, (limit, name) in enumerate(LEVELS):
        if score < limit:
            return i, name
    return 3, "DANGER"


def expected_length(phase):
    lengths = state["day_lengths"] if phase == "day" else state["night_lengths"]
    default = DAY_LENGTH_S if phase == "day" else NIGHT_LENGTH_S
    recent = lengths[-3:]
    return sum(recent) / len(recent) if recent else default


def update_lux_range(lux, dt):
    """Track the light range: extremes jump out instantly and fade back slowly."""
    lo, hi = state["lux_lo"], state["lux_hi"]
    if lo is None:
        state["lux_lo"] = state["lux_hi"] = lux
        return
    fade = clip(dt / LUX_FORGET_S)
    state["lux_lo"] = lux if lux < lo else lo + fade * (lux - lo)
    state["lux_hi"] = lux if lux > hi else hi - fade * (hi - lux)


def lux_thresholds():
    """(day, night, full_sun) thresholds from the observed light range."""
    lo, hi = state["lux_lo"], state["lux_hi"]
    if lo is None or hi - lo < MIN_LUX_SPAN:
        return DAY_LUX, NIGHT_LUX, FULL_SUN_LUX, False
    span = hi - lo
    return lo + DAY_FRACTION * span, lo + NIGHT_FRACTION * span, hi, True


def update_phase(lux, now):
    day_lux, night_lux, _, _ = lux_thresholds()
    phase = state["phase"]
    if phase is None:
        state["phase"] = "day" if lux >= (day_lux + night_lux) / 2 else "night"
        state["phase_start"] = now
        logger.info(f"Initial phase: {state['phase']}")
        return

    new_phase = phase
    if phase == "night" and lux >= day_lux:
        new_phase = "day"
    elif phase == "day" and lux <= night_lux:
        new_phase = "night"

    if new_phase != phase:
        if state["phase_start_known"]:
            duration = now - state["phase_start"]
            key = "day_lengths" if phase == "day" else "night_lengths"
            state[key] = (state[key] + [duration])[-5:]
        state["phase"] = new_phase
        state["phase_start"] = now
        state["phase_start_known"] = True
        logger.info(
            f"Phase change: {phase} -> {new_phase} "
            f"(lux {lux:.0f}, day>{day_lux:.0f}, night<{night_lux:.0f})"
        )


def advance_phase_by_clock(now):
    """Without a light reading, switch day/night when the expected length runs out."""
    if state["phase"] is None:
        state["phase"] = "day"
        state["phase_start"] = now
        logger.info("Day/night runs on the clock")
        return
    if now - state["phase_start"] >= expected_length(state["phase"]):
        state["phase"] = "night" if state["phase"] == "day" else "day"
        state["phase_start"] = now
        logger.info(f"Phase change by clock: now {state['phase']}")


def spore_risk(phase, temperature, humidity, lux, day_elapsed):
    """Spore activity score 0-100: hot and humid = high, cold and dry = low.

    Driven by temperature and humidity only, so it reacts straight away
    (e.g. held over hot water or touched by a hand). Phase, light and time
    since sunrise are kept in the signature for the forecast but not used.
    """
    felt = temperature + HUMID_C_PER_PCT * (humidity - HUMID_NEUTRAL)
    if felt <= RISK_CURVE[0][0]:
        return RISK_CURVE[0][1]
    for (t0, r0), (t1, r1) in zip(RISK_CURVE, RISK_CURVE[1:]):
        if felt <= t1:
            return r0 + (r1 - r0) * (felt - t0) / (t1 - t0)
    return RISK_CURVE[-1][1]


def trend(key, now):
    """Least-squares slope of a sensor over the trend window, in units/second."""
    pts = [(s["ts"] - now, s[key]) for s in history if now - s["ts"] <= TREND_WINDOW_S]
    if len(pts) < 10:
        return 0.0
    n = len(pts)
    mx = sum(x for x, _ in pts) / n
    my = sum(y for _, y in pts) / n
    var = sum((x - mx) ** 2 for x, _ in pts)
    if var == 0:
        return 0.0
    return sum((x - mx) * (y - my) for x, y in pts) / var


def build_forecast(now, latest, temp_slope, humid_slope):
    """Predict phase and risk minute by minute from the learned cycle and trends."""
    phase = state["phase"]
    if phase is None:
        return []
    start = state["phase_start"]
    remaining = max(0.0, expected_length(phase) - (now - start))
    _, _, full_sun, _ = lux_thresholds()
    day_lux = state["day_lux_avg"] or full_sun
    night_lux = state["lux_lo"] if state["lux_lo"] is not None else 0.0

    points = []
    t = 0
    p, p_left, p_elapsed = phase, remaining, now - start
    while t <= FORECAST_HORIZON_S:
        ahead = min(t, TREND_MAX_AHEAD_S)
        temperature = latest["temperature"] + temp_slope * ahead
        humidity = clip(latest["humidity"] + humid_slope * ahead, 0.0, 100.0)
        if t == 0:
            lux = latest["lux"]
        else:
            lux = day_lux if p == "day" else night_lux
        risk = spore_risk(p, temperature, humidity, lux, p_elapsed)
        points.append(
            {
                "t": t,
                "phase": p,
                "risk": round(risk, 1),
                "temperature": round(temperature, 1),
                "humidity": round(humidity, 1),
                "lux": round(lux, 1),
            }
        )

        t += FORECAST_STEP_S
        p_left -= FORECAST_STEP_S
        p_elapsed += FORECAST_STEP_S
        while p_left <= 0:
            p = "night" if p == "day" else "day"
            overflow = -p_left
            p_left = expected_length(p) - overflow
            p_elapsed = overflow
    return points


# --- Edge Impulse forecast ---------------------------------------------------
MODEL_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "models", "xpores.eim")
AI_LED = {"calm": 0, "clearing": 1, "soon": 2, "storm": 3}  # LED matrix bars per forecast
# The model was trained with numbers as labels; this turns them back into words.
LABEL_NAMES = {"0": "calm", "1": "storm", "2": "clearing", "3": "soon"}
ai = {"model": None, "kind": None, "result": None, "error": None}
ai_history = deque(maxlen=900)  # (time, storm % right now) from the live alert
last_ai_label = None

try:
    if os.path.exists(MODEL_PATH):
        ai["model"] = EimModel(MODEL_PATH)
        labels = ai["model"].labels
        ai["kind"] = "regression" if labels == ["value"] else "classification"
        logger.info(f"AI model loaded ({ai['kind']}): labels {labels}")
        if ai["kind"] == "regression":
            logger.warning("Model is regression, not classification: retrain with a Classification block")
    else:
        logger.info("No AI model at models/xpores.eim: forecast uses the formula only")
except Exception as e:
    ai["error"] = str(e)
    logger.warning(f"Could not start AI model: {e}")


# --- Planet clock + weather forecast (Edge Impulse regression models) --------
PLANET_DAY_S = 300  # one planet day = 5 real minutes = 24 planet hours
MODELS_DIR = os.path.dirname(MODEL_PATH)
planet = {"start": time.time()}
weather_models = {}
weather = {"ts": 0, "forecast": None}

for _key in ("temperature", "humidity", "storm"):
    _path = os.path.join(MODELS_DIR, f"weather_{_key}.eim")
    if os.path.exists(_path):
        try:
            weather_models[_key] = EimModel(_path)
            logger.info(f"Weather model loaded: {_key}")
        except Exception as e:
            logger.warning(f"Could not start weather model {_key}: {e}")


# The usual day, worked out once per model (it only changes with a new model):
# value every quarter planet-hour, used to show "what the forecast expected".
USUAL_STEP_H = 0.25
usual_curve = {}
for _key, _model in weather_models.items():
    try:
        _vals = []
        for _i in range(int(24 / USUAL_STEP_H)):
            _out = _model.classify([_i * USUAL_STEP_H])
            _vals.append(100 * _out.get("1", 0.0) if _key == "storm" else _out["value"])
        usual_curve[_key] = _vals
    except Exception as e:
        logger.warning(f"Could not precompute usual {_key}: {e}")


def usual_at(key, hour):
    vals = usual_curve.get(key)
    if not vals:
        return None
    return vals[int(round((hour % 24) / USUAL_STEP_H)) % len(vals)]


def planet_hour(now=None):
    now = time.time() if now is None else now
    return ((now - planet["start"]) % PLANET_DAY_S) / PLANET_DAY_S * 24


def start_planet_day():
    """Restart the planet clock at 00:00 (for the demo: press when the props script starts)."""
    planet["start"] = time.time()
    weather["ts"] = 0
    return {"planet_hour": 0.0}


def weather_forecast():
    """Predicted temperature/humidity for each of the next 24 planet hours (cached 5 s)."""
    now = time.time()
    if not weather_models:
        return None
    if now - weather["ts"] < 5 and weather["forecast"] is not None:
        return weather["forecast"]
    h0 = planet_hour(now)
    points = []
    for step in range(25):
        h = (h0 + step) % 24
        p = {"in_hours": step, "planet_hour": round(h, 2)}
        for key, model in weather_models.items():
            try:
                out = model.classify([h])
                if key == "storm":  # classifier: "1" = storm, its confidence = storm chance
                    p["storm_chance"] = round(100 * out.get("1", 0.0))
                else:
                    p[key] = round(out["value"], 1)
            except Exception as e:
                logger.warning(f"Weather model {key} failed: {e}")
        points.append(p)
    weather.update(ts=now, forecast=points)
    return points


TEMP_MEMORY_H = 3.0  # how many planet hours a "warmer/cooler than usual" reading lingers
LIVE_REACH_H = 4  # how far ahead the live storm alert still counts (planet hours)


def blended_forecast(current_temp):
    """The usual day (models) corrected by what the sensors see right now.

    Temperature: the gap between the reading now and the usual value carries
    into the next hours and fades out (like a real short-term forecast).
    Storm: the live alert decides the next few hours, then the usual pattern
    takes over again. A note says when reality and the usual day disagree.
    """
    usual = weather_forecast()
    if not usual:
        return None
    probs = (ai["result"] or {}).get("probs") if ai["kind"] == "classification" else None
    if probs:
        live_now = 100 * (probs.get("storm", 0) + probs.get("clearing", 0))
        live_next = 100 * (probs.get("soon", 0) + probs.get("storm", 0))
    temp_gap = None
    if current_temp is not None and usual[0].get("temperature") is not None:
        temp_gap = current_temp - usual[0]["temperature"]

    points = []
    for p in usual:
        k = p["in_hours"]
        q = dict(p)
        if "temperature" in p:
            q["usual_temperature"] = p["temperature"]
            if temp_gap is not None:
                q["temperature"] = round(p["temperature"] + temp_gap * math.exp(-k / TEMP_MEMORY_H), 1)
        if "storm_chance" in p:
            q["usual_storm_chance"] = p["storm_chance"]
            if probs:
                if k == 0:
                    c = live_now
                elif k < LIVE_REACH_H:
                    w = (LIVE_REACH_H - k) / LIVE_REACH_H  # trust the live alert less further ahead
                    c = w * live_next + (1 - w) * p["storm_chance"]
                else:
                    c = p["storm_chance"]
                if k > 0 and ai["result"]["label"] == "calm":
                    c = min(c, p["storm_chance"])  # a calm reading can only lower the chance ahead
                q["storm_chance"] = round(c)
        points.append(q)

    note = None
    if probs:
        usual_now = usual[0].get("storm_chance")
        label = ai["result"]["label"]
        if usual_now is not None:
            if label == "calm" and usual_now >= 20:
                note = "Quieter than usual: storms are normally expected around now"
            elif label in ("storm", "soon") and usual_now < 10:
                note = "Unexpected storm: not part of the usual pattern"
    if temp_gap is not None and abs(temp_gap) >= 2 and note is None:
        note = f"{abs(temp_gap):.0f} °C {'warmer' if temp_gap > 0 else 'cooler'} than usual for this time"
    return {"points": points, "note": note}


PAST_HOURS = 12  # planet hours of measurements shown left of "Now"


def past_series(now):
    """Measured temperature and storm % for the last PAST_HOURS planet hours."""
    window = PAST_HOURS / 24 * PLANET_DAY_S
    with lock:
        temps = [(s["ts"], s["temperature"]) for s in history if now - s["ts"] <= window]
    storms = [(t, v) for t, v in ai_history if now - t <= window]
    out = []
    j = 0
    for ts, temp in temps[::2]:  # one point every ~2 s
        while j + 1 < len(storms) and storms[j + 1][0] <= ts:
            j += 1
        storm = round(storms[j][1]) if storms and storms[j][0] <= ts + 2 else None
        h = planet_hour(ts)
        ut, us = usual_at("temperature", h), usual_at("storm", h)
        out.append({"ago_h": round((now - ts) / PLANET_DAY_S * 24, 2), "temperature": temp, "storm": storm,
                    "usual_temperature": None if ut is None else round(ut, 1),
                    "usual_storm": None if us is None else round(us)})
    return out


def value_ago(now, seconds, key):
    """Sensor value about `seconds` ago from history (None if not enough history)."""
    target = now - seconds
    old = None
    for s in history:
        if s["ts"] <= target:
            old = s
        else:
            break
    if old is None:
        first = history[0] if history else None
        if first is None or now - first["ts"] < seconds * 0.75:
            return None
        old = first
    return old[key]


def ai_features(now, temperature, humidity):
    """The same 6 numbers the training CSV has, in the same order."""
    t20, h20 = value_ago(now, 20, "temperature"), value_ago(now, 20, "humidity")
    t60, h60 = value_ago(now, 60, "temperature"), value_ago(now, 60, "humidity")
    if None in (t20, h20, t60, h60):
        return None
    return [temperature, humidity, temperature - t20, humidity - h20,
            temperature - t60, humidity - h60]


def run_ai(now, temperature, humidity):
    global last_ai_label
    model = ai["model"]
    if model is None:
        return False
    with lock:
        feats = ai_features(now, temperature, humidity)
    if feats is None:
        return False
    try:
        probs = model.classify(feats)
    except Exception as e:
        ai["error"] = str(e)
        logger.warning(f"AI classify failed: {e}")
        return False
    if ai["kind"] == "regression":
        ai["result"] = {"value": round(probs.get("value", 0.0), 2), "features": [round(f, 2) for f in feats]}
        return False  # don't drive the LEDs from a regression model
    probs = {LABEL_NAMES.get(k, k): v for k, v in probs.items()}
    label = max(probs, key=probs.get)
    ai_history.append((now, 100 * (probs.get("storm", 0) + probs.get("clearing", 0))))
    ai["result"] = {
        "label": label,
        "confidence": round(probs[label], 2),
        "probs": {k: round(v, 2) for k, v in probs.items()},
    }
    if label != last_ai_label:
        last_ai_label = label
        logger.info(f"AI forecast: {label} ({probs[label]:.0%})")
        try:
            Bridge.notify("show_risk", AI_LED.get(label, 0))
        except Exception as e:
            logger.warning(f"Could not update LED matrix: {e}")
    return True


def on_sensor_data(temperature: float, humidity: float):
    global last_level
    now = time.time()
    with lock:
        # No light sensor: day/night runs on the clock
        advance_phase_by_clock(now)
        lux = 0.0
        day_elapsed = now - state["phase_start"]
        risk = spore_risk(state["phase"], temperature, humidity, lux, day_elapsed)
        history.append(
            {
                "ts": now,
                "temperature": round(temperature, 1),
                "humidity": round(humidity, 1),
                "lux": round(lux, 1),
                "risk": round(risk, 1),
                "phase": state["phase"],
            }
        )

    recorder.add_sample(temperature, humidity, planet_hour(now))
    if run_ai(now, temperature, humidity):
        return  # the AI drives the LED matrix

    level, name = risk_level(risk)
    if level != last_level:
        last_level = level
        logger.info(f"Spore risk now {name} ({risk:.0f})")
        try:
            Bridge.notify("show_risk", level)
        except Exception as e:
            logger.warning(f"Could not update LED matrix: {e}")


def get_status():
    now = time.time()
    with lock:
        if not history:
            return {"ready": False}
        latest = history[-1]
        phase = state["phase"]
        elapsed = now - state["phase_start"]
        remaining = max(0.0, expected_length(phase) - elapsed)
        temp_slope = trend("temperature", now)
        humid_slope = trend("humidity", now)
        lux_slope = trend("lux", now)
        forecast = build_forecast(now, latest, temp_slope, humid_slope)
        day_lux, night_lux, full_sun, adaptive = lux_thresholds()
        # Downsample history to one point every 10 s for the chart
        samples = list(history)[::10] + [latest]
        known = state["phase_start_known"]
        cycle = {"day": expected_length("day"), "night": expected_length("night")}

    level, name = risk_level(latest["risk"])
    next_danger = next((p["t"] for p in forecast if p["risk"] >= LEVELS[2][0]), None)
    next_safe = next((p["t"] for p in forecast if p["risk"] < LEVELS[0][0]), None)
    avg_risk = sum(p["risk"] for p in forecast) / len(forecast) if forecast else latest["risk"]
    if avg_risk <= SAFE_AVG_RISK:
        safe_days = LONG_STAY_DAYS
    else:
        safe_days = int(LONG_STAY_DAYS * SAFE_AVG_RISK / avg_risk)

    return {
        "ready": True,
        "now": now,
        "current": latest,
        "level": level,
        "level_name": name,
        "phase": phase,
        "phase_elapsed": elapsed,
        "phase_remaining": remaining,
        "cycle_calibrated": known,
        "cycle": cycle,  # expected day/night lengths in seconds (defaults until learned)
        "next_danger_in": next_danger,
        "next_safe_in": next_safe,
        "stay": {
            "safe_days": safe_days,  # 0 = not safe to stay even one day
            "long_term_days": LONG_STAY_DAYS,
            "avg_risk": round(avg_risk, 1),
        },
        "trends": {
            "temperature": round(temp_slope * 60, 2),  # °C per minute
            "humidity": round(humid_slope * 60, 2),  # % per minute
            "lux": round(lux_slope * 60, 1),  # lx per minute
        },
        "thresholds": {
            "day_lux": round(day_lux),
            "night_lux": round(night_lux),
            "full_sun_lux": round(full_sun),
            "adaptive": adaptive,
        },
        "forecast": forecast,
        "history": samples,
        "ai": {"kind": ai["kind"], "result": ai["result"], "error": ai["error"]},
        "planet": {"hour": round(planet_hour(now), 2), "day_s": PLANET_DAY_S},
        "weather": blended_forecast(latest.get("temperature")),
        "past": past_series(now),
    }


Bridge.provide("sensor_data", on_sensor_data)
Bridge.provide("diag", lambda msg: logger.info(f"sketch: {msg}"))

ui = WebUI()
ui.expose_api("GET", "/status", get_status)

# --- Logbook (recorder.py) ------------------------------------------------------
ui.expose_api("GET", "/logbook/status", recorder.status)
ui.expose_api("GET", "/logbook/start", recorder.start)
ui.expose_api("GET", "/logbook/stop", recorder.stop)
ui.expose_api("GET", "/logbook/storm", recorder.toggle_storm)


def download_logbook():
    return Response(
        recorder.download_zip(),
        media_type="application/zip",
        headers={"Content-Disposition": 'attachment; filename="xpores-logbook.zip"'},
    )


ui.expose_api("GET", "/logbook/download", download_logbook)


# --- Camp spot: is this place spore-friendly? (first sketch's logic) ---------
CAMP_LEVELS = [(20, "good"), (45, "ok"), (70, "risky"), (101, "bad")]


def camp_check(seconds: int = 10):
    """Average the last few seconds of readings at this spot and judge it.

    Spore score = the first sketch's felt-temperature curve (warm + humid air
    = spore-friendly). Safe stay = LONG_STAY_DAYS when clean, shrinking as
    the score rises (LONG_STAY_DAYS x SAFE_AVG_RISK / score).
    """
    now = time.time()
    with lock:
        recent = [s for s in history if now - s["ts"] <= max(3, min(60, seconds))]
    if not recent:
        return {"ready": False}
    temp = sum(s["temperature"] for s in recent) / len(recent)
    hum = sum(s["humidity"] for s in recent) / len(recent)
    score = spore_risk(None, temp, hum, 0, 0)
    days = LONG_STAY_DAYS if score <= SAFE_AVG_RISK else int(LONG_STAY_DAYS * SAFE_AVG_RISK / score)
    level = next(name for limit, name in CAMP_LEVELS if score < limit)
    return {"ready": True, "temperature": round(temp, 1), "humidity": round(hum, 1),
            "spores": round(score), "days": days, "level": level, "samples": len(recent)}


ui.expose_api("GET", "/camp/check", camp_check)
ui.expose_api("GET", "/planet/start", start_planet_day)

App.run()
