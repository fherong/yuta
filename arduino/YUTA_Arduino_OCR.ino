
#include <Wire.h>
#include <Keypad.h>
#include <LiquidCrystal_I2C.h>
#include <string.h>
#include <stdlib.h>
#include <math.h>
#include <avr/pgmspace.h>

// =====================================================
// Y.U.T.A. - ARDUINO MEGA 2560
// TESTING VERSION
// No physical AUX wiring check
// No IR calculations
// Serial: 9600 baud
// =====================================================

LiquidCrystal_I2C lcd(0x27, 20, 4);

#define SERIAL_BAUD 9600
#define MAX_MOTORS 20
#define MAX_EMPLOYEES 25
#define MOTOR_ID_LENGTH 20

struct Motor {
  char id[MOTOR_ID_LENGTH + 1];
  char name[35];
  float ratedVoltage;
};

struct Employee {
  char id[45];
  char name[45];
};

Motor motors[MAX_MOTORS];
Employee employees[MAX_EMPLOYEES];

int motorCount = 0;
int selectedMotor = 0;
int employeeCount = 0;
int selectedEmployee = 0;

bool readyScreenShown = false;
bool operatorLoggedIn = false;

enum SaveResult {
  SAVE_FAILED,
  SAVE_SYNCED,
  SAVE_QUEUED
};

enum OcrResponseType {
  OCR_RESPONSE_IGNORED,
  OCR_RESPONSE_VALUE,
  OCR_RESPONSE_OVER_RANGE,
  OCR_RESPONSE_METER_ERROR,
  OCR_RESPONSE_ERROR
};

const byte ROWS = 4;
const byte COLS = 4;

char keys[ROWS][COLS] = {
  {'1', '2', '3', 'A'},
  {'4', '5', '6', 'B'},
  {'7', '8', '9', 'C'},
  {'*', '0', '#', 'D'}
};

byte rowPins[ROWS] = {41, 40, 39, 38};
byte colPins[COLS] = {37, 36, 35, 34};

Keypad keypad = Keypad(
  makeKeymap(keys),
  rowPins,
  colPins,
  ROWS,
  COLS
);

float irValues[6];
float measuredVoltage = 0;

const char* measurementNames[6] = {
  "L1-L2",
  "L2-L3",
  "L3-L1",
  "L1-G",
  "L2-G",
  "L3-G"
};

char employeeId[50] = "N/A";
char operatorName[50] = "Arduino Operator";

// =====================================================
// LCD FUNCTIONS
// =====================================================

void showMessage(
  String line1,
  String line2 = "",
  String line3 = "",
  String line4 = ""
) {
  lcd.clear();

  lcd.setCursor(0, 0);
  lcd.print(line1.substring(0, 20));

  lcd.setCursor(0, 1);
  lcd.print(line2.substring(0, 20));

  lcd.setCursor(0, 2);
  lcd.print(line3.substring(0, 20));

  lcd.setCursor(0, 3);
  lcd.print(line4.substring(0, 20));
}

void showFlashMessage(
  const __FlashStringHelper* line1,
  const __FlashStringHelper* line2 = nullptr,
  const __FlashStringHelper* line3 = nullptr,
  const __FlashStringHelper* line4 = nullptr
) {
  lcd.clear();

  lcd.setCursor(0, 0);
  if (line1) lcd.print(line1);
  lcd.setCursor(0, 1);
  if (line2) lcd.print(line2);
  lcd.setCursor(0, 2);
  if (line3) lcd.print(line3);
  lcd.setCursor(0, 3);
  if (line4) lcd.print(line4);
}

// =====================================================
// SERIAL MOTOR LIST
// =====================================================

void processMotorLine(char* line) {
  if (strncmp(line, "MOTOR|", 6) != 0) return;
  if (motorCount >= MAX_MOTORS) return;

  char* id = line + 6;
  char* name = strchr(id, '|');

  if (!name) return;

  *name = '\0';
  name++;

  char* voltage = strchr(name, '|');

  if (!voltage) return;

  *voltage = '\0';
  voltage++;

  if (strlen(id) == 0 || strlen(id) > MOTOR_ID_LENGTH || strlen(name) == 0) return;

  for (int i = 0; i < motorCount; i++) {
    if (strcmp(motors[i].id, id) == 0) return;
  }

  strncpy(
    motors[motorCount].id,
    id,
    sizeof(motors[motorCount].id) - 1
  );

  motors[motorCount].id[
    sizeof(motors[motorCount].id) - 1
  ] = '\0';

  strncpy(
    motors[motorCount].name,
    name,
    sizeof(motors[motorCount].name) - 1
  );

  motors[motorCount].name[
    sizeof(motors[motorCount].name) - 1
  ] = '\0';

  motors[motorCount].ratedVoltage = atof(voltage);

  motorCount++;
}

