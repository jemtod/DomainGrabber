# DGrab

Command-line tool Python untuk mengumpulkan domain dari sumber publik berdasarkan tanggal, keyword, TLD, atau daftar situs populer.

> Gunakan DGrab hanya untuk data publik dan aktivitas yang memiliki izin.

## Tampilan

### Menu utama

![DGrab menu](./menu.png)

### Contoh pencarian

![DGrab scan](./scan.png)

## Fitur utama

- Banner ASCII ditampilkan di tengah terminal.
- Pencarian berdasarkan rentang tanggal melalui CubDomain.
- Pencarian berdasarkan keyword melalui URLScan.
- Pencarian domain berdasarkan satu atau beberapa TLD.
- Pengambilan domain dari halaman TopMillion secara otomatis.
- Pengambilan daftar domain populer Tranco dengan batas jumlah yang dipilih.
- Deduplikasi domain secara otomatis.
- Proxy opsional untuk menu keyword, termasuk rotasi proxy ketika menerima `429`.
- Resume job keyword/TLD/halaman melalui checkpoint.
- Ekspor CSV/JSON dengan sumber, query, waktu ditemukan, dan status validasi.
- CLI tanpa dialog file untuk Linux, VPS, Docker, dan automation.
- Filter TLD, domain yang dikecualikan, panjang hostname, timeout, dan worker.

## Persyaratan

- Python 3.8 atau lebih baru.
- Koneksi internet untuk mengambil sumber publik.
- Tkinter hanya diperlukan jika memakai dialog file menu interaktif.
- `requests`.
- `colorama`.
- Dukungan SOCKS memerlukan `requests[socks]`.

## Instalasi

Buka PowerShell pada folder project:

```powershell
cd D:\Dgrab
```

Buat virtual environment jika diperlukan:

```powershell
python -m venv .venv
.venv\Scripts\Activate.ps1
```

Install dependency:

```powershell
pip install -r require.txt
```

Untuk dukungan proxy SOCKS :

```powershell
pip install "requests[socks]"
```

## Menjalankan

```powershell
python main.py
```

### CLI tanpa dialog

CLI menerima file secara langsung dan tidak memerlukan Tkinter:

```bash
python main.py --mode keyword --input keyword.txt --resume
python main.py --mode tld --tld com,net --source azstats --workers 10 --resume
python main.py --mode tld --tld com,org --source topsitessearch --pages 10
python main.py --mode date --from 2026-01-01 --to 2026-01-03
python main.py --mode random --resume
python main.py --mode tranco --limit 10000 --resume
python main.py --mode export --format csv --export-path Result/domains.csv
```

Tambahkan `--format csv` atau `--format json` ke mode pengambilan untuk
membuat ekspor setelah job selesai. Ekspor memuat `domain`, `source`, `query`,
`found_at`, dan `validation`. Nilai `validation` adalah `not checked`; tool
tidak melakukan pengecekan DNS atau HTTP pada domain.

Contoh filter dan proxy:

```bash
python main.py --mode keyword --input keyword.txt --proxy proxies.txt \
  --exclude-file exclude.txt --filter-tld com,org --min-domain-length 8
```

Gunakan `--help` untuk semua opsi. Worker dibatasi maksimum 100. Rentang tanggal
default maksimum 31 hari agar tidak mengirim request dalam jumlah besar; ubah
dengan `--max-date-range-days` atau config.

### Config JSON

```json
{
  "output_dir": "Result",
  "workers": 10,
  "request_timeout": 15,
  "keyword_timeout": 20,
  "max_date_range_days": 31,
  "proxy_file": "proxies.txt",
  "source": "azstats",
  "filter_tlds": ["com", "org"],
  "exclude_domains": ["example.com"],
  "min_domain_length": 0
}
```

Jalankan dengan `--config config.json`. Opsi CLI yang diberikan mengganti nilai
config yang sama.

### Resume

Tambahkan `--resume` pada mode keyword, TLD, atau random. Checkpoint berada di
`Result/checkpoint.json` atau direktori output yang dipilih. Hanya task sukses
yang ditandai. Untuk memulai ulang, hapus checkpoint atau pilih path berbeda
dengan `--checkpoint`.

