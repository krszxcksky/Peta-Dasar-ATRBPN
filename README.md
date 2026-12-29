# Peta Dasar ATRBPN

Plugin QGIS untuk menampilkan foto udara dan TMI (Tile Map Index) dari portal [Peta Dasar ATR/BPN](https://petadasar.atrbpn.go.id/) langsung di QGIS. Tile bisa disimpan ke cache untuk dipakai offline, dan foto udara bisa diekspor ke GeoTIFF, MBTiles, atau GeoPackage.

CAPTCHA portal tampil di panel plugin dan diisi sendiri oleh pengguna. Plugin tidak membuka peramban dan tidak memerlukan proxy lokal.

> Plugin ini bukan produk resmi Kementerian ATR/BPN.

## Requirements

- QGIS 3.36 atau lebih baru, termasuk QGIS 4.
- Koneksi internet ke `petadasar.atrbpn.go.id`. Isi cache yang sudah tersimpan bisa dibuka tanpa internet.
- Ruang disk yang cukup bila memakai cache atau ekspor.
- Tidak perlu memasang paket Python tambahan.

## Cara Install

1. Unduh `peta_dasar_atrbpn-1.0.0.zip`. Jangan diekstrak.
2. Di QGIS, buka **Plugins > Manage and Install Plugins…**
3. Pilih tab **Install from ZIP**.
4. Pilih berkas ZIP tadi, lalu klik **Install Plugin**.
5. Bila sebelumnya sudah memakai versi lama, restart QGIS.

Setelah terpasang, plugin ada di menu **Plugins > Peta Dasar ATRBPN** dan di toolbar. Bila belum muncul, centang **Peta Dasar ATRBPN** di tab **Installed**.

## Cara Menggunakan

1. Buka **Plugins > Peta Dasar ATRBPN > Tampilkan peta…**
2. Ketik tulisan pada gambar CAPTCHA, lalu klik **Kirim dan tampilkan peta**.
3. Layer **TMI ATRBPN** dan **Foto Udara ATRBPN** ditambahkan ke proyek.
4. Perbesar peta bila foto udara belum terlihat. Foto udara tersedia di zoom 12 sampai 22 dan TMI di zoom 5 sampai 19, tetapi tidak semua daerah dan zoom mempunyai foto udara.

Bila sesi portal habis, plugin memberi tahu dan CAPTCHA perlu diisi lagi.

## Fitur

### Peta

- Foto udara dan TMI sebagai layer QGIS, dimuat di latar.
- Pencarian desa, kecamatan, kabupaten, tempat, atau koordinat.
- Status server dan zoom level yang sedang tampil.
- Transparansi dan blend mode untuk tiap layer.
- Swipe dan split view untuk membandingkan peta.

### Cache

- Folder cache bisa dipilih. Bawaannya `D:/Cache`.
- Centang **Simpan tile yang tampil di peta ke folder ini** untuk menyimpan tile sambil menjelajahi peta.
- Unduh satu area ke cache untuk beberapa zoom sekaligus.
- **Tampilkan isi cache saja (tanpa CAPTCHA)** untuk membuka tile yang sudah tersimpan.
- Cakupan cache di peta, dengan layer terpisah untuk TMI dan foto udara.
- Jumlah folder, jumlah file, ukuran, dan penghapusan cache.
- Batas ukuran cache. Pilihan ini awalnya tidak aktif. Bila aktif dan batasnya terlewati, tile yang paling lama tersimpan dihapus otomatis.

### Ekspor foto udara

| Hasil               | Keterangan                                                     |
| ------------------- | -------------------------------------------------------------- |
| GeoTIFF             | Satu berkas untuk satu area, bisa dipotong dengan poligon      |
| GeoTIFF per poligon | Satu berkas untuk tiap poligon, dengan nama dari kolom atribut |
| MBTiles             | Beberapa zoom dalam satu berkas                                |
| GeoPackage          | Beberapa zoom dalam satu berkas                                |

- Area diambil dari extent layer, extent peta, gambar di peta, atau poligon.
- Untuk GeoTIFF tersedia pilihan CRS, ukuran piksel, resampling, kompresi, dan overview.
- Kemajuan unduhan ditampilkan. Unduhan bisa dijeda, dan ekspor lewat cache bisa dilanjutkan setelah QGIS dibuka lagi.
- Batasnya 2.000 tile untuk ekspor langsung, 20.000 tile lewat cache, dan 1.000 poligon.

### Bahasa

Tampilan tersedia dalam bahasa Indonesia (bawaan) dan Inggris. Gantilah lewat tombol **ID** atau **EN** di kanan atas panel.

## Sumber data

| Data                  | Sumber                                                                                                                                   |
| --------------------- | ---------------------------------------------------------------------------------------------------------------------------------------- |
| Foto udara dan TMI    | [Peta Dasar ATR/BPN](https://petadasar.atrbpn.go.id/), Direktorat Jenderal Survei dan Pemetaan Pertanahan dan Ruang, Kementerian ATR/BPN |
| Pencarian nama tempat | [Nominatim](https://nominatim.openstreetmap.org/), data © [kontributor OpenStreetMap](https://www.openstreetmap.org/copyright)           |

Hak atas foto udara dan TMI ada pada penyedianya. Baca disclaimer di portal sebelum mengunduh, memakai, atau membagikan datanya.

## Bila ada masalah

- **CAPTCHA ditolak:** ketik tulisan pada gambar baru yang muncul.
- **Foto udara kosong:** perbesar peta, atau coba daerah lain.
- **Folder cache tidak bisa dipakai:** pilih folder lain, misalnya bila komputer tidak mempunyai drive D.
- **Masih gagal:** klik **Salin diagnosis** bila tombolnya muncul, lalu kirim hasilnya lewat [halaman Issues](https://github.com/krszxcksky/Peta-Dasar-ATRBPN/issues). Cookie tidak disertakan.