void requestMotorList() {
  motorCount = 0;

  showMessage(
    "Y.U.T.A.",
    "Connecting to Pi...",
    "Retrieving motors",
    "Please wait..."
  );

  Serial.println("LIST?");

  unsigned long startTime = millis();

  char buffer[150];
  int index = 0;
  bool receivedEnd = false;

  while (millis() - startTime < 15000) {
    while (Serial.available()) {
      char c = Serial.read();

      if (c == '\n' || c == '\r') {
        if (index > 0) {
          buffer[index] = '\0';

          if (strcmp(buffer, "END") == 0) {
            receivedEnd = true;
            index = 0;
            break;
          }

          processMotorLine(buffer);
          index = 0;
        }
      }
      else if (index < sizeof(buffer) - 1) {
        buffer[index++] = c;
      }
    }

    if (receivedEnd) break;
  }

  if (!receivedEnd) {
    showMessage(
      "CONNECTION TIMEOUT",
      "No response from Pi",
      "Press D to retry"
    );

    delay(1500);
    return;
  }

  selectedMotor = 0;

  if (motorCount == 0) {
    showMessage(
      "NO MOTORS FOUND",
      "Check Firebase",
      "Check Pi gateway",
      "Press D to retry"
    );

    delay(1500);
    return;
  }

  showMessage(
    "MOTOR LIST UPDATED",
    "Motors received:",
    String(motorCount)
  );

  delay(1200);
}

void showCameraIpAddress() {
  showMessage("CAMERA PREVIEW IP", "Checking Pi network...");
  Serial.println("CAMERA_IP?");

  char buffer[64];
  int index = 0;
  bool receivedAddress = false;
  unsigned long startTime = millis();

  while (millis() - startTime < 5000 && !receivedAddress) {
    while (Serial.available()) {
      char character = Serial.read();
      if (character == '\r') continue;

      if (character == '\n') {
        buffer[index] = '\0';
        if (strncmp(buffer, "CAMERA_IP|", 10) == 0) {
          memmove(buffer, buffer + 10, strlen(buffer + 10) + 1);
          receivedAddress = true;
          break;
        }
        index = 0;
      } else if (index < sizeof(buffer) - 1) {
        buffer[index++] = character;
      }
    }
  }

  if (receivedAddress && strcmp(buffer, "UNAVAILABLE") != 0) {
    showMessage(
      "CAMERA PREVIEW IP",
      String(buffer),
      "Port: 8080",
      "# = BACK"
    );
  } else {
    showMessage(
      "CAMERA IP UNAVAILABLE",
      "Check Pi Wi-Fi",
      "Try again later",
      "# = BACK"
    );
  }

  while (keypad.getKey() != '#') {
    delay(50);
  }
  readyScreenShown = false;
}

// =====================================================
// MOTOR SELECTION
// =====================================================

void displayMotorList() {
  lcd.clear();

  int startIndex = (selectedMotor / 3) * 3;

  lcd.setCursor(0, 0);
  lcd.print("A:N B:P #:OK D:REF");

  for (int row = 0; row < 3; row++) {
    int motorIndex = startIndex + row;

    lcd.setCursor(0, row + 1);
    lcd.print("                    ");

    if (motorIndex >= motorCount) continue;

    lcd.setCursor(0, row + 1);

    lcd.print(motorIndex == selectedMotor ? ">" : " ");
    lcd.print(motorIndex + 1);
    lcd.print(". ");
    lcd.print(
      String(motors[motorIndex].name).substring(0, 15)
    );
  }
}

int selectMotor() {
  if (motorCount == 0) {
    requestMotorList();
  }

  if (motorCount == 0) return -1;

  int displayedMotor = -1;
  while (true) {
    if (displayedMotor != selectedMotor) {
      displayMotorList();
      displayedMotor = selectedMotor;
    }

    char key = keypad.getKey();

    if (!key) continue;

    if (key == 'A') {
      selectedMotor++;

      if (selectedMotor >= motorCount) {
        selectedMotor = 0;
      }
    }
    else if (key == 'B') {
      selectedMotor--;

      if (selectedMotor < 0) {
        selectedMotor = motorCount - 1;
      }
    }
    else if (key == '#') {
      return selectedMotor;
    }
    else if (key == 'D') {
      requestMotorList();

      if (motorCount == 0) return -1;
      displayedMotor = -1;
    }
    else if (key == 'C') {
      return -1;
    }
  }
}

// =====================================================
// EMPLOYEE LOGIN
// =====================================================

void processEmployeeLine(char* line) {
  if (strncmp(line, "EMPLOYEE|", 9) != 0) return;
  if (employeeCount >= MAX_EMPLOYEES) return;

  char* id = line + 9;
  char* name = strchr(id, '|');
  if (!name) return;
  *name = '\0';
  name++;

  char* suffix = strchr(name, '|');
  if (!suffix) return;
  *suffix = '\0';

  if (strlen(id) == 0 || strlen(name) == 0) return;

  for (int i = 0; i < employeeCount; i++) {
    if (strcmp(employees[i].id, id) == 0) return;
  }

  strncpy(employees[employeeCount].id, id, sizeof(employees[employeeCount].id) - 1);
  employees[employeeCount].id[sizeof(employees[employeeCount].id) - 1] = '\0';

  strncpy(employees[employeeCount].name, name, sizeof(employees[employeeCount].name) - 1);
  employees[employeeCount].name[sizeof(employees[employeeCount].name) - 1] = '\0';

  employeeCount++;
}

