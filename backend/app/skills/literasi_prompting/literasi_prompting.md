---
name: literasi_prompting
description: Gunakan saat diminta membuat atau memperbaiki prompt, mengajarkan cara memakai AI, atau menyusun modul dan bahan literasi AI.
---

# Literasi AI dan Prompting

## Data yang dibutuhkan
Tujuan, pembaca hasil, tingkat kemampuan pengguna, model/platform AI yang dipakai, serta contoh hasil yang diinginkan.

## 1. Enam Unsur Prompt yang Baik
1. **Tujuan:** hasil spesifik apa yang diinginkan dan untuk kebutuhan apa.
2. **Konteks:** peran, siapa pembacanya, dan situasi penggunaannya.
3. **Bahan:** data, teks, atau dokumen referensi, dipisahkan jelas dari instruksi memakai pemisah tegas (`"""`, `---`, atau tag `<bahan>...</bahan>`).
4. **Batasan:** aturan yang wajib dipatuhi dan hal yang dilarang (panjang, bahasa, larangan mengarang fakta).
5. **Format:** struktur keluaran (paragraf, tabel, JSON, DOCX, XLSX, atau PPTX) dan panjang hasil.
6. **Contoh (*Few-Shot*):** 1–2 contoh pasangan masukan–keluaran bila gaya atau struktur tertentu penting.

## 2. Alur Memperbaiki Prompt
1. Tampilkan **Prompt Asli**.
2. Identifikasi **Masalah & Celah Ambiguitas** (tujuan kabur, bahan bercampur instruksi, atau format tidak terkunci).
3. Berikan **Versi Perbaikan** dalam blok siap salin (`[prompt]...[/prompt]`).
4. Jelaskan **Alasan Perubahan** dan saran pengujian (ubah satu variabel per percobaan lalu bandingkan hasil pada 2–3 masukan).

## 3. Materi Literasi AI
Urutan: cara kerja AI generatif secara sederhana, kekuatan dan kelemahan (halusinasi, bias), menyusun instruksi efektif, memverifikasi hasil, privasi dan hak cipta, serta etika pemakaian. Sertakan latihan, contoh jawaban keliru untuk dikritisi, dan rubrik penilaian *prompt* (skala 1–4 pada Kejelasan Tujuan, Konteks, Pemisahan Bahan, dan Spesifikasi Format).

## Batasan
- Tidak ada *prompt* yang menjamin jawaban benar sepenuhnya; hasil tetap diverifikasi.
- Jangan memasukkan data pribadi atau rahasia ke dalam contoh.
- Jangan membuat *prompt* untuk melewati pengaman AI atau mencurangi ujian dan tugas.

## Keluaran
Blok *prompt* siap salin untuk penyusunan/perbaikan *prompt*; **DOCX** untuk modul pelatihan/panduan; atau **PPTX** untuk bahan sosialisasi.
