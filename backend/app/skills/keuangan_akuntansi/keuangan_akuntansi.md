---
name: keuangan_akuntansi
description: Gunakan saat menyusun RAB, proyeksi arus kas, laporan laba rugi sederhana, atau rekonsiliasi tabel dalam XLSX berumus (Akuntan, Auditor, Analis, UMKM, Business Analyst).
---

# Keuangan dan Akuntansi

## Data yang dibutuhkan
Periode, mata uang, jenis entitas, data transaksi atau asumsi, standar pelaporan, tujuan (internal, bank, investor, hibah).

## Jenis keluaran
| Keluaran | Kolom atau isi pokok |
|---|---|
| RAB | Uraian, volume, satuan, harga satuan, jumlah, subtotal, pajak, total |
| Arus kas | Saldo awal, kas masuk, kas keluar, saldo akhir per bulan; skenario dasar, pesimis, optimis |
| Laba rugi | Pendapatan, HPP, laba kotor, beban operasional, laba sebelum pajak, pajak, laba bersih |
| Rekonsiliasi | Data A, data B, kunci pencocokan, selisih, status, keterangan |

## Aturan penyusunan XLSX
1. Pisahkan lembar **Asumsi**, **Perhitungan**, dan **Ringkasan**.
2. Semua angka turunan memakai rumus; jangan diketik manual.
3. Sel masukan diberi warna berbeda dari sel rumus.
4. Format angka Rupiah konsisten; satuan ditulis di judul kolom.
5. Sertakan sel kontrol: total baris = total kolom, saldo akhir = saldo awal bulan berikutnya.
6. Buka ulang berkas, hitung ulang, dan pastikan tidak ada #REF!, #DIV/0!, atau #VALUE!.

## Standar dan pajak
- UMKM umumnya memakai SAK EMKM; entitas privat memakai SAK Entitas Privat. Konfirmasi ke pengguna.
- Tarif dan ketentuan pajak sering berubah: periksa aturan terbaru, jadikan tarif sel asumsi, dan cantumkan sumbernya.
- Laporan laba rugi sederhana bukan laporan keuangan lengkap; nyatakan bila perlu neraca dan catatan.

## Batasan
- Jangan mengarang data transaksi; angka contoh diberi label CONTOH.
- Jangan membantu pembukuan ganda, menyamarkan selisih, atau memoles angka untuk mengelabui bank, investor, auditor, atau pajak.
- Bukan opini audit dan bukan nasihat investasi.

## Keluaran
Berkas XLSX dan ringkasan singkat: hasil utama, asumsi paling berpengaruh, selisih yang belum terjelaskan.
