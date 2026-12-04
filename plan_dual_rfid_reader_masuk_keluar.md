# Planning Upgrade: Dua RFID Reader untuk Arah Masuk dan Keluar

## Status

Dokumen perencanaan saja. Belum ada perubahan firmware, backend, database, atau wiring.

## Tujuan

Menambahkan dukungan dua reader RFID Wiegand pada satu ESP32-S3 sehingga setiap tap memiliki identitas arah:

- `in` — reader pintu masuk
- `out` — reader pintu keluar

Identitas arah harus ikut tercatat di server dan dapat dibedakan pada log/dashboard, tanpa mengubah UID kartu maupun mekanisme validasi akses yang sudah ada.

## Kondisi Kode Saat Ini

Pada `code esp32/kode-esp32s3-dev`:

- `config.h` menetapkan satu pasangan pin Wiegand: `PIN_D0 = 4` dan `PIN_D1 = 5`.
- `wiegand_reader.cpp` menggunakan satu buffer frame dan satu set state interrupt global.
- `main_dev.ino` memanggil `wiegandCheckCard()` tanpa identitas reader.
- `api_client.cpp` mengirim `esp_id`, `uid`, dan satu `DOOR_NAME` pada tap. Belum ada field arah reader.
- Endpoint log/tap dan skema database perlu diperiksa/ditambah untuk mempertahankan arah baru.

Dengan demikian, firmware saat ini membaca satu reader dan tidak bisa mengidentifikasi arah masuk/keluar.

## Prinsip Desain

1. Setiap reader menggunakan **sepasang pin data Wiegand sendiri**: D0 dan D1.
2. Arah ditentukan oleh identitas reader/pasangan pin yang membentuk frame, bukan oleh D0 atau D1 secara individual.
3. Masing-masing reader mempunyai state/buffer sendiri agar bit dari dua frame tidak tercampur.
4. UID dan aturan izin kartu tetap divalidasi seperti sebelumnya; arah adalah metadata lokasi/aktivitas tap, bukan level akses.
5. Event tap membawa field terstruktur, misalnya `reader_direction: "in"` atau `reader_direction: "out"`.
6. Jika kompatibilitas API diperlukan, field baru bersifat opsional dan request lama tetap diterima.

## Contoh Konfigurasi Konseptual

Pin berikut hanya dummy untuk menjelaskan pemetaan, bukan rekomendasi wiring final:

| Reader | D0 | D1 | Identitas |
|---|---:|---:|---|
| Masuk | GPIO 4 | GPIO 5 | `in` |
| Keluar | GPIO 16 | GPIO 17 | `out` |

Sebelum implementasi, pastikan pin yang dipilih tersedia dan aman pada varian board ESP32-S3 yang benar-benar digunakan. Perhatikan juga karakteristik input 3.3 V ESP32-S3; sinyal reader harus berada dalam batas tegangan GPIO.

## Rencana Perubahan Firmware

### 1. Refactor driver Wiegand menjadi per-reader

Ganti state tunggal di `wiegand_reader.cpp` dengan struktur state per reader yang menyimpan sekurangnya:

- pin D0 dan D1;
- buffer bit dan jumlah bit;
- waktu pulsa terakhir;
- timestamp falling-edge D0/D1;
- penghitung pulsa yang ditolak;
- critical section yang melindungi state terkait.

API konseptual dapat berbentuk:

```cpp
struct WiegandReaderConfig {
  uint8_t pinD0;
  uint8_t pinD1;
  const char* direction;
};

bool wiegandCheckCard(
  ReaderId reader,
  String& uidOut,
  uint8_t& bitsOut
);
```

Bentuk akhir API mengikuti implementasi ISR yang aman pada versi Arduino-ESP32 yang dipakai. `attachInterrupt()` lazimnya memakai callback tanpa argumen; pemetaan ISR ke state reader perlu dibuat eksplisit, misalnya ISR khusus untuk setiap jalur atau dispatcher statis yang sudah diuji. Jangan mengandalkan contoh callback generik sebelum diverifikasi pada toolchain target.

### 2. Inisialisasi dua reader

- Konfigurasikan dan inisialisasikan reader masuk serta reader keluar secara terpisah.
- Pasang interrupt pada empat GPIO data yang berbeda.
- Pertahankan filter pulsa, timeout frame, pemeriksaan parity yang ada, dan format UID.
- Pastikan fungsi flush hanya mengosongkan reader yang dimaksud, bukan buffer reader lain.

### 3. Proses tap dan antrian jaringan

