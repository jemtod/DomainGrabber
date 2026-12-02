# DGrab

[![Python 3.8+](https://img.shields.io/badge/Python-3.8%2B-3776AB?logo=python&logoColor=white)](https://www.python.org/)
[![MIT License](https://img.shields.io/badge/License-MIT-2f855a.svg)](./LICENSE)

DGrab mengumpulkan domain dari sumber publik berdasarkan tanggal, keyword, TLD,
dan daftar popularitas. Jalankan lewat menu interaktif atau CLI, lalu simpan hasil
sebagai teks, CSV, atau JSON.

> Gunakan untuk data publik dan aktivitas yang diizinkan.

[Mulai cepat](#mulai-cepat) · [Fitur](#fitur) · [Mode](#mode-pengambilan) · [Contoh CLI](#contoh-cli) · [Konfigurasi](#konfigurasi) · [Resume dan ekspor](#resume-dan-ekspor) · [Hasil](#hasil) · [Pemecahan masalah](#pemecahan-masalah)

## Tampilan

| Menu | Contoh hasil |
| --- | --- |
| ![Menu utama DGrab](./menu.png) | ![Contoh hasil pemindaian DGrab](./scan.png) |

## Mulai cepat

```bash
git clone https://github.com/jemtod/DomainGrabber.git
cd DomainGrabber
python -m venv .venv
```

Jika sistem Anda memakai perintah `python3`, gunakan perintah itu untuk membuat
virtual environment.

Aktifkan virtual environment, lalu pasang dependensi:

```bash
# Linux atau macOS
source .venv/bin/activate
python -m pip install -r require.txt
```

```powershell
# Windows PowerShell
.\.venv\Scripts\Activate.ps1
python -m pip install -r require.txt
```

Jalankan menu interaktif:

```bash
python main.py
```

Python 3.8 atau lebih baru dan koneksi internet diperlukan. `require.txt` sudah
mencakup `requests[socks]` dan `colorama`. Tkinter diperlukan untuk dialog file
pada menu keyword dan pemilihan proxy; CLI tidak memakai Tkinter.

## Fitur

- Cari domain berdasarkan tanggal, keyword, dan TLD.
- Ambil domain dari TopMillion atau daftar peringkat Tranco.
- Gunakan proxy HTTP, HTTPS, SOCKS4, atau SOCKS5.
- Lanjutkan job dengan checkpoint menggunakan `--resume`.
- Ekspor domain ke CSV atau JSON beserta sumber, query, dan waktu ditemukan.
- Filter TLD, domain yang dikecualikan, dan panjang hostname.
- Sesuaikan worker, timeout, dan direktori hasil.
- Normalisasi dan deduplikasi domain sebelum menyimpan.

## Mode pengambilan

| Mode CLI | Menu | Sumber dan perilaku |
| --- | --- | --- |
| `date` | `1` | Halaman domain dari CubDomain dalam rentang tanggal. Batas default 31 hari. |
| `keyword` | `2` | Pencarian URLScan; memakai `crt.sh` jika URLScan tidak memberi hasil. |
| `tld` | `3`, `4`, `5` | Pilih `azstats`, `pagesinventory`, atau `topsitessearch`, sesuai urutan menu. Sumber azstats dan pagesinventory mencoba fallback `crt.sh`. |
| `random` | `6` | Mengambil domain dari halaman TopMillion. |
| `tranco` | `7` | Mengambil daftar peringkat Tranco terbaru, dari 1 sampai 1.000.000 domain. Default 10.000. |
| `export` | CLI | Mengekspor hasil yang sudah tersimpan ke CSV atau JSON. |

Gunakan mode CLI untuk config, resume, filter, dan ekspor CSV/JSON.

## Contoh CLI

Lihat seluruh opsi dengan `python main.py --help`.

```bash
# Keyword: satu keyword per baris di keyword.txt
python main.py --mode keyword --input keyword.txt --resume

# TLD dari azstats
python main.py --mode tld --tld com,net --source azstats --workers 10 --resume

# TLD dari topsitessearch, 10 halaman untuk setiap TLD
python main.py --mode tld --tld com,org --source topsitessearch --pages 10

# Rentang tanggal
python main.py --mode date --from 2025-01-01 --to 2025-01-03

# Domain dari TopMillion
python main.py --mode random --resume

# 10.000 domain teratas dari Tranco, sekaligus ekspor CSV
python main.py --mode tranco --limit 10000 --format csv

# Ekspor ulang hasil yang sudah ada
python main.py --mode export --format json --export-path Result/domains.json
```

Untuk menambahkan filter dan proxy:

```bash
python main.py --mode keyword --input keyword.txt --proxy proxies.txt --exclude-file exclude.txt --filter-tld com,org --min-domain-length 8
```

`keyword.txt`, `proxies.txt`, dan `exclude.txt` berisi satu entri per baris.
Titik di depan TLD boleh disertakan. File proxy menerima alamat dengan skema
`http://`, `https://`, `socks4://`, atau `socks5://`; alamat tanpa skema dianggap
sebagai proxy HTTP.

### Batas dan opsi penting

| Opsi | Default atau batas |
| --- | --- |
| `--workers` | Default 20, maksimum 100. `topsitessearch` memakai maksimal 5 worker. |
| `--pages` | Default 1, maksimum 1.000 halaman per TLD untuk `topsitessearch`. |
| `--limit` | Default 10.000, maksimum 1.000.000 untuk Tranco. |
| `--max-date-range-days` | Default 31 hari untuk mode `date`. |
| `--timeout` | Timeout request umum, default 15 detik. |
| `--output-dir` | Default `Result`. |

Saat menerima `429`, DGrab mengikuti `Retry-After` untuk mencoba ulang request
URLScan. Jika sumber membatasi akses, kurangi jumlah request atau worker dan
beri waktu sebelum mencoba lagi.

## Konfigurasi

Simpan opsi default dalam file JSON, misalnya `config.json`:

```json
{
  "output_dir": "Result",
  "workers": 10,
  "request_timeout": 15,
  "keyword_timeout": 20,
  "max_date_range_days": 31,
  "source": "azstats",
  "filter_tlds": ["com", "org"],
  "exclude_domains": ["example.com"],
  "min_domain_length": 0
}
```

Gunakan dengan `python main.py --mode tld --tld com,org --config config.json`.
Opsi CLI yang tersedia akan menggantikan nilai config yang sama. Untuk memakai
proxy dari config, tambahkan `"proxy_file": "proxies.txt"` setelah menyiapkan
file proxy tersebut. `keyword_timeout` mengatur timeout pencarian keyword.

## Resume dan ekspor

Tambahkan `--resume` untuk melanjutkan job keyword, TLD, random, atau Tranco. DGrab
mencatat task yang berhasil di `Result/checkpoint.json` (atau direktori output
yang dipilih). Task gagal tidak ditandai selesai, sehingga bisa dicoba kembali.

Pada Tranco, checkpoint mengikuti ID daftar dan batas jumlah domain. Daftar
terbaru yang berbeda akan diproses sebagai job baru. Gunakan `--checkpoint`
untuk memilih lokasi checkpoint lain.

Tambahkan `--format csv` atau `--format json` ke mode pengambilan untuk membuat
ekspor setelah job selesai. Ekspor mencakup semua hasil teks yang tersimpan di
direktori output yang dipilih. Kolom ekspor adalah `domain`, `source`, `query`,
`found_at`, dan `validation`. Nilai `validation` adalah `not checked`; DGrab
menormalisasi format hostname, tetapi tidak memeriksa DNS atau ketersediaan situs.

## Hasil

Semua file disimpan di `Result/` secara default. Domain baru ditambahkan ke file
hasil yang sesuai; domain duplikat dilewati.

| File | Isi |
| --- | --- |
| `cubdomain_bydate.txt` | Hasil mode tanggal. |
| `domain_keyword.txt` | Hasil pencarian keyword. |
| `grab_tld.txt` | Hasil pencarian TLD. |
| `Random-Domain.txt` | Hasil TopMillion. |
| `Tranco-Domain.txt` | Hasil Tranco. |
| `export.csv` / `export.json` | Ekspor hasil tersimpan. |
| `checkpoint.json` | Status task untuk resume. |

Metadata domain baru disimpan dalam file `.metadata.jsonl` di samping file
hasilnya dan digunakan untuk mengisi kolom ekspor. File teks hasil dibuat saat
domain baru berhasil disimpan; ekspor dapat dibuat meski tidak ada domain.

## Pemecahan masalah

| Masalah | Langkah yang bisa dicoba |
| --- | --- |
| `ModuleNotFoundError` | Aktifkan virtual environment dan jalankan `python -m pip install -r require.txt`. |
| Dialog file tidak terbuka | Pastikan Tkinter tersedia, atau gunakan mode CLI dengan `--input` dan `--proxy`. |
| Tidak ada domain ditemukan | Periksa pesan error. Sumber mungkin tidak tersedia, membatasi request, atau mengubah struktur halaman. |
| `429 Too Many Requests` | Kurangi jumlah keyword/halaman atau worker, lalu beri jeda sebelum mencoba kembali. |

## Lisensi dan penggunaan

DGrab dirilis di bawah [MIT License](./LICENSE). Hormati ketentuan penggunaan,
rate limit, dan kebijakan privasi setiap sumber. Jangan gunakan tool untuk
mengakses sistem tanpa izin, membanjiri layanan, mengirim spam, atau menghindari
kontrol akses.