bool requestEmployeeList() {
  employeeCount = 0;

  showMessage(
    "EMPLOYEE LOGIN",
    "Connecting to Pi...",
    "Loading eligible staff",
    "Please wait..."
  );

  Serial.println("EMPLOYEES?");

  unsigned long startTime = millis();
  char buffer[150];
  int index = 0;
  bool receivedEnd = false;
  bool unavailable = false;

  while (millis() - startTime < 15000) {
    while (Serial.available()) {
      char c = Serial.read();

      if (c == '\n' || c == '\r') {
        if (index == 0) continue;

        buffer[index] = '\0';
        index = 0;

        if (strcmp(buffer, "END") == 0) {
          receivedEnd = true;
          break;
        }

        if (strncmp(buffer, "EMPLOYEE_ERROR|", 15) == 0) {
          unavailable = true;
        } else {
          processEmployeeLine(buffer);
        }
      } else if (index < sizeof(buffer) - 1) {
        buffer[index++] = c;
      }
    }

    if (receivedEnd) break;
  }

  if (!receivedEnd || unavailable || employeeCount == 0) {
    if (!receivedEnd) {
      showMessage(
        "PI NOT RESPONDING",
        "Check gateway/cable",
        "Check SERIAL_PORT",
        "Press A to retry"
      );
    } else if (unavailable) {
      showMessage(
        "FIREBASE UNAVAILABLE",
        "Check network/auth",
        "Pi gateway connection",
        "Press A to retry"
      );
    } else {
      showMessage(
        "NO ELIGIBLE STAFF",
        "PIN must be 8-12",
        "numeric digits only",
        "Reset in website"
      );
    }

    delay(1500);
    return false;
  }

  selectedEmployee = 0;
  return true;
}

void formatEmployeeIdSuffix(const char* employeeIdValue, char suffix[4]) {
  int digitCount = 0;

  for (const char* character = employeeIdValue; *character; character++) {
    if (*character < '0' || *character > '9') continue;

    if (digitCount < 3) {
      suffix[digitCount++] = *character;
    } else {
      suffix[0] = suffix[1];
      suffix[1] = suffix[2];
      suffix[2] = *character;
    }
  }

  suffix[3] = '\0';
  if (digitCount == 0) strcpy(suffix, "---");
}

void displayEmployeeList() {
  lcd.clear();

  int startIndex = (selectedEmployee / 3) * 3;
  lcd.setCursor(0, 0);
  lcd.print("A:N B:P #:OK C:BACK");

  for (int row = 0; row < 3; row++) {
    int employeeIndex = startIndex + row;
    lcd.setCursor(0, row + 1);
    lcd.print("                    ");

    if (employeeIndex >= employeeCount) continue;

    lcd.setCursor(0, row + 1);
    lcd.print(employeeIndex == selectedEmployee ? ">" : " ");
    lcd.print(String(employees[employeeIndex].name).substring(0, 13));
    lcd.setCursor(14, row + 1);
    lcd.print("ID:");
    char suffix[4];
    formatEmployeeIdSuffix(employees[employeeIndex].id, suffix);
    lcd.print(suffix);
  }
}

int selectEmployee() {
  int displayedEmployee = -1;
  while (employeeCount > 0) {
    if (displayedEmployee != selectedEmployee) {
      displayEmployeeList();
      displayedEmployee = selectedEmployee;
    }

    char key = keypad.getKey();
    if (!key) continue;

    if (key == 'A') {
      selectedEmployee = (selectedEmployee + 1) % employeeCount;
    } else if (key == 'B') {
      selectedEmployee = (selectedEmployee + employeeCount - 1) % employeeCount;
    } else if (key == '#') {
      return selectedEmployee;
    } else if (key == 'C') {
      return -1;
    } else if (key == 'D') {
      return requestEmployeeList() ? selectedEmployee : -1;
    }
  }

  return -1;
}

bool waitForEmployeeLoginResponse() {
  unsigned long startTime = millis();
  char buffer[80];
  int index = 0;

  while (millis() - startTime < 15000) {
    while (Serial.available()) {
      char c = Serial.read();

      if (c == '\n' || c == '\r') {
        if (index == 0) continue;

        buffer[index] = '\0';
        index = 0;
        if (strcmp(buffer, "LOGIN|OK") == 0) return true;
        if (strcmp(buffer, "LOGIN|ERROR") == 0) return false;
      } else if (index < sizeof(buffer) - 1) {
        buffer[index++] = c;
      }
    }
  }

  return false;
}

void showEmployeePinPrompt(int employeeIndex, const String &pin) {
  String pinMask = "";
  for (unsigned int i = 0; i < pin.length(); i++) pinMask += '*';

  char suffix[4];
  formatEmployeeIdSuffix(employees[employeeIndex].id, suffix);
  showMessage(
    String(F("PIN: ")) + String(employees[employeeIndex].name).substring(0, 15),
    String(F("ID ending: ")) + String(suffix),
    String(F("PIN: ")) + pinMask,
    String(F("# OK * DEL D BACK"))
  );
}