- Loop memeriksa kedua reader secara independen.
- Hasil pembacaan menyertakan UID, jumlah bit, dan identitas arah.
- Teruskan arah melalui handler kartu dan `TapEvent`/queue FreeRTOS agar metadata tidak hilang saat request jaringan tertunda.
- Tangani dua frame yang selesai berdekatan: satu reader tidak boleh menimpa atau mengosongkan frame reader lainnya.
- Terapkan anti-double-tap per reader atau gunakan kebijakan global yang disepakati; jangan sampai tap sah dari reader satunya terbuang hanya karena reader lain baru saja membaca kartu.

### 4. Payload tap API

Tambahkan field arah pada request tap, contohnya:

```json
{
  "esp_id": "esp-a1b2c3",
  "uid": "A1 B2 C3",
  "door_name": "Pintu Utama",
  "reader_direction": "in"
}
```

Nilai yang diterima dibatasi pada enum yang disepakati (`in`, `out`). Pastikan jalur online, fallback/offline logging, antrean log, dan mode registrasi mempertahankan atau secara eksplisit tidak menggunakan arah sesuai kebutuhan produk.

## Rencana Perubahan Backend dan Data

1. Periksa endpoint tap pada `server/routers/esp.py`, model request pada `server/models.py`, dan alur penyimpanan log.
2. Tambahkan field arah pada request tap dengan validasi nilai yang jelas.
3. Simpan arah pada tabel log akses melalui migrasi aditif, misalnya kolom nullable `reader_direction TEXT`. Kolom nullable menjaga baris log lama tetap valid.
4. Sertakan arah pada respons API log, WebSocket/live event, dan ekspor CSV jika format tersebut digunakan.
5. Tampilkan arah pada halaman log dan dashboard dengan label yang mudah dikenali, misalnya “Masuk” dan “Keluar”.
6. Jangan mengubah `door_name` atau identitas perangkat ESP hanya untuk menyatakan arah reader; arah reader dan nama pintu adalah atribut terpisah.
7. Untuk request firmware lama yang belum mengirim arah, simpan `NULL`/“Tidak diketahui” agar kompatibilitas terjaga.

## Tahapan Implementasi yang Disarankan

1. **Konfirmasi hardware dan pin**: model board ESP32-S3, tipe reader Wiegand, level tegangan output, pin D0/D1 yang tersedia.
2. **Implementasi driver multi-reader**: state terisolasi, mapping ISR, API per-reader, dan uji parser tanpa server.
3. **Integrasi firmware**: arah dibawa dari pembacaan sampai payload API dan log offline.
4. **Backend dan migrasi**: terima/validasi/simpan arah tanpa memutus klien lama.
5. **UI dan ekspor**: tampilkan arah di log/live event.
6. **Uji terintegrasi** dan dokumentasikan wiring final.

## Rencana Pengujian

### Driver/firmware

- Reader masuk saja menghasilkan UID yang sama seperti firmware satu-reader dan arah `in`.
- Reader keluar saja menghasilkan UID yang sama dan arah `out`.
- Frame Wiegand26/Wiegand34, parity, timeout, dan noise tetap ditangani sesuai perilaku lama.
- Pulsa dari kedua reader yang berselang dekat tidak tercampur.
- Dua frame yang selesai berdekatan tetap diproses keduanya.
- Flush, anti-double-tap, dan retry jaringan pada satu reader tidak membuang event reader lainnya.

### Backend/UI

- API menerima `in` dan `out`, menolak nilai arah tak dikenal.
- Request lama tanpa field arah tetap bekerja.
- Log tersimpan dengan arah yang benar dan tampil pada API, live event, halaman log, serta ekspor yang relevan.
- Log lama dengan arah kosong tetap bisa dibaca.
- Arah tidak mengubah grant/deny atau jadwal akses kecuali kebijakan produk diubah secara terpisah.

## Risiko dan Catatan

- GPIO yang tersedia berbeda menurut varian board; nomor dummy tidak boleh langsung dianggap valid untuk wiring.
- ESP32-S3 hanya menerima level logika sesuai spesifikasi GPIO; verifikasi keluaran reader dan rangkaian penyesuai level sebelum pemasangan.
- `portMUX_TYPE` dan akses lintas ISR/task harus diinisialisasi serta dipakai konsisten per state reader.
- ISR harus singkat dan aman untuk atribut IRAM/driver yang digunakan.
- Jika satu ESP32 mengontrol satu relay pintu, kedua reader dapat berbagi kontrol akses pintu yang sama, tetapi peristiwa tap tetap membawa arah masing-masing.
- Perubahan database harus berupa migrasi kompatibel; jangan menghapus atau menulis ulang log lama.
