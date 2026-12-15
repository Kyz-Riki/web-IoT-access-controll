#ifndef WIEGAND_READER_H
#define WIEGAND_READER_H

#include <Arduino.h>
#include "types.h"

// ============================================
//  Wiegand Reader — Multi-Channel (IN / OUT)
//  Interrupt-based dengan filter pulsa + Pending Slot
// ============================================
//
//  Fitur:
//    - Mendukung 2 reader independen (READER_IN & READER_OUT)
//    - ISR berbasis CHANGE + gpio_get_level() (aman di IRAM)
//    - Filter noise: lebar pulsa (MIN_PULSE_US..MAX_PULSE_US) & tolak overlap D0/D1
//    - Pending slot per reader: frame lengkap diamankan sebelum relay berpindah,
//      sehingga ignore noise relay tidak menghapus tap reader lain
//    - Support Wiegand26 (dengan parity check) dan Wiegand34
//    - Opsi SWAP_READERS di config.h (tukar pin IN <-> OUT tanpa bongkar wiring)

/// Inisialisasi semua Wiegand reader aktif + pin LED/buzzer opsional
void wiegandInit();

/// Cek apakah channel reader tertentu aktif
bool wiegandIsEnabled(ReaderId r);

/// Amankan semua frame lengkap (gap > WG_TIMEOUT_US) dari buffer ISR ke pending slot.
/// Panggil SEBELUM relay berpindah / memulai periode ignore!
void wiegandLatchAll();

/// Ambil & parse kartu dari pending slot reader tertentu
/// @param r       - READER_IN atau READER_OUT
/// @param uidOut  - output: UID format hex "A3 B2 C1" / "A3 B2 C1 D0"
/// @param bitsOut - output: jumlah bit frame (26 atau 34)
/// @return true jika ada kartu valid terbaca
bool wiegandTakeCard(ReaderId r, String &uidOut, uint8_t &bitsOut);

/// Buang buffer ISR mentah (bit parsial / noise relay) TANPA menghapus pending slot
void wiegandDiscardRaw();
void wiegandDiscardRaw(ReaderId r);

/// Kosongkan pending slot reader tertentu (mis. saat anti double-tap)
void wiegandClearPending(ReaderId r);

/// Kosongkan buffer ISR + pending slot seluruh reader (hanya saat boot)
void wiegandClearAll();

/// Jumlah pulsa noise yang ditolak sejak pembacaan terakhir (reset otomatis)
uint32_t wiegandGetRejectedCount(ReaderId r);

/// Metrik diagnostik sinyal Wiegand per reader (dikirim via heartbeat untuk debug tanpa USB)
struct WiegandDiag {
  uint32_t lastPulseUs;  // Lebar pulsa terakhir yang terukur (µs)
  uint32_t rejected;     // Pulsa ditolak filter sejak heartbeat terakhir
  uint32_t badFrames;    // Frame rusak/bit kurang/parity gagal sejak heartbeat terakhir
};

/// Umur detik sejak frame kartu valid terakhir terbaca di reader tertentu
/// (atau sejak boot jika belum pernah ada tap) — untuk monitoring kesehatan reader
uint32_t wiegandGetLastFrameAgeSec(ReaderId r);

/// Ambil & reset counter diagnostik heartbeat untuk reader tertentu (thread-safe lintas core)
WiegandDiag wiegandPopHeartbeatDiag(ReaderId r);

#endif // WIEGAND_READER_H