bool loginOperator() {
  operatorLoggedIn = false;
  strcpy(employeeId, "N/A");
  strcpy(operatorName, "Arduino Operator");

  if (!requestEmployeeList()) return false;

  int employeeIndex = selectEmployee();
  if (employeeIndex < 0) return false;

  for (int attempt = 1; attempt <= 3; attempt++) {
    String pin = "";
    bool retryPin = false;
    showEmployeePinPrompt(employeeIndex, pin);

    while (!retryPin) {
      char key = keypad.waitForKey();

      if (key >= '0' && key <= '9') {
        if (pin.length() < 12) {
          pin += key;
          showEmployeePinPrompt(employeeIndex, pin);
        }
      } else if (key == '*') {
        if (pin.length() > 0) pin.remove(pin.length() - 1);
        showEmployeePinPrompt(employeeIndex, pin);
      } else if (key == 'D') {
        pin.remove(0);
        return false;
      } else if (key == '#') {
        if (pin.length() < 8 || pin.length() > 12) {
          showMessage("PIN MUST BE 8-12", "Enter digits only");
          delay(1000);
          showEmployeePinPrompt(employeeIndex, pin);
          continue;
        }

        Serial.print("LOGIN|");
        Serial.print(employees[employeeIndex].id);
        Serial.print("|");
        Serial.println(pin);
        pin.remove(0);

        showMessage("VERIFYING PIN", "Please wait...");
        if (waitForEmployeeLoginResponse()) {
          strncpy(employeeId, employees[employeeIndex].id, sizeof(employeeId) - 1);
          employeeId[sizeof(employeeId) - 1] = '\0';
          strncpy(operatorName, employees[employeeIndex].name, sizeof(operatorName) - 1);
          operatorName[sizeof(operatorName) - 1] = '\0';
          operatorLoggedIn = true;
          showMessage(
            "LOGIN SUCCESSFUL",
            String(operatorName).substring(0, 20),
            "Operator confirmed"
          );
          delay(1500);
          return true;
        }

        retryPin = true;
        showMessage(
          "LOGIN FAILED",
          "Incorrect PIN or",
          "Pi connection error",
          "Try " + String(attempt) + " of 3"
        );
        delay(1500);
      }
    }
  }

  return false;
}

bool waitForShutdownResponse() {
  unsigned long startTime = millis();
  char buffer[sizeof("SHUTDOWN|STARTING")];
  int index = 0;

  while (millis() - startTime < 5000) {
    while (Serial.available()) {
      char character = Serial.read();
      if (character == '\n' || character == '\r') {
        if (index == 0) continue;
        buffer[index] = '\0';
        index = 0;
        if (strcmp_P(buffer, PSTR("SHUTDOWN|STARTING")) == 0) return true;
        if (strcmp_P(buffer, PSTR("SHUTDOWN|ERROR")) == 0) return false;
      } else if (index < sizeof(buffer) - 1) {
        buffer[index++] = character;
      }
    }
  }

  return false;
}

void requestPiShutdown() {
  showFlashMessage(
    F("SHUT DOWN PI?"),
    F("# = YES"),
    F("* or D = CANCEL"),
    F("Choose carefully")
  );

  while (true) {
    char key = keypad.getKey();
    if (key == '*' || key == 'D') {
      showFlashMessage(F("SHUTDOWN CANCELLED"));
      delay(1000);
      return;
    }
    if (key != '#') continue;

    showFlashMessage(F("REQUESTING SHUTDOWN"), F("Please wait..."));
    Serial.println("SHUTDOWN");

    if (!waitForShutdownResponse()) {
      showFlashMessage(
        F("SHUTDOWN FAILED"),
        F("Check Pi gateway"),
        F("Try again later")
      );
      delay(2500);
      return;
    }

    showFlashMessage(
      F("PI SHUTTING DOWN"),
      F("Wait 30 seconds"),
      F("Then disconnect power"),
      F("Do not unplug early")
    );
    delay(30000);
    showFlashMessage(
      F("SHUTDOWN REQUESTED"),
      F("Pi should be off"),
      F("Power may now be"),
      F("disconnected")
    );
    while (true) delay(1000);
  }
}

// =====================================================
// NUMERIC INPUT
// # = Confirm
// * = Backspace
// A = Decimal
// D = Cancel
// =====================================================

bool readNumber(String prompt, float &value) {
  String input = "";

  lcd.clear();
  lcd.setCursor(0, 0);
  lcd.print(prompt.substring(0, 20));

  while (true) {
    lcd.setCursor(0, 2);
    lcd.print("A=DECIMAL *=DELETE");

    lcd.setCursor(0, 1);
    lcd.print("                    ");

    lcd.setCursor(0, 1);
    lcd.print("Value: " + input);

    lcd.setCursor(0, 3);
    lcd.print("#=ENTER D=CANCEL");

    char key = keypad.getKey();

    if (!key) continue;

    if (key >= '0' && key <= '9') {
      if (input.length() < 10) {
        input += key;
      }
    }
    else if (key == 'A') {
      if (input.indexOf('.') == -1) {
        if (input.length() == 0) {
          input = "0.";
        } else {
          input += '.';
        }
      }
    }
    else if (key == '*') {
      if (input.length() > 0) {
        input.remove(input.length() - 1);
      }
    }
    else if (key == '#') {
      if (input.length() > 0) {
        value = input.toFloat();

        if (isfinite(value) && value >= 0) {
          return true;
        }
      }

      showMessage(
        "INVALID VALUE",
        "Enter a valid number"
      );

      delay(1000);
    }
    else if (key == 'D') {
      return false;
    }
  }
}

