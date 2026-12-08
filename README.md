# 🧫 Xpores

Xpores is a survival device for a planet with **toxic spore storms**. Nights are cool and calm, days
get hot, and during the day huge storms of spores can blow in. Xpores helps the crew decide:

- **when it is safe to go out and scout** (Forecast),
- **whether a cave is safe to camp in, and for how long** (Camp spot),
- and it **keeps a logbook of the weather** so its AI gets better every day on the planet (Logbook).

> **Planet time:** one planet day lasts **5 real minutes** (24 planet hours). Night is the first
> 90 seconds (00:00 to about 07:00). This keeps a full day short enough to demo.

---

## The three tabs

### Forecast
- **Status:** what the sensor AI sees right now, and how sure it is:
  **CLEAR** (green) · **POTENTIAL DANGER** (yellow, a storm is building) ·
  **DANGER** (red, storm now) · **CALMING** (blue, the storm is ending).
- **Clock:** time of day on the planet.
- **Spore storm forecast:** storm chance for the **last 12 h (measured)** and the **next 24 h (forecast)**.
- **Temperature:** temperature forecast for the **last 12 h (measured)** and the **next 24 h (forecast)**.

The forecast starts from **what usually happens at each time of day** (learned from the logbook)
and **corrects the next few hours with what the sensor sees right now**. If a storm is building now,
the next hours go up even if storms are unusual at this time.

### Camp spot
Press **Check this spot**: Xpores measures the air for 10 seconds and answers
**GOOD SPOT / OK SPOT / RISKY / DON'T CAMP** with **"Safe to stay for about X days"**.

Spores grow in warm, humid air, so a warm, humid cave is probably full of them.
- *feels like* = temperature + 0.1 × (humidity − 50)
- *spores %* comes from a curve: under 15 °C clean, 15 to 25 low, 25 to 35 high, over 35 toxic
- *safe stay* = 14 days when clean, otherwise 14 × 10 ÷ spores %

### Logbook
- **Start recording** saves the weather once a second, like a weather station:
  time, planet time, temperature, humidity.
- **Mark spore storm**: tap when a storm is *really* happening and again when it is over.
  The sensor cannot see spores, so these marks are what teaches the AI what a storm looks like.
- **Download** gives one file, `xpores-logbook.zip`, with the full weather log and three files
  ready for Edge Impulse (see below).

---

## The AI (Edge Impulse)

Xpores uses three small models trained in [Edge Impulse](https://studio.edgeimpulse.com) and
deployed for **Arduino UNO Q** (`.eim` files in `models/`). Together they use about 1 % of the board.

| Model file | Learns | From | Type |
|---|---|---|---|
| `models/xpores.eim` | the live status (clear / storm coming / storm / calming) | temperature, humidity and how fast they changed in the last 20 s and 60 s | Classification |
| `models/weather_storm.eim` | storm chance at each time of day | planet hour | Classification |
| `models/weather_temperature.eim` | usual temperature at each time of day | planet hour | Regression |

Labels in the training files are numbers, because Edge Impulse asked for numbers:
status `0` clear, `1` storm, `2` calming, `3` storm coming; storm forecast `0` no storm, `1` storm.

### Making the AI better (every day on the planet)
1. **Logbook → Start recording**, mark storms as they happen, **Stop**.
2. **Download**, then unzip `xpores-logbook.zip` (double-click on a Mac).
3. In Edge Impulse, for each file in `for-edge-impulse/` (one project at a time):
   Data acquisition → CSV Wizard → *not time-series* → pick the label column (see `README.txt` in the zip)
   → Create impulse: **Raw data** + **Classification** (or **Regression** for temperature)
   → Generate features → train (learning rate **0.005**, **300** cycles)
   → Deployment: **Arduino UNO Q**, **float32** → download the `.eim`.
4. Replace the matching file in `models/` and restart the app.