Menu yang tersedia:

```text
[1] Grabber By Date
[2] Grabber By KeyWord
[3] Grabber By TLD (azstats.org)
[4] Grabber By TLD (pagesinventory.com)
[5] Grabber By TLD (topsitessearch.com)
[6] Grabber Domain Random (www.topmillion.net)
[7] Grabber Popular Domains (Tranco)
```

## Penggunaan

### 1. Grabber By Date

Pilih menu `1`, kemudian masukkan tanggal awal dan akhir dengan format `YYYY-mm-dd`.

```text
From Date: 2025-01-01
To Date: 2025-01-03
```

Tanggal awal tidak boleh lebih besar daripada tanggal akhir. Tool mengambil halaman tanggal terlebih dahulu, kemudian mengambil domain dari halaman yang ditemukan. Rentang default maksimum adalah 31 hari; ubah melalui config atau opsi CLI.

### 2. Grabber By Keyword

Pilih menu `2`. Dialog file akan terbuka otomatis. Pilih file teks dengan satu keyword pada setiap baris:

```text
shop
news
technology
gaming
```

Baris kosong diabaikan. Satu keyword dikirim sebagai satu query URLScan. Jika URLScan berhasil tetapi tidak memberi hasil, tool mencoba Certificate Transparency melalui `crt.sh`. Progress ditampilkan dengan format:

```text
[1/4] Searching keyword shop via URLScan...
```

#### Pilihan proxy

Sebelum pencarian dimulai dari menu, tool menanyakan:

```text
Use proxy? (y/n):
```

Pilih `n` untuk koneksi langsung. Pilih `y` untuk membuka dialog pemilihan file proxy. Isi file proxy satu alamat per baris:

```text
http://127.0.0.1:8080
https://127.0.0.1:3128
socks5://127.0.0.1:9050
```

Alamat tanpa skema juga diterima dan dianggap sebagai proxy HTTP:

```text
127.0.0.1:8080
```

Proxy digunakan bergantian. Jika proxy menerima status `429`, tool mencoba proxy berikutnya untuk request yang sama. URLScan yang tetap memberi status `429` dicoba ulang untuk keyword yang sama hingga tiga kali sesuai header `Retry-After` (maksimum tunggu 120 detik per percobaan).

> Catatan: proxy harus dapat digunakan dan memiliki akses internet. Proxy yang lambat, mati, atau menolak HTTPS dapat menghasilkan timeout atau `ConnectionError`.

### 3. Grabber By TLD — azstats.org

Pilih menu `3`, lalu masukkan satu atau beberapa TLD yang dipisahkan koma:

```text
com,net,co,us
```

Titik di depan TLD boleh digunakan, tetapi akan dihapus otomatis. Jika sumber utama gagal atau tidak menghasilkan domain, tool mencoba fallback Certificate Transparency melalui `crt.sh`.

### 4. Grabber By TLD — pagesinventory.com

Pilih menu `4`, lalu masukkan TLD dengan format yang sama:

```text
com,net,org
```

Sumber lama dapat melakukan redirect, mengembalikan `403`, atau tidak lagi menyediakan struktur halaman yang diharapkan. Jika memungkinkan, tool mencoba fallback `crt.sh` dan menampilkan error sumber secara terpisah.

### 5. Grabber By TLD — topsitessearch.com

Pilih menu `5`, lalu masukkan TLD dan jumlah halaman:

```text
TLD Domain: com,net,org
Total Page: 10
```

Semua TLD diproses untuk jumlah halaman yang dipilih. Menu ini menggunakan jumlah worker yang lebih rendah untuk mengurangi risiko pembatasan sumber. Link yang sama tidak disimpan berulang kali.

### 6. Grabber Domain Random

Pilih menu `6`. Tool mengambil daftar halaman dari TopMillion, lalu mengambil domain dari setiap halaman secara otomatis.

### 7. Grabber Popular Domains — Tranco

Pilih menu `7`, lalu tentukan jumlah domain yang akan diambil (default 10.000,
maksimum 1.000.000). Tranco menyediakan daftar peringkat harian berisi domain
populer; hasil ini melengkapi sumber TopMillion dan bukan pencarian atas seluruh
domain yang terdaftar. CLI setara: `python main.py --mode tranco --limit 10000`.

