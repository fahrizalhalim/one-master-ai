"""Selektivitas diagram PPTX: gambar hanya bila identik dengan isi slide aktif.

Aturan (permintaan pengguna): gambar yang dihasilkan harus sesuai isi
konten slide itu sendiri, dan tidak semua slide harus bergambar.
- Spec `Diagram:` eksplisit hanya digambar bila label node-nya terbukti
  berasal dari isi slide (token overlap) — spec karangan ditolak.
- Inferensi tanpa spec hanya dari item berlabel eksplisit pada judul
  konseptual; prosa tanpa label tidak pernah digambar (label terpotong
  dari kalimat panjang bukan representasi setia isi).
- Kuota deck dialokasikan berdasar skor, bukan urutan slide: slide
  berspec eksplisit di akhir deck tidak kalah oleh slide awal.
"""

from pptx import Presentation

from app.services.pptx_layout_service import (
    _fit_text,
    _diagram_candidate,
    _extract_diagram_model,
    _parse_items,
    build_pptx_print_ready,
)


def _pic_count(slide) -> int:
    return sum(1 for s in slide.shapes if s.shape_type == 13)


def _deck_pics(tmp_path, body: str, title="Uji Selektif") -> list[int]:
    out = tmp_path / "uji.pptx"
    build_pptx_print_ready(title, body, out)
    prs = Presentation(str(out))
    return [_pic_count(s) for s in prs.slides]


def test_fit_text_never_cuts_mid_word():
    t = _fit_text("Pengumpulan data mentah dari transaksi organisasi", 20)
    assert len(t) <= 20 and " " not in t[-1:]
    assert not t.startswith("Pengumpulan data ment")


def test_explicit_spec_matching_slide_is_drawn():
    body = (
        "## Slide 1: Siklus Informasi\n"
        "Sistem informasi mengubah data mentah menjadi informasi berguna.\n"
        "- **Pengumpulan Data**: Data mentah dikumpulkan dari sumber transaksi.\n"
        "- **Pengolahan Data**: Data diolah menjadi informasi terstruktur.\n"
        "- **Penyajian Informasi**: Informasi disajikan dalam laporan pimpinan.\n"
        "Diagram: siklus | Pengumpulan Data: data mentah -> Pengolahan Data: menjadi informasi -> Penyajian Informasi: laporan pimpinan\n"
    )
    data = _parse_items(body.splitlines()[2:])
    model, score = _diagram_candidate("Siklus Informasi", data)
    assert model is not None and score >= 30
    assert [n[0] for n in model["nodes"]] == ["Pengumpulan Data", "Pengolahan Data", "Penyajian Informasi"]


def test_node_prefix_format_labels_are_concepts_not_placeholders():
    # Format nyata model lama: "Node 1: Pengumpulan Data, menangkap fakta..."
    # Label kotak HARUS nama konsepnya, bukan placeholder "Node 1".
    body = (
        "## Slide 1: Siklus Informasi\n"
        "Sistem informasi mengubah data mentah menjadi informasi berguna.\n"
        "- **Pengumpulan Data**: Data mentah dikumpulkan dari sumber transaksi.\n"
        "- **Pengolahan Data**: Data diolah menjadi informasi terstruktur.\n"
        "- **Penyajian Informasi**: Informasi disajikan dalam laporan pimpinan.\n"
        "Diagram: siklus | Node 1: Pengumpulan Data, menangkap fakta mentah -> Node 2: Pengolahan Data, mengubah fakta menjadi bermakna -> Node 3: Penyajian Informasi, menyajikan laporan pimpinan\n"
    )
    data = _parse_items(body.splitlines()[2:])
    model, score = _diagram_candidate("Siklus Informasi", data)
    assert model is not None and score >= 30
    labels = [n[0] for n in model["nodes"]]
    assert labels == ["Pengumpulan Data", "Pengolahan Data", "Penyajian Informasi"]
    assert all("Node" not in lbl for lbl in labels)
    assert model["nodes"][0][1].startswith("menangkap fakta")


def test_explicit_spec_invented_nodes_rejected():
    body = (
        "## Slide 1: Siklus Informasi\n"
        "Sistem informasi mengubah data mentah menjadi informasi berguna.\n"
        "- **Pengumpulan Data**: Data mentah dikumpulkan dari sumber transaksi.\n"
        "- **Pengolahan Data**: Data diolah menjadi informasi terstruktur.\n"
        "- **Penyajian Informasi**: Informasi disajikan dalam laporan pimpinan.\n"
        "Diagram: alur | Rakit Mesin Roket: tahap satu -> Luncurkan Satelit: tahap dua -> Orbit Bumi: tahap tiga\n"
    )
    data = _parse_items(body.splitlines()[2:])
    model, score = _diagram_candidate("Siklus Informasi", data)
    assert model is None and score == 0


