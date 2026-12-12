// R2 design wiring: output-shaft MT6701 on each of the RP2040's two I2C buses.
// Emits uncalibrated single-turn sensor angles over USB CDC. No motor outputs.
#include <Wire.h>

constexpr uint8_t ADDRESS = 0x06;
constexpr unsigned long BUS_HZ = 100000;
constexpr unsigned long SAMPLE_MS = 50;

void setup() {
  Serial.begin(115200);
  Wire.setSDA(0);
  Wire.setSCL(1);
  Wire1.setSDA(2);
  Wire1.setSCL(3);
  Wire.begin();
  Wire1.begin();
  Wire.setClock(BUS_HZ);
  Wire1.setClock(BUS_HZ);
}

// MagnTek rev 1.8, section 7.7.2, figure 20. Write the register pointer, not a register value.
int readByteAt(TwoWire &bus, uint8_t reg, uint8_t &data) {
  bus.beginTransmission(ADDRESS);
  bus.write(reg);
  int status = bus.endTransmission(false);
  if (status != 0) return status;
  if (bus.requestFrom(ADDRESS, static_cast<size_t>(1), true) != 1) return -1;
  data = static_cast<uint8_t>(bus.read());
  return 0;
}

void printAngle(TwoWire &bus) {
  uint8_t hi = 0, lo = 0;
  int status = readByteAt(bus, 0x03, hi);
  if (status == 0) status = readByteAt(bus, 0x04, lo);
  if (status != 0) {
    Serial.print("{\"ok\":false,\"raw\":null,\"deg\":null,\"i2c_status\":");
    Serial.print(status);
  } else {
    uint16_t raw = (static_cast<uint16_t>(hi) << 6) | (lo >> 2);
    Serial.print("{\"ok\":true,\"raw\":");
    Serial.print(raw);
    Serial.print(",\"deg\":");
    Serial.print(raw * (360.0 / 16384.0), 4);
    Serial.print(",\"i2c_status\":0");
  }
  Serial.print('}');
}

void loop() {
  static unsigned long previous = 0;
  unsigned long now = millis();
  if (now - previous < SAMPLE_MS || !Serial) return;
  previous = now;
  Serial.print("{\"source\":\"r2_mt6701\",\"ms\":");
  Serial.print(now);
  Serial.print(",\"J1\":");
  printAngle(Wire);
  Serial.print(",\"J2\":");
  printAngle(Wire1);
  Serial.println('}');
}