## Deduplikasi Domain

Semua hasil dinormalisasi sebelum disimpan:

- Huruf besar diubah menjadi huruf kecil.
- Skema `http://` dan `https://` dihapus.
- Port, path, query, fragment, wildcard, dan titik terakhir dibersihkan.
- Label hostname, TLD, serta IDN divalidasi; nilai yang tidak valid dibuang.
- Domain yang sama di dalam response tidak ditulis berulang.
- Domain yang sudah ada di file hasil tidak ditambahkan kembali.

Contoh berikut dianggap sama:

```text
Example.COM
https://example.com/path
example.com.
```

Hasilnya hanya disimpan sebagai:

```text
example.com
```

## File Output

Folder `Result` dibuat otomatis ketika program dijalankan.

| File | Menu |
|---|---|
| `Result/cubdomain_bydate.txt` | Menu 1 |
| `Result/domain_keyword.txt` | Menu 2 |
| `Result/grab_tld.txt` | Menu 3, 4, dan 5 |
| `Result/Random-Domain.txt` | Menu 6 |
| `Result/Tranco-Domain.txt` | Menu 7 |

File hasil dipertahankan dan domain baru ditambahkan ke file yang sama. Metadata untuk domain baru disimpan di file `.metadata.jsonl` di samping hasil teks, lalu dipakai saat ekspor. Deduplikasi membaca isi file lama. Untuk memulai dari kosong, buat backup lalu hapus file hasil, file metadata terkait, dan checkpoint sebelum menjalankan ulang.

## Troubleshooting

### `ModuleNotFoundError`

Install dependency:

```powershell
pip install -r require.txt
```

Jika menggunakan SOCKS:

```powershell
pip install "requests[socks]"
```

### Dialog file tidak muncul

Pastikan Python dipasang bersama komponen Tkinter/Tcl-Tk. Pada Windows, gunakan installer Python resmi dan pastikan komponen tersebut ikut dipasang.

### Banyak `0 domain`

Kemungkinan penyebab:

- Sumber sedang tidak tersedia.
- Sumber mengembalikan `403`, `429`, atau `502`.
- Struktur HTML sumber berubah.
- TLD atau keyword tidak menghasilkan data.
- Request timeout atau proxy tidak dapat terhubung.

Tool menampilkan status error di terminal. Jangan mengulang request secara agresif ketika sumber sedang membatasi akses.

### `429 Too Many Requests`

Untuk menu keyword:

- Dengan proxy, tool mencoba proxy berikutnya secara otomatis.
- URLScan mencoba ulang keyword yang sama hingga tiga kali mengikuti `Retry-After`, dengan waktu tunggu maksimum 120 detik per percobaan.
- Jika semua percobaan gagal, keyword ditandai gagal dan tidak masuk checkpoint agar bisa dicoba lagi.
- Kurangi jumlah keyword atau jalankan file keyword secara bertahap.

### File output belum ada

File output hanya dibuat setelah ada domain yang berhasil ditemukan. Hasil `0` tidak menyebabkan program crash.

## Catatan penggunaan

Gunakan tool hanya untuk data publik dan aktivitas yang memiliki izin. Patuhi hukum, Terms of Service, robots.txt, rate limit, serta kebijakan privasi setiap sumber.

Jangan gunakan tool untuk mengakses sistem tanpa izin, membanjiri layanan, mengirim spam, atau menghindari kontrol akses.

## Lisensi

Project ini menggunakan [MIT License](./LICENSE). Copyright (c) 2026 X-Jama.

Lisensi MIT mengizinkan penggunaan, penyalinan, modifikasi, distribusi,
sublicensing, dan penjualan software dengan syarat pemberitahuan copyright dan
teks lisensi tetap disertakan. Software disediakan tanpa jaminan.

## Panduan kontribusi

Perubahan sebaiknya tetap menjaga:

- penggunaan hanya untuk data publik dan aktivitas yang berizin;
- kepatuhan terhadap rate limit dan Terms of Service sumber;
- deduplikasi hasil;
- dokumentasi yang sesuai dengan perilaku aktual tool;
- validasi syntax sebelum perubahan dikirim.
