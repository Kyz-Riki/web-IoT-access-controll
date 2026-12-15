#include "wiegand_reader.h"
#include "config.h"
#include <driver/gpio.h>

// ============================================
//  Multi-Channel ISR & Pending Slot State
// ============================================

struct WiegandChannel {
  ReaderId          id;
  bool              enabled;
  int8_t            pinD0;
  int8_t            pinD1;
  volatile uint64_t data;
  volatile uint8_t  bits;
  volatile uint32_t lastUs;
  volatile uint32_t fall0;
  volatile uint32_t fall1;
  volatile uint32_t rejected;
  volatile uint32_t lastPulseUs;
  volatile uint32_t hbRejected;
  volatile uint32_t hbBadFrames;
  portMUX_TYPE      mux;
  // Pending slot: frame lengkap yang sudah diamankan dari buffer ISR
  bool              pendingReady;
  uint64_t          pendingData;
  uint8_t           pendingBits;
  bool              hasSeenFrame;
  uint32_t          lastFrameMs;
};

static WiegandChannel _ch[READER_COUNT] = {
  { READER_IN,  false, -1, -1, 0, 0, 0, 0, 0, 0, 0, 0, 0, portMUX_INITIALIZER_UNLOCKED, false, 0, 0, false, 0 },
  { READER_OUT, false, -1, -1, 0, 0, 0, 0, 0, 0, 0, 0, 0, portMUX_INITIALIZER_UNLOCKED, false, 0, 0, false, 0 },
};

// ============================================
//  ISR — Interrupt Service Routines (IRAM_ATTR)
// ============================================

static void IRAM_ATTR _handleEdge(WiegandChannel* ch, bool isBitOne) {
  const uint32_t now = micros();
  const gpio_num_t selfPin  = (gpio_num_t)(isBitOne ? ch->pinD1 : ch->pinD0);
  const gpio_num_t otherPin = (gpio_num_t)(isBitOne ? ch->pinD0 : ch->pinD1);
  volatile uint32_t &fallTs = isBitOne ? ch->fall1 : ch->fall0;

  if (gpio_get_level(selfPin) == 0) {
    // Falling edge -> catat timestamp (hindari nilai 0 saat rollover)
    fallTs = now ? now : 1;
  } else if (fallTs != 0) {
    // Rising edge -> hitung lebar pulsa
    const uint32_t width = now - fallTs;
    fallTs = 0;

    // Cek apakah jalur lawan sedang LOW (overlap = noise)
    const bool overlap = (gpio_get_level(otherPin) == 0);

    if (width >= MIN_PULSE_US && width <= MAX_PULSE_US && !overlap) {
      portENTER_CRITICAL_ISR(&ch->mux);
      ch->lastPulseUs = width;
      if (ch->bits < WG_MAX_BITS) {
        ch->data = (ch->data << 1) | (isBitOne ? 1ULL : 0ULL);
        ch->bits++;
      }
      ch->lastUs = now;
      portEXIT_CRITICAL_ISR(&ch->mux);
    } else {
      portENTER_CRITICAL_ISR(&ch->mux);
      ch->lastPulseUs = width;
      ch->rejected++;
      ch->hbRejected++;
      portEXIT_CRITICAL_ISR(&ch->mux);
    }
  }
}

static void IRAM_ATTR _isrD0(void* arg) {
  _handleEdge(static_cast<WiegandChannel*>(arg), false);
}

static void IRAM_ATTR _isrD1(void* arg) {
  _handleEdge(static_cast<WiegandChannel*>(arg), true);
}

// ============================================
//  Internal Helpers — Latch & Frame Parsing
// ============================================

/// Cek even parity (bit 25..13) dan odd parity (bit 12..0) untuk Wiegand26
static bool _parity26Check(uint32_t data, bool &evenOk, bool &oddOk) {
  uint8_t firstHalf = __builtin_popcount((data >> 13) & 0xFFF);
  evenOk = ((firstHalf + ((data >> 25) & 1)) % 2) == 0;

  uint8_t lastHalf = __builtin_popcount((data >> 1) & 0xFFF);
  oddOk = ((lastHalf + (data & 1)) % 2) == 1;

  return (evenOk && oddOk);
}