// =====================================================
// SAFETY CONFIRMATION - TESTING ONLY
// No physical AUX input check
// =====================================================

bool verifySafety(bool &auxSafe, bool &voltageSafe) {
  auxSafe = false;
  voltageSafe = false;

  // STEP 1: NC AUXILIARY CONFIRMATION

  showMessage(
    "NC AUXILIARY CHECK",
    "Is NC contact CLOSED?",
    "Contactor must be OFF",
    "A=YES D=NO"
  );

  while (true) {
    char key = keypad.getKey();

    if (key == 'A') {
      auxSafe = true;

      showMessage(
        "AUXILIARY CONFIRMED",
        "Operator selected YES",
        "Proceeding..."
      );

      Serial.println("AUX|YES");

      delay(1500);
      break;
    }

    else if (key == 'D') {
      auxSafe = false;

      showMessage(
        "AUX CHECK FAILED",
        "Operator selected NO",
        "Testing blocked"
      );

      Serial.println("AUX|NO");

      delay(2000);
      return false;
    }
  }

  // STEP 2: MANUAL VOLTAGE INPUT

  showMessage(
    "VOLTAGE VERIFICATION",
    "Use rated voltmeter",
    "Measure motor terminals",
    "Enter voltage (V)"
  );

  delay(1500);

  measuredVoltage = 0;

  if (!readNumber("MEASURED VOLTAGE", measuredVoltage)) {
    voltageSafe = false;
    return false;
  }

  // STEP 3: VOLTAGE ACCEPTANCE

  if (measuredVoltage <= 1.00) {
    voltageSafe = true;

    showMessage(
      "VOLTAGE ACCEPTED",
      "Measured:",
      String(measuredVoltage, 2) + " V",
      "Proceeding..."
    );

    Serial.print("VOLTAGE|");
    Serial.println(measuredVoltage, 2);

    delay(2000);
  }
  else {
    voltageSafe = false;

    showMessage(
      "VOLTAGE TOO HIGH",
      "Measured:",
      String(measuredVoltage, 2) + " V",
      "Testing blocked"
    );

    Serial.print("VOLTAGE|");
    Serial.println(measuredVoltage, 2);

    delay(2500);
    return false;
  }

  return auxSafe && voltageSafe;
}

// =====================================================
// JSON ESCAPING
// =====================================================

String jsonEscape(const char* input) {
  String output = "";

  while (*input) {
    char c = *input++;

    if (c == '"' || c == '\\') {
      output += '\\';
      output += c;
    }
    else if (c == '\n') {
      output += "\\n";
    }
    else if (c == '\r') {
      output += "\\r";
    }
    else if ((unsigned char)c >= 32) {
      output += c;
    }
  }

  return output;
}

// =====================================================
// TEST EVENTS
// =====================================================

void sendOcrCaptureStarted(int measurementIndex) {
  Serial.print(F("{\"event\":\"ocr_capture_started\",\"motorId\":\""));
  Serial.print(jsonEscape(motors[selectedMotor].id));
  Serial.print(F("\",\"index\":"));
  Serial.print(measurementIndex);
  Serial.println(F("}"));
}

void sendOcrTestCancelled() {
  Serial.print(F("{\"event\":\"test_cancelled\",\"motorId\":\""));
  Serial.print(jsonEscape(motors[selectedMotor].id));
  Serial.println(F("\"}"));
}

void sendOcrCaptureOverride(int measurementIndex, float value) {
  Serial.print(F("{\"event\":\"ocr_capture_override\",\"motorId\":\""));
  Serial.print(jsonEscape(motors[selectedMotor].id));
  Serial.print(F("\",\"index\":"));
  Serial.print(measurementIndex);
  Serial.print(F(",\"value\":"));
  Serial.println(value, 6);
}

// =====================================================
// SAFETY FAILURE RECORD
// =====================================================

void sendSafetyFailure(bool auxSafe, bool voltageSafe) {
  String json = "{";

  json += "\"motorId\":\"";
  json += jsonEscape(motors[selectedMotor].id);
  json += "\",";

  json += "\"motorName\":\"";
  json += jsonEscape(motors[selectedMotor].name);
  json += "\",";

  json += "\"motorVoltage\":";
  json += String(motors[selectedMotor].ratedVoltage, 2);
  json += ",";

  json += "\"ncAuxSafe\":";
  json += auxSafe ? "true," : "false,";

  json += "\"zeroVoltageSafe\":";
  json += voltageSafe ? "true," : "false,";

  json += "\"measuredVoltage\":";
  json += String(measuredVoltage, 2);
  json += ",";

  json += "\"employeeId\":\"";
  json += jsonEscape(employeeId);
  json += "\",";

  json += "\"operatorName\":\"";
  json += jsonEscape(operatorName);
  json += "\"";

  json += "}";

  Serial.println(json);
}

