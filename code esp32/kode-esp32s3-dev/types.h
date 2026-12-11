#ifndef TYPES_H
#define TYPES_H

#include <stdint.h>

// ============================================
//  Tipe Bersama — Dual RFID Reader (IN / OUT)
// ============================================

enum ReaderId : uint8_t {
  READER_IN    = 0,
  READER_OUT   = 1,
  READER_COUNT = 2
};

enum Direction : uint8_t {
  DIR_IN  = 0,
  DIR_OUT = 1
};

inline const char* dirToStr(Direction d) {
  return (d == DIR_OUT) ? "out" : "in";
}

inline const char* readerToStr(ReaderId r) {
  return (r == READER_OUT) ? "OUT" : "IN";
}

#endif // TYPES_H