/// Pindahkan frame lengkap dari buffer ISR ke pending slot (jika gap > WG_TIMEOUT_US)
static void _latchChannel(WiegandChannel &ch) {
  if (!ch.enabled) return;

  uint64_t data = 0;
  uint8_t  bits = 0;
  bool     hasFrame = false;

  portENTER_CRITICAL(&ch.mux);
  if (ch.bits > 0 && (uint32_t)(micros() - ch.lastUs) > WG_TIMEOUT_US) {
    data      = ch.data;
    bits      = ch.bits;
    ch.data   = 0;
    ch.bits   = 0;
    ch.fall0  = 0;
    ch.fall1  = 0;
    hasFrame  = true;
  }
  portEXIT_CRITICAL(&ch.mux);

  if (!hasFrame) return;

  // Filter frame terlalu pendek (noise) — jangan kotori pending slot
  if (bits < 20) {
    portENTER_CRITICAL(&ch.mux);
    ch.hbBadFrames++;
    portEXIT_CRITICAL(&ch.mux);
    return;
  }

  if (!ch.pendingReady) {
    ch.pendingData  = data;
    ch.pendingBits  = bits;
    ch.pendingReady = true;
  } else {
    Serial.printf("[Wiegand %s] ⚠️ Pending slot penuh, frame baru (%u bit) dilewati\n",
                  readerToStr(ch.id), bits);
  }
}

/// Parse frame Wiegand26 / Wiegand34 menjadi hex UID uppercase
static bool _parseFrame(ReaderId r, uint64_t data, uint8_t bits, String &uidOut) {
  const char* label = readerToStr(r);

  // Log frame mentah
  Serial.printf("[Wiegand %s] Frame: %u bit -> ", label, bits);
  for (int i = bits - 1; i >= 0; i--) {
    Serial.print((int)((data >> i) & 1ULL));
  }
  Serial.println();

  uint32_t cardData = 0;
  int dataBytes = 0;

  if (bits == 26) {
    bool evenOk = false, oddOk = false;
    bool parityOk = _parity26Check((uint32_t)data, evenOk, oddOk);
    if (REQUIRE_PARITY && !parityOk) {
      Serial.printf("[Wiegand %s] ❌ Parity check gagal (E=%s O=%s), frame dibuang\n",
                    label, evenOk ? "OK" : "FAIL", oddOk ? "OK" : "FAIL");
      return false;
    }

    // Buang 2 bit parity -> 24 bit data
    cardData  = (uint32_t)((data >> 1) & 0x00FFFFFFUL);
    dataBytes = 3;
    Serial.printf("[Wiegand %s]   W26 raw: %u | parity E=%s O=%s\n",
                  label, cardData, evenOk ? "OK" : "FAIL", oddOk ? "OK" : "FAIL");

  } else if (bits == 34) {
    // Wiegand34: 1 parity + 32 data + 1 parity
    cardData  = (uint32_t)((data >> 1) & 0xFFFFFFFFULL);
    dataBytes = 4;
    Serial.printf("[Wiegand %s]   W34 raw: %u\n", label, cardData);

  } else {
    Serial.printf("[Wiegand %s] ⚠️ Frame %u bit — tidak cocok W26/W34, dibuang\n", label, bits);
    return false;
  }

  // Konversi ke hex string "XX XX XX" atau "XX XX XX XX"
  uidOut = "";
  for (int i = dataBytes - 1; i >= 0; i--) {
    uint8_t b = (cardData >> (i * 8)) & 0xFF;
    if (uidOut.length() > 0) uidOut += " ";
    if (b < 0x10) uidOut += "0";
    uidOut += String(b, HEX);
  }
  uidOut.toUpperCase();

  Serial.printf("[Wiegand %s] ✅ UID: %s\n", label, uidOut.c_str());
  return true;
}