// =====================================================
// TEST RECORD
// Sends metadata and operator-reviewed readings for the final saved record.
// =====================================================

void sendTestRecord(
  bool auxSafe,
  bool voltageSafe,
  float testVoltage
) {
  String json = "{";

  json += "\"motorId\":\"";
  json += jsonEscape(motors[selectedMotor].id);
  json += "\",";

  json += "\"motorName\":\"";
  json += jsonEscape(motors[selectedMotor].name);
  json += "\",";

  json += "\"motorVoltage\":";
  json += String(motors[selectedMotor].ratedVoltage, 2);
  json += ",";

  json += "\"testVoltage\":";
  json += String(testVoltage, 2);
  json += ",";

  json += "\"ncAuxSafe\":";
  json += auxSafe ? "true," : "false,";

  json += "\"zeroVoltageSafe\":";
  json += voltageSafe ? "true," : "false,";

  json += "\"measuredVoltage\":";
  json += String(measuredVoltage, 2);
  json += ",";

  json += "\"minutes\":6,";

  json += "\"employeeId\":\"";
  json += jsonEscape(employeeId);
  json += "\",";

  json += "\"operatorName\":\"";
  json += jsonEscape(operatorName);
  json += "\",\"ocrReadings\":[";

  for (int i = 0; i < 6; i++) {
    if (i > 0) json += ",";
    json += String(irValues[i], 6);
  }

  json += "]";

  json += "}";

  Serial.println(json);
}

// =====================================================
// CAMERA OCR MEASUREMENTS
// =====================================================

bool confirmOcrMeasurement(int measurementIndex) {
  while (true) {
    showMessage(
      String(F("VERIFY OCR ")) + String(measurementIndex + 1) + F("/6"),
      String(measurementNames[measurementIndex]),
      String(irValues[measurementIndex] * 1000.0, 3) + F(" MOhm"),
      String(F("A=OK C=TYPE D=EXIT"))
    );

    char key = keypad.getKey();
    if (key == 'A') return true;
    if (key == 'D') return false;
    if (key != 'C') continue;

    float correctedValue = 0;
    if (!readNumber("MANUAL VALUE MOhm", correctedValue)) {
      return false;
    }

    float correctedValueGOhm = correctedValue / 1000.0;
    irValues[measurementIndex] = correctedValueGOhm;
    sendOcrCaptureOverride(measurementIndex, correctedValueGOhm);
  }
}

int parseOcrResponse(
  char* line,
  int expectedIndex,
  float &value
) {
  if (strncmp(line, "OCR_RESULT|", 11) == 0) {
    char* indexText = line + 11;
    char* valueText = strchr(indexText, '|');
    if (!valueText) return OCR_RESPONSE_IGNORED;
    *valueText++ = '\0';

    if (strlen(indexText) != 1 || indexText[0] != ('0' + expectedIndex)) {
      return OCR_RESPONSE_IGNORED;
    }

    bool hasDigit = false;
    bool hasDecimal = false;
    for (char* character = valueText; *character; character++) {
      if (*character >= '0' && *character <= '9') {
        hasDigit = true;
      } else if (*character == '.' && !hasDecimal) {
        hasDecimal = true;
      } else {
        return OCR_RESPONSE_ERROR;
      }
    }
    if (!hasDigit) return OCR_RESPONSE_ERROR;

    float parsedValue = atof(valueText);
    if (!isfinite(parsedValue) || parsedValue < 0) {
      return OCR_RESPONSE_ERROR;
    }

    value = parsedValue;
    return OCR_RESPONSE_VALUE;
  }

  if (strncmp(line, "OCR_ERROR|", 10) != 0) {
    return OCR_RESPONSE_IGNORED;
  }

  char* indexText = line + 10;
  char* errorCode = strchr(indexText, '|');
  if (errorCode) *errorCode++ = '\0';
  if (strlen(indexText) != 1 || indexText[0] != ('0' + expectedIndex)) {
    return OCR_RESPONSE_IGNORED;
  }

  if (errorCode && strcmp(errorCode, "OVER_RANGE") == 0) {
    return OCR_RESPONSE_OVER_RANGE;
  }
  if (errorCode && strcmp(errorCode, "METER_ERROR") == 0) {
    return OCR_RESPONSE_METER_ERROR;
  }
  return OCR_RESPONSE_ERROR;
}

