// ArmStudio's toolchain check. Serial output only, compatible with Arduino Uno.
void setup() {
  Serial.begin(115200);
}

void loop() {
  Serial.print("ArmStudio tick ");
  Serial.println(millis());
  delay(1000);
}