static void _initFeedbackPin(int8_t pin) {
  if (pin >= 0) {
    pinMode(pin, OUTPUT);
    digitalWrite(pin, HIGH); // Active LOW -> mati/diam
  }
}

// ============================================
//  Public Functions
// ============================================

void wiegandInit() {
  const bool exitActive = ENABLE_EXIT_READER && (PIN_OUT_D0 >= 0) && (PIN_OUT_D1 >= 0);

  // Tentukan pemetaan pin (mendukung SWAP_READERS tanpa ubah wiring fisik)
  int8_t inD0  = PIN_IN_D0;
  int8_t inD1  = PIN_IN_D1;
  int8_t outD0 = PIN_OUT_D0;
  int8_t outD1 = PIN_OUT_D1;

  if (SWAP_READERS && exitActive) {
    inD0  = PIN_OUT_D0;
    inD1  = PIN_OUT_D1;
    outD0 = PIN_IN_D0;
    outD1 = PIN_IN_D1;
  }

  _ch[READER_IN].id           = READER_IN;
  _ch[READER_IN].pinD0        = inD0;
  _ch[READER_IN].pinD1        = inD1;
  _ch[READER_IN].enabled      = (inD0 >= 0) && (inD1 >= 0);
  _ch[READER_IN].hasSeenFrame = false;
  _ch[READER_IN].lastFrameMs  = 0;

  _ch[READER_OUT].id           = READER_OUT;
  _ch[READER_OUT].pinD0        = outD0;
  _ch[READER_OUT].pinD1        = outD1;
  _ch[READER_OUT].enabled      = exitActive;
  _ch[READER_OUT].hasSeenFrame = false;
  _ch[READER_OUT].lastFrameMs  = 0;

  // Setup pin mode semua channel aktif
  for (uint8_t i = 0; i < READER_COUNT; i++) {
    if (_ch[i].enabled) {
      pinMode(_ch[i].pinD0, INPUT_PULLUP);
      pinMode(_ch[i].pinD1, INPUT_PULLUP);
    }
  }

  delay(300); // Tunggu reader stabil setelah power-on
  wiegandClearAll();

  // Attach interrupt CHANGE per channel dengan argumen pointer struct
  for (uint8_t i = 0; i < READER_COUNT; i++) {
    if (_ch[i].enabled) {
      attachInterruptArg(digitalPinToInterrupt(_ch[i].pinD0), _isrD0, &_ch[i], CHANGE);
      attachInterruptArg(digitalPinToInterrupt(_ch[i].pinD1), _isrD1, &_ch[i], CHANGE);
    }
  }

  // Setup LED & Buzzer per reader (opsional, active LOW)
  _initFeedbackPin(RFID_IN_LED_PIN);
  _initFeedbackPin(RFID_IN_BUZZER_PIN);
  _initFeedbackPin(RFID_OUT_LED_PIN);
  _initFeedbackPin(RFID_OUT_BUZZER_PIN);

  Serial.printf("[Wiegand] ✅ Multi-channel driver aktif (pulse filter: %d-%d µs%s)\n",
                MIN_PULSE_US, MAX_PULSE_US,
                (SWAP_READERS && exitActive) ? ", SWAPPED" : "");
  for (uint8_t i = 0; i < READER_COUNT; i++) {
    if (_ch[i].enabled) {
      Serial.printf("[Wiegand]    Reader %-3s : D0=GPIO%d  D1=GPIO%d\n",
                    readerToStr(_ch[i].id), _ch[i].pinD0, _ch[i].pinD1);
    } else {
      Serial.printf("[Wiegand]    Reader %-3s : Nonaktif\n", readerToStr(_ch[i].id));
    }
  }
}

bool wiegandIsEnabled(ReaderId r) {
  if (r >= READER_COUNT) return false;
  return _ch[r].enabled;
}

