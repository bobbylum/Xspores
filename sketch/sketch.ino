// Spore Detector - MCU side
// Reads Modulino Thermo (temperature, humidity),
// streams the samples to Python and shows the spore risk level on the LED matrix.

#include <Arduino_RouterBridge.h>
#include <Arduino_Modulino.h>
#include <Arduino_LED_Matrix.h>

ModulinoThermo thermo;
Arduino_LED_Matrix matrix;

const unsigned long SAMPLE_INTERVAL_MS = 1000;
unsigned long lastSample = 0;

bool thermoOk = false;

// Draws the risk level (0 = safe .. 3 = danger) as a rising bar graph.
void drawRisk(int level) {
  uint8_t frame[104] = {0};
  if (level < 0) level = 0;
  if (level > 3) level = 3;

  // Bars: 4 columns-groups, filled up to the current level, taller on the right
  for (int bar = 0; bar <= level; bar++) {
    int height = 2 + bar * 2;          // 2, 4, 6, 8 rows
    int x0 = bar * 3 + 1;              // columns 1-2, 4-5, 7-8, 10-11
    for (int x = x0; x < x0 + 2; x++) {
      for (int y = 8 - height; y < 8; y++) {
        frame[y * 13 + x] = 3 + bar + (bar == 3 ? 1 : 0);  // brighter when higher
      }
    }
  }
  matrix.draw(frame);
}

void showRisk(int level) {
  drawRisk(level);
}

void setup() {
  Serial.begin(115200);
  Bridge.begin();
  Bridge.provide("show_risk", showRisk);

  matrix.begin();
  matrix.setGrayscaleBits(3);

  delay(1500);  // give the Linux side time to connect so these messages arrive
  Bridge.notify("diag", "sketch started, scanning sensor connector");
  Wire1.begin();
  String found = "";
  for (uint8_t a = 1; a < 127; a++) {
    Wire1.beginTransmission(a);
    if (Wire1.endTransmission() == 0) found += String(a, HEX) + " ";
  }
  Bridge.notify("diag", "I2C devices found: " + (found.length() ? found : String("none")));

  Modulino.begin(Wire1);
  Bridge.notify("diag", "starting thermo");
  thermoOk = thermo.begin();
  Bridge.notify("diag", thermoOk ? "thermo OK" : "thermo NOT found");
  Bridge.notify("diag", "setup done");
  Serial.println(thermoOk ? "Modulino Thermo found" : "Modulino Thermo NOT found");
}

void loop() {
  unsigned long now = millis();
  if (now - lastSample < SAMPLE_INTERVAL_MS) return;
  lastSample = now;

  // Retry detection if a module was plugged in late
  if (!thermoOk) thermoOk = thermo.begin();

  float temperature = thermoOk ? thermo.getTemperature() : -1;
  float humidity = thermoOk ? thermo.getHumidity() : -1;

  if(temperature < 0){
    Serial.println("Temerature is NAN");
  }
  if(humidity < 0){
    Serial.println("Humidity is NAN");
  }

  Bridge.notify("sensor_data", temperature, humidity);
}
