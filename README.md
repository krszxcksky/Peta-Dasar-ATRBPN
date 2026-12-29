<a id="bahasa-indonesia"></a>

[Bahasa Indonesia](#bahasa-indonesia) | [English](#english)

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

---

<a id="english"></a>

# Peta Dasar ATRBPN (English)

A QGIS plugin that shows aerial photos and the TMI (Tile Map Index) from the [Peta Dasar ATR/BPN](https://petadasar.atrbpn.go.id/) portal directly in QGIS. Tiles can be saved to a cache for offline use, and aerial photos can be exported to GeoTIFF, MBTiles, or GeoPackage.

The portal's CAPTCHA appears in the plugin panel and is filled in by the user. The plugin does not open a browser and does not need a local proxy.

> This plugin is not an official product of the Indonesian Ministry of Agrarian Affairs and Spatial Planning / National Land Agency (ATR/BPN).

## Requirements

- QGIS 3.36 or later, including QGIS 4.
- An internet connection to `petadasar.atrbpn.go.id`. Tiles already saved in the cache can be opened without internet.
- Enough disk space if you use the cache or export.
- No additional Python packages are needed.

## Installation

1. Download `peta_dasar_atrbpn-1.0.0.zip`. Do not extract it.
2. In QGIS, open **Plugins > Manage and Install Plugins…**
3. Select the **Install from ZIP** tab.
4. Choose the ZIP file, then click **Install Plugin**.
5. If you were using an older version, restart QGIS.

Once installed, the plugin is in the **Plugins > Peta Dasar ATRBPN** menu and on the toolbar. If it does not appear, tick **Peta Dasar ATRBPN** in the **Installed** tab.

## Usage

The interface starts in Indonesian. The steps below use the English labels.

1. Open **Plugins > Peta Dasar ATRBPN > Tampilkan peta…**, then click **EN** at the top right of the panel to switch to English.
2. Type the text in the CAPTCHA image, then click **Submit and show the map**.
3. The **TMI ATRBPN** and **Foto Udara ATRBPN** (aerial photo) layers are added to the project.
4. Zoom in if the aerial photo is not visible yet. Aerial photos are available at zoom 12 to 22 and TMI at zoom 5 to 19, but not every area and zoom has aerial photos.

When the portal session expires, the plugin tells you and the CAPTCHA must be filled in again.

## Features

### Map

- Aerial photos and TMI as QGIS layers, loaded in the background.
- Search for a village, district, regency, place, or coordinate.
- Server status and the current zoom level.
- Transparency and blend mode for each layer.
- Swipe and split view to compare maps.

### Cache

- Choose your own cache folder. The default is `D:/Cache`.
- Tick **Save the tiles shown on the map to this folder** to save tiles as you browse the map.
- Download an area to the cache for several zooms at once.
- **Show cache only (no CAPTCHA)** opens tiles that are already saved.
- Cache coverage on the map, with separate layers for TMI and aerial photos.
- Folder count, file count, size, and cache deletion.
- Cache size limit. This option is off at first. When it is on and the limit is exceeded, the oldest saved tiles are deleted automatically.

### Aerial photo export

| Result              | Description                                                   |
| ------------------- | ------------------------------------------------------------- |
| GeoTIFF             | One file for one area, which can be clipped by a polygon      |
| GeoTIFF per polygon | One file for each polygon, named from an attribute field      |
| MBTiles             | Several zooms in one file                                     |
| GeoPackage          | Several zooms in one file                                     |

- The area comes from the layer extent, the map extent, a drawing on the map, or a polygon.
- GeoTIFF has options for CRS, pixel size, resampling, compression, and overviews.
- Download progress is shown. Downloads can be paused, and exports via the cache can be resumed after QGIS is restarted.
- The limits are 2,000 tiles for direct export, 20,000 tiles via the cache, and 1,000 polygons.

### Language

The interface is available in Indonesian (default) and English. Switch with the **ID** or **EN** button at the top right of the panel.

## Data sources

| Data                  | Source                                                                                                                                                  |
| --------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------- |
| Aerial photos and TMI | [Peta Dasar ATR/BPN](https://petadasar.atrbpn.go.id/), Direktorat Jenderal Survei dan Pemetaan Pertanahan dan Ruang, Ministry of ATR/BPN                 |
| Place name search     | [Nominatim](https://nominatim.openstreetmap.org/), data © [OpenStreetMap contributors](https://www.openstreetmap.org/copyright)                          |

The rights to the aerial photos and TMI belong to their provider. Read the disclaimer on the portal before downloading, using, or sharing the data.

## Troubleshooting

- **CAPTCHA rejected:** type the text in the new image that appears.
- **Blank aerial photo:** zoom in, or try another area.
- **The cache folder cannot be used:** choose another folder, for example if the computer has no D drive.
- **Still not working:** click **Copy diagnostics** if the button appears, then send the result through the [Issues page](https://github.com/krszxcksky/Peta-Dasar-ATRBPN/issues). Cookies are not included.