void wiegandLatchAll() {
  for (uint8_t i = 0; i < READER_COUNT; i++) {
    _latchChannel(_ch[i]);
  }
}

bool wiegandTakeCard(ReaderId r, String &uidOut, uint8_t &bitsOut) {
  if (r >= READER_COUNT) return false;
  WiegandChannel &ch = _ch[r];
  if (!ch.enabled) return false;

  if (!ch.pendingReady) {
    _latchChannel(ch);
  }
  if (!ch.pendingReady) {
    return false;
  }

  uint64_t data = ch.pendingData;
  uint8_t  bits = ch.pendingBits;
  ch.pendingReady = false;
  ch.pendingData  = 0;
  ch.pendingBits  = 0;

  if (!_parseFrame(r, data, bits, uidOut)) {
    portENTER_CRITICAL(&ch.mux);
    ch.hbBadFrames++;
    portEXIT_CRITICAL(&ch.mux);
    return false;
  }

  bitsOut = bits;
  portENTER_CRITICAL(&ch.mux);
  ch.lastFrameMs  = millis();
  ch.hasSeenFrame = true;
  portEXIT_CRITICAL(&ch.mux);
  return true;
}

void wiegandDiscardRaw(ReaderId r) {
  if (r >= READER_COUNT) return;
  WiegandChannel &ch = _ch[r];
  if (!ch.enabled) return;

  portENTER_CRITICAL(&ch.mux);
  ch.data  = 0;
  ch.bits  = 0;
  ch.fall0 = 0;
  ch.fall1 = 0;
  portEXIT_CRITICAL(&ch.mux);
}

void wiegandDiscardRaw() {
  for (uint8_t i = 0; i < READER_COUNT; i++) {
    wiegandDiscardRaw(static_cast<ReaderId>(i));
  }
}

void wiegandClearPending(ReaderId r) {
  if (r >= READER_COUNT) return;
  _ch[r].pendingReady = false;
  _ch[r].pendingData  = 0;
  _ch[r].pendingBits  = 0;
}

void wiegandClearAll() {
  for (uint8_t i = 0; i < READER_COUNT; i++) {
    wiegandDiscardRaw(static_cast<ReaderId>(i));
    wiegandClearPending(static_cast<ReaderId>(i));
  }
}

uint32_t wiegandGetRejectedCount(ReaderId r) {
  if (r >= READER_COUNT) return 0;
  WiegandChannel &ch = _ch[r];
  if (!ch.enabled) return 0;

  portENTER_CRITICAL(&ch.mux);
  uint32_t count = ch.rejected;
  ch.rejected = 0;
  portEXIT_CRITICAL(&ch.mux);
  return count;
}

uint32_t wiegandGetLastFrameAgeSec(ReaderId r) {
  if (r >= READER_COUNT) return 0;
  WiegandChannel &ch = _ch[r];
  if (!ch.enabled) return 0;

  portENTER_CRITICAL(&ch.mux);
  bool seen      = ch.hasSeenFrame;
  uint32_t lastM = ch.lastFrameMs;
  portEXIT_CRITICAL(&ch.mux);

  if (!seen) {
    return (uint32_t)(millis() / 1000UL);
  }
  return (uint32_t)((millis() - lastM) / 1000UL);
}

WiegandDiag wiegandPopHeartbeatDiag(ReaderId r) {
  WiegandDiag d = { 0, 0, 0 };
  if (r >= READER_COUNT) return d;
  WiegandChannel &ch = _ch[r];
  if (!ch.enabled) return d;

  portENTER_CRITICAL(&ch.mux);
  d.lastPulseUs  = ch.lastPulseUs;
  d.rejected     = ch.hbRejected;
  d.badFrames    = ch.hbBadFrames;
  ch.hbRejected  = 0;
  ch.hbBadFrames = 0;
  portEXIT_CRITICAL(&ch.mux);
  return d;
}