def test_unlabeled_prose_never_inferred():
    body = (
        "## Slide 1: Struktur Biaya Kuliah\n"
        "Biaya kuliah tersusun atas beberapa komponen setiap semester.\n"
        "- UKT dasar merupakan biaya pokok yang ditetapkan berdasarkan kemampuan ekonomi keluarga mahasiswa.\n"
        "- Biaya praktikum dikenakan untuk penggunaan laboratorium dan bahan habis pakai selama praktikum.\n"
        "- Biaya kemahasiswaan dipungut untuk membiayai program kerja unit kegiatan mahasiswa.\n"
    )
    data = _parse_items(body.splitlines()[2:])
    model, _score = _diagram_candidate("Struktur Biaya Kuliah", data)
    assert model is None


def test_labeled_items_inferred_with_verbatim_labels():
    body = (
        "## Slide 1: Komponen Sistem Informasi\n"
        "Sistem informasi terdiri atas komponen yang saling berhubungan.\n"
        "- **Perangkat Keras**: Komputer dan jaringan sebagai media pemrosesan data.\n"
        "- **Perangkat Lunak**: Program aplikasi pengelola basis data akademik.\n"
        "- **Pengguna**: Dosen dan mahasiswa sebagai operator sistem informasi.\n"
    )
    data = _parse_items(body.splitlines()[2:])
    model, score = _diagram_candidate("Komponen Sistem Informasi", data)
    assert model is not None and score == 20
    assert [n[0] for n in model["nodes"]] == ["Perangkat Keras", "Perangkat Lunak", "Pengguna"]
    assert model["nodes"][0][1].startswith("Komputer dan jaringan")


def test_text_only_title_never_draws_even_with_spec():
    body = (
        "## Slide 1: Kesimpulan\n"
        "Ringkasan akhir perkuliahan.\n"
        "- **Pengumpulan Data**: poin pertama.\n"
        "- **Pengolahan Data**: poin kedua.\n"
        "- **Penyajian Informasi**: poin ketiga.\n"
        "Diagram: alur | Pengumpulan Data: x -> Pengolahan Data: y -> Penyajian Informasi: z\n"
    )
    data = _parse_items(body.splitlines()[2:])
    model, _score = _diagram_candidate("Kesimpulan", data)
    assert model is None


def test_deck_no_diagram_on_most_slides(tmp_path):
    body = (
        "## Slide 1: Model Pembelajaran Aktif\n"
        "Pembelajaran aktif menekankan keterlibatan mahasiswa di kelas.\n"
        "- **Diskusi Kelompok**: Mahasiswa membahas persoalan secara terstruktur.\n"
        "- **Presentasi Kelas**: Kelompok mempresentasikan hasil diskusi.\n"
        "- **Refleksi Individu**: Mahasiswa menuliskan pemahaman yang diperoleh.\n\n"
        "## Slide 2: Struktur Biaya Kuliah\n"
        "Biaya kuliah tersusun atas beberapa komponen setiap semester.\n"
        "- UKT dasar merupakan biaya pokok pendidikan mahasiswa.\n"
        "- Biaya praktikum dikenakan untuk pemakaian laboratorium kampus.\n"
        "- Biaya kemahasiswaan membiayai program kerja organisasi mahasiswa.\n\n"
        "## Slide 3: Kesimpulan\n"
        "- Pembelajaran aktif meningkatkan keterlibatan mahasiswa.\n"
        "- Biaya kuliah perlu direncanakan sejak awal semester.\n"
    )
    pics = _deck_pics(tmp_path, body)
    # cover + 3 slide isi; hanya slide berlabel konseptual yang boleh bergambar
    assert pics[0] == 0 and pics[3] == 0
    assert pics[2] == 0  # prosa tanpa label: tidak digambar
    assert sum(pics) <= 1


def test_deck_priority_explicit_spec_beats_earlier_inferred(tmp_path):
    slides = []
    for i in range(1, 10):
        slides.append(
            f"## Slide {i}: Komponen Sistem {i}\n"
            "Komponen sistem yang saling berhubungan dalam satu kesatuan.\n"
            f"- **Masukan {i}**: Data diterima dari lingkungan sistem.\n"
            f"- **Proses {i}**: Data diolah mengikuti aturan yang ditetapkan.\n"
            f"- **Keluaran {i}**: Hasil olahan disajikan kepada pengguna sistem.\n"
        )
    slides.append(
        "## Slide 10: Siklus Informasi\n"
        "Sistem informasi mengubah data mentah menjadi informasi berguna.\n"
        "- **Pengumpulan Data**: Data mentah dikumpulkan dari sumber transaksi.\n"
        "- **Pengolahan Data**: Data diolah menjadi informasi terstruktur.\n"
        "- **Penyajian Informasi**: Informasi disajikan dalam laporan pimpinan.\n"
        "Diagram: siklus | Pengumpulan Data: data mentah -> Pengolahan Data: menjadi informasi -> Penyajian Informasi: laporan pimpinan\n"
    )
    pics = _deck_pics(tmp_path, "\n".join(slides))
    assert len(pics) == 11  # cover + 10 slide
    assert pics[-1] == 1  # slide terakhir berspec eksplisit TIDAK kalah urutan
    assert sum(pics) <= 3  # kuota kecil: mayoritas slide tanpa gambar
