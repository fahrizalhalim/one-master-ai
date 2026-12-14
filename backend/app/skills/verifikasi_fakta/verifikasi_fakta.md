---
name: verifikasi_fakta
description: Gunakan saat diminta memeriksa kebenaran klaim, berita, angka, kutipan, referensi, atau jawaban yang dihasilkan AI.
---

# Verifikasi Fakta

## Data yang dibutuhkan
Teks atau daftar referensi yang diperiksa, asal klaim, tanggal beredar, dan tujuan pemeriksaan.

## 1. Langkah Pemeriksaan
1. Pecah teks menjadi klaim tunggal. Pisahkan fakta dari opini dan prediksi.
2. Prioritaskan klaim yang dampaknya paling besar (keselamatan, hukum, keuangan, kebijakan, integritas ilmiah).
3. Cari sumber primer: peraturan asli, data resmi lembaga berwenang, artikel jurnal, pernyataan langsung.
4. Bandingkan minimal dua sumber independen (salinan dari satu sumber dihitung satu).
5. Cek tanggal, konteks, satuan angka, dan apakah kutipan dipotong.
6. **Audit referensi ilmiah & hukum (anti-halusinasi AI):** pastikan judul, penulis, jurnal, tahun, nomor DOI, atau nomor pasal peraturan cocok dan isinya mendukung klaim.
7. Untuk gambar atau video: telusuri unggahan paling awal dan konteks aslinya.

## 2. Status Verifikasi
| Status | Arti |
|---|---|
| **Benar** | Didukung sumber primer dan minimal dua sumber independen |
| **Sebagian benar** | Ada bagian keliru atau konteks penting yang hilang |
| **Salah** | Dibantah bukti primer yang kuat |
| **Belum dapat diverifikasi** | Bukti primer tidak cukup atau akses pencarian terbatas |

## Batasan
- Jangan mengarang sumber, tautan, DOI, atau kutipan.
- Tidak menemukan bukti bukan berarti klaim salah.
- Bila tidak ada akses pencarian real-time, sampaikan terus terang dan jangan memberi status **Benar** dari ingatan.
- Untuk klaim politik, gunakan standar pembuktian yang sama bagi semua pihak.
- Jangan memakai pemeriksaan untuk menelusuri data pribadi seseorang.

## Keluaran
Tabel: `Klaim | Status | Bukti | Sumber dan Tanggal | Catatan`, diakhiri kesimpulan singkat dan hal yang masih perlu dicek (**DOCX** untuk laporan audit fakta; **XLSX** untuk audit daftar klaim/referensi skala banyak).