bool captureOcrMeasurement(int measurementIndex) {
  while (true) {
    showMessage(
      String(F("OCR ")) + String(measurementIndex + 1) + F("/6"),
      String(measurementNames[measurementIndex]),
      String(F("Connect tester leads")),
      String(F("A=CAPTURE D=CANCEL"))
    );

    char key = 0;
    while (!key) {
      key = keypad.getKey();
    }

    if (key == 'D') {
      return false;
    }

    if (key != 'A') {
      continue;
    }

    sendOcrCaptureStarted(measurementIndex);
    showMessage(
      String(F("CAMERA CAPTURING")),
      String(measurementNames[measurementIndex]),
      String(F("Hold value steady")),
      String(F("Sampling 60 sec"))
    );

    unsigned long startTime = millis();
    char buffer[96];
    int bufferIndex = 0;
    bool discardingLine = false;
    bool retryCapture = false;
    bool responseReceived = false;
    int captureResponse = OCR_RESPONSE_IGNORED;

    while (millis() - startTime < 75000) {
      while (Serial.available()) {
        char c = Serial.read();

        if (c == '\n' || c == '\r') {
          if (discardingLine) {
            discardingLine = false;
            bufferIndex = 0;
            continue;
          }
          if (bufferIndex == 0) continue;

          buffer[bufferIndex] = '\0';
          bufferIndex = 0;
          captureResponse = parseOcrResponse(
            buffer,
            measurementIndex,
            irValues[measurementIndex]
          );
          if (captureResponse == OCR_RESPONSE_VALUE) {
            return confirmOcrMeasurement(measurementIndex);
          }
          if (captureResponse != OCR_RESPONSE_IGNORED) {
            responseReceived = true;
            retryCapture = true;
            break;
          }
        } else if (discardingLine) {
          continue;
        } else if (bufferIndex < sizeof(buffer) - 1) {
          buffer[bufferIndex++] = c;
        } else {
          // Discard an oversized line instead of parsing a truncated reply.
          bufferIndex = 0;
          discardingLine = true;
        }
      }

      if (retryCapture) break;
    }

    if (captureResponse == OCR_RESPONSE_OVER_RANGE) {
      showMessage(
        String(F("METER SHOWS OL")),
        String(F("Over-range/open circuit")),
        String(F("Check leads/connection")),
        String(F("A=RETRY D=CANCEL"))
      );
    }
    else if (captureResponse == OCR_RESPONSE_METER_ERROR) {
      showMessage(
        String(F("METER ERROR")),
        String(F("No numeric reading")),
        String(F("Check tester display")),
        String(F("A=RETRY D=CANCEL"))
      );
    }
    else if (!responseReceived) {
      showMessage(
        String(F("CAMERA TIMEOUT")),
        String(F("No Pi response")),
        String(F("Check camera/gateway")),
        String(F("A=RETRY D=CANCEL"))
      );
    }
    else {
      showMessage(
        String(F("NO STABLE VALUE")),
        String(measurementNames[measurementIndex]),
        String(F("A=RETRY D=CANCEL"))
      );
    }

    while (true) {
      key = keypad.getKey();
      if (key == 'A') break;
      if (key == 'D') return false;
    }
  }
}

bool enterMeasurements(float &testVoltage) {
  if (!readNumber("TEST VOLTAGE (V)", testVoltage)) {
    return false;
  }

  if (testVoltage <= 0) {
    showMessage(
      "INVALID TEST VOLTAGE",
      "Must be above zero"
    );

    delay(1000);
    return false;
  }

  for (int i = 0; i < 6; i++) {
    if (!captureOcrMeasurement(i)) {
      return false;
    }
  }

  return true;
}

// =====================================================
// DISPLAY RAW MEASUREMENTS
// No calculations are performed.
// A = Next reading
// D = Save readings
// C = Re-enter readings
// =====================================================

bool confirmMeasurements() {
  int currentReading = 0;

  while (true) {
    showMessage(
      "READING " + String(currentReading + 1) + "/6",
      String(measurementNames[currentReading]),
      String(irValues[currentReading] * 1000.0, 3) + F(" MOhm"),
      String(F("A:NEXT D:SAVE C:RETRY"))
    );

    char key = keypad.getKey();

    if (key == 'A') {
      currentReading++;

      if (currentReading >= 6) {
        currentReading = 0;
      }
    }
    else if (key == 'D') {
      return true;
    }
    else if (key == 'C') {
      return false;
    }
  }
}

// =====================================================
// WAIT FOR PI ACKNOWLEDGEMENT
// =====================================================

SaveResult waitForAcknowledgement() {
  unsigned long startTime = millis();

  char buffer[100];
  int index = 0;

  while (millis() - startTime < 35000) {
    while (Serial.available()) {
      char c = Serial.read();

      if (c == '\n' || c == '\r') {
        if (index == 0) continue;

        buffer[index] = '\0';
        index = 0;

        if (strcmp(buffer, "ACK|SAVED") == 0) {
          return SAVE_SYNCED;
        }

        if (strcmp(buffer, "ACK|QUEUED") == 0) {
          return SAVE_QUEUED;
        }

        if (strncmp(buffer, "ACK|ERROR", 9) == 0) {
          return SAVE_FAILED;
        }
      }
      else if (index < sizeof(buffer) - 1) {
        buffer[index++] = c;
      }
    }
  }

  return SAVE_FAILED;
}

// =====================================================
// MAIN TEST WORKFLOW
// =====================================================

