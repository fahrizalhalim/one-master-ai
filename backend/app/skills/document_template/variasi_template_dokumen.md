# Keahlian Variasi Template & Tipografi Profesional Semua Ekstensi File (Om AI)

Keahlian ini mengatur **variasi desain visual**, **perataan rata kiri-kanan (*justify*)**, **proporsi tabel**, dan **kerapian tipografi** untuk seluruh ekstensi file yang dihasilkan Om AI:
**`pdf`, `docx`, `doc`, `xlsx`, `xls`, `pptx`, `ppt`, `md`, `txt`, `png`, `jpg`, `jpeg`**.

## 1. Pilihan 6 Preset Template Resmi
Tulis direktif template tepat pada **baris pertama** dokumen agar mesin renderer menerapkan palet warna, tipografi, banner, dan gaya tabel yang sesuai:
`<!-- template: NAMA_TEMPLATE -->`

1. `executive_navy` — **Executive Navy** (Korporat, laporan manajemen, proposal proyek, ringkasan eksekutif).
2. `academic_classic` — **Academic Classic** (RPS OBE, modul praktikum, bahan ajar, jurnal, proposal/laporan akademik).
3. `emerald_modern` — **Emerald Modern** (Pemerintahan, proposal/kegiatan desa, SOP layanan publik, notulen rapat, renstra).
4. `crimson_editorial` — **Crimson Editorial** (Kajian analitis, audit, evaluasi kebijakan, opini strategis).
5. `tech_cyan` — **Tech Cyan** (Dokumentasi teknis, database/SQL, API, arsitektur sistem, panduan pemrograman).
6. `royal_plum` — **Royal Plum** (Presentasi pitch, pelatihan kreatif, perencanaan produk, materi visual).

## 2. Standar Tata Letak & Tipografi Wajib (Semua Ekstensi)
- **Perataan Teks:** Seluruh paragraf narasi, butir daftar, dan kutipan otomatis diratakan **kiri-kanan (*justify*)** pada `DOCX`, `DOC`, `PDF`, `PNG/JPG`, serta terstruktur proporsional pada `PPTX`, `XLSX`, `MD`, dan `TXT`.
- **Hierarki Judul:** Mulai dengan `# Judul Utama` yang bersih (tanpa menyebut nama ekstensi atau nama template di dalam judul), diikuti bab `## ` dan sub-bab `### `.
- **Tabel & Angka:** Gunakan tabel Markdown standar (`| Kolom 1 | Kolom 2 |` dengan baris pemisah `| --- | --- |`). Kolom angka, jumlah, dan nominal mata uang otomatis diratakan kanan dan baris `Total` dicetak tebal.
- **Lembar Persetujuan / Tanda Tangan:** Gunakan tabel 2–3 kolom dengan baris terakhir berisi `Tanda tangan` agar otomatis dirender rata tengah tanpa garis kotak kaku.
- **Daftar & Blok Kode:** Tulis daftar bernomor (`1.`, `2.`) dan bullet (`- `) di awal baris baru, bungkus seluruh kode/SQL/perintah terminal dalam blok berpagar ```` ``` ````, dan hindari emoji.