void performTest() {
  if (!operatorLoggedIn) return;

  int motorIndex = selectMotor();

  if (motorIndex < 0) return;

  selectedMotor = motorIndex;

  bool auxSafe = false;
  bool voltageSafe = false;

  showMessage(
    "SELECTED MOTOR:",
    motors[selectedMotor].name,
    "Rated voltage:",
    String(motors[selectedMotor].ratedVoltage, 0) + " V"
  );

  delay(2000);

  // INITIAL SAFETY CONFIRMATION

  if (!verifySafety(auxSafe, voltageSafe)) {
    showMessage(
      "SAFETY CHECK FAILED",
      "Testing blocked"
    );

    sendSafetyFailure(auxSafe, voltageSafe);

    waitForAcknowledgement();

    delay(2000);
    return;
  }

  showMessage(
    "SAFETY CONFIRMED",
    String(F("Use UT501A tester")),
    String(F("Camera reads each line"))
  );

  delay(2000);

  float testVoltage = 0;

  // MEASUREMENT ENTRY AND REVIEW

  while (true) {
    if (!enterMeasurements(testVoltage)) {
      sendOcrTestCancelled();

      showMessage(
        "TEST CANCELLED",
        "No record submitted"
      );

      delay(1500);
      return;
    }

    if (confirmMeasurements()) {
      break;
    }

    showMessage(
      "RE-ENTER READINGS",
      "Restarting..."
    );

    delay(1000);
  }

  // FINAL SAFETY CONFIRMATION

  showMessage(
    "FINAL SAFETY CHECK",
    "Turn tester OFF",
    "Discharge motor",
    "Verify with meter"
  );

  delay(2000);

  if (!verifySafety(auxSafe, voltageSafe)) {
    showMessage(
      "SAFETY CHECK FAILED",
      "Record blocked"
    );

    sendSafetyFailure(auxSafe, voltageSafe);

    waitForAcknowledgement();

    delay(2000);
    return;
  }

  // TRANSMIT ORIGINAL INPUT VALUES

  sendTestRecord(
    auxSafe,
    voltageSafe,
    testVoltage
  );

  showMessage(
    "RECORD TRANSMITTED",
    "Waiting for Pi..."
  );

  SaveResult saveResult = waitForAcknowledgement();
  if (saveResult == SAVE_SYNCED) {
    showMessage(
      "RECORD SAVED",
      "Saved on Pi",
      "Cloud sync complete",
      "Test completed"
    );
  } else if (saveResult == SAVE_QUEUED) {
    showMessage(
      "SAVED ON SD CARD",
      "Cloud upload pending",
      "Will retry online",
      "Test completed"
    );
  }
  else {
    showMessage(
      "SAVE NOT CONFIRMED",
      "Check Pi gateway",
      "Check Firebase"
    );
  }

  delay(2500);
}

// =====================================================
// SETUP
// =====================================================

void setup() {
  Serial.begin(SERIAL_BAUD);

  lcd.init();
  lcd.backlight();

  showMessage(
    "Y.U.T.A.",
    "Insulation Monitor",
    "Initializing..."
  );

  delay(1500);

  loginOperator();
  requestMotorList();
}

// =====================================================
// LOOP
// =====================================================

void loop() {
  if (!operatorLoggedIn) {
    if (!readyScreenShown) {
      showFlashMessage(
        F("LOGIN REQUIRED"),
        F("A = Login"),
        F("B = Shut down Pi"),
        F("# = Camera IP")
      );
      readyScreenShown = true;
    }

    char loginKey = keypad.getKey();
    if (loginKey == 'A' || loginKey == 'D') {
      readyScreenShown = false;
      loginOperator();
    } else if (loginKey == 'B') {
      readyScreenShown = false;
      requestPiShutdown();
    } else if (loginKey == '#') {
      showCameraIpAddress();
    }
    return;
  }

  if (motorCount == 0) {
    if (!readyScreenShown) {
      showFlashMessage(
        F("NO MOTORS FOUND"),
        F("Check Pi connection"),
        F("D=Retry list B=OFF"),
        F("C=USER #=CAMERA IP")
      );

      readyScreenShown = true;
    }

    char key = keypad.getKey();

    if (key == 'D') {
      readyScreenShown = false;
      requestMotorList();
    }
    else if (key == 'C') {
      operatorLoggedIn = false;
      readyScreenShown = false;
      loginOperator();
    } else if (key == 'B') {
      readyScreenShown = false;
      requestPiShutdown();
    } else if (key == '#') {
      showCameraIpAddress();
    }

    return;
  }

  if (!readyScreenShown) {
    showMessage(
      "Y.U.T.A. READY",
      "User: " + String(operatorName).substring(0, 14),
      "A=START D=MOTORS",
      "B=OFF C=USER #=IP"
    );

    readyScreenShown = true;
  }

  char key = keypad.getKey();

  if (key == 'A') {
    readyScreenShown = false;
    performTest();
  }
  else if (key == 'D') {
    readyScreenShown = false;
    requestMotorList();
  }
  else if (key == 'C') {
    operatorLoggedIn = false;
    readyScreenShown = false;
    loginOperator();
  } else if (key == 'B') {
    readyScreenShown = false;
    requestPiShutdown();
  } else if (key == '#') {
    showCameraIpAddress();
  }
}
