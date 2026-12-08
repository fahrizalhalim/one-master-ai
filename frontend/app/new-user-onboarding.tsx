"use client";
import Link from "next/link";

function getProfessionInfo(raw?: string | null) {
  const c = (raw || "").trim();
  const label = c && c.toLowerCase() !== "umum" ? c : "Profesional & Umum";
  const l = c.toLowerCase();

  if (/(mahasiswa|pelajar)/.test(l)) {
    return {
      label,
      tagline: `Membantu riset tugas kuliah, penyusunan makalah/skripsi, dan pemahaman materi belajar bagi ${label}.`,
      points: [
        "Menyusun kerangka makalah, proposal penelitian, laporan praktikum, hingga skripsi/tugas akhir dengan sitasi ilmiah yang rapi.",
        "Merangkum materi kuliah, jurnal PDF, dan modul pelajaran menjadi catatan belajar atau slide presentasi (PPTX/DOCX) siap pakai.",
        "Berlatih tanya-jawab konsep sulit dan mengakses asisten belajar cepat lewat Bot Telegram maupun Web kapan saja.",
      ],
    };
  }
  if (/peneliti/.test(l)) {
    return {
      label,
      tagline: `Mempercepat tinjauan literatur, sintesis jurnal, dan penulisan publikasi ilmiah bagi ${label}.`,
      points: [
        "Melakukan sintesis literature review, menyusun kerangka artikel jurnal, serta merapikan struktur metodologi penelitian.",
        "Mengekstrak temuan utama dari berbagai referensi PDF/Word di workspace pribadi ke dalam tabel perbandingan dan laporan siap unduh.",
        "Akses cepat melalui Bot Telegram dan perintah / untuk mendukung riset dari mana saja.",
      ],
    };
  }
  if (/(dosen|guru|instruktur|kepala sekolah|kependidikan)/.test(l)) {
    return {
      label,
      tagline: `Mempercepat riset, penyusunan perangkat ajar, dan penulisan akademik bagi ${label}.`,
      points: [
        "Menyusun bahan ajar, RPS/silabus, modul praktikum, bank soal evaluasi, hingga kerangka karya ilmiah dan sitasi terstruktur.",
        "Merangkum jurnal PDF & Word di workspace pribadi serta mengekspor dokumen DOCX, PPTX, dan PDF siap pakai.",
        "Akses cepat lewat Bot Telegram & perintah / untuk membantu penyusunan materi perkuliahan maupun kelas kapan saja.",
      ],
    };
  }
  if (/(developer|engineer|data|ai|cyber|it|system|ui\/ux|cloud|digital transformation)/.test(l)) {
    return {
      label,
      tagline: `Mendukung perancangan sistem, analisis teknis, dan otomasi kerja bagi ${label}.`,
      points: [
        "Merancang arsitektur aplikasi, debugging kode lintas bahasa, serta menyusun dokumen teknis (PRD/SRS).",
        "Mengekstrak data terstruktur dari dokumen maupun dataset ke dalam tabel dan laporan siap unduh.",
        "Terhubung dengan alur Otomasi dan Bot Telegram untuk eksekusi tugas teknis dari mana saja.",
      ],
    };
  }
  if (/(pengusaha|umkm|manajer|direktur|konsultan|business|project manager|administrasi|sekretaris|akuntan|auditor|keuangan|hrd|marketing|marketer|sales)/.test(l)) {
    return {
      label,
      tagline: `Membantu pengambilan keputusan, proposal bisnis, dan operasional harian bagi ${label}.`,
      points: [
        "Menyusun business plan, proposal penawaran, SOP kerja, presentasi (PPTX), dan laporan (XLSX) secara instan.",
        "Menganalisis dokumen kontrak, laporan keuangan, serta merangkum notulen rapat dalam satu ruang kerja.",
        "Sinkronisasi dengan Bot Telegram dan fitur Otomasi agar koordinasi bisnis tetap berjalan lancar.",
      ],
    };
  }
  if (/(dokter|perawat|bidan|apoteker|kesehatan|psikolog)/.test(l)) {
    return {
      label,
      tagline: `Mempermudah telaah literatur, edukasi pasien, dan dokumentasi kerja bagi ${label}.`,
      points: [
        "Merangkum jurnal referensi klinis dan menyusun materi edukasi dalam bahasa yang jelas dan terstruktur.",
        "Mengolah dokumen PDF/Word serta membuat bahan presentasi ilmiah atau laporan kegiatan dengan cepat.",
        "Akses lintas Web dan Bot Telegram dengan penyimpanan dokumen pribadi yang rapi.",
      ],
    };
  }
  if (/(content creator|penulis|editor|jurnalis|desainer|fotografer|videografer|arsitek)/.test(l)) {
    return {
      label,
      tagline: `Mempercepat ideasi kreatif, penulisan naskah, dan penyusunan brief bagi ${label}.`,
      points: [
        "Mengembangkan ide konten, kerangka artikel, naskah video, hingga pitch deck dan brief proyek secara terarah.",
        "Mengubah draf tulisan langsung menjadi file dokumen atau presentasi siap pakai (DOCX, PPTX, PDF).",
        "Menyimpan seluruh materi referensi di workspace dan mengaksesnya cepat melalui Bot Telegram.",
      ],
    };
  }
  if (/(asn|tni|polri|advokat|notaris|pekerja sosial)/.test(l)) {
    return {
      label,
      tagline: `Mendukung penyusunan naskah dinas, telaahan dokumen, dan layanan bagi ${label}.`,
      points: [
        "Menyusun draf surat resmi, notulen rapat otomatis, telaahan staf, hingga panduan layanan secara sistematis.",
        "Meninjau dan merangkum berkas regulasi atau dokumen kerja di ruang penyimpanan pribadi.",
        "Terintegrasi dengan Bot Telegram dan Otomasi untuk mendukung mobilitas tugas harian.",
      ],
    };
  }
  return {
    label,
    tagline: `Asisten AI serba bisa untuk menyederhanakan pekerjaan harian ${label}.`,
    points: [
      "Menyusun laporan, surat, proposal, tabel perhitungan, hingga slide presentasi otomatis dalam hitungan detik.",
      "Mengunggah file (PDF, Word, Excel, PowerPoint) untuk dirangkum, diekstrak datanya, atau ditinjau isinya.",
      "Terhubung dengan Bot Telegram pribadi dan fitur Otomasi agar produktivitas tetap terjaga di mana saja.",
    ],
  };
}

export function NewUserOnboarding({
  timeGreeting,
  displayName,
  profession,
  onStartChat,
}: {
  timeGreeting: string;
  displayName: string;
  profession?: string | null;
  onStartChat: () => void;
}) {
  const info = getProfessionInfo(profession);

  return (
    <div className="mb-5 space-y-3.5 sm:mb-6 sm:space-y-4">
      <div className="text-center">
        <div className="mb-3 inline-flex max-w-full items-center gap-2 rounded-full border border-emerald-500/30 bg-emerald-950/20 px-3.5 py-1 text-xs font-medium text-emerald-300">
          <span className="h-1.5 w-1.5 shrink-0 rounded-full bg-emerald-400" />
          <span className="truncate">
            {timeGreeting}{displayName ? `, ${displayName}` : ""} · Akun Baru Aktif
          </span>
        </div>
        <h2 className="text-xl font-semibold tracking-tight text-white sm:text-3xl">
          Selamat datang di ONE MASTER AI{displayName ? `, ${displayName}` : ""}!
        </h2>
        <p className="mx-auto mt-2 max-w-2xl text-xs leading-relaxed text-gray-400 sm:text-sm">
          Akun Anda sudah aktif dan siap digunakan. Lakukan{" "}
          <span className="font-medium text-emerald-300">Top-up Paket</span>{" "}
          pertama dalam 6 jam setelah pendaftaran untuk mengaktifkan paket dan media penyimpanan pribadi Anda.
        </p>
      </div>

      <div className="rounded-2xl border border-gray-800 bg-neutral-950/90 p-3.5 sm:p-5">
        <div className="mb-2 flex flex-wrap items-center justify-between gap-2">
          <div className="flex items-center gap-2">
            <span className="inline-flex h-6 w-6 items-center justify-center rounded-lg border border-emerald-500/30 bg-emerald-950/30 text-xs text-emerald-300">
              ✦
            </span>
            <h3 className="text-xs font-semibold uppercase tracking-wider text-gray-200">
              Kelebihan ONE MASTER AI untuk Profesi Anda
            </h3>
          </div>
          <span className="rounded-full border border-emerald-500/30 bg-emerald-950/30 px-2.5 py-0.5 text-[11px] font-medium text-emerald-300">
            {info.label}
          </span>
        </div>
        <p className="mb-3 text-xs text-gray-400">{info.tagline}</p>
        <ul className="space-y-2 text-xs text-gray-300">
          {info.points.map((pt, idx) => (
            <li key={idx} className="flex items-start gap-2">
              <span className="mt-0.5 text-emerald-400">✓</span>
              <span className="leading-relaxed">{pt}</span>
            </li>
          ))}
        </ul>
      </div>

      <div className="grid grid-cols-1 gap-2.5 sm:grid-cols-3 sm:gap-3">
        <div className="flex flex-col justify-between rounded-2xl border border-emerald-500/30 bg-neutral-950/90 p-3.5">
          <div>
            <span className="rounded-md bg-emerald-500/15 px-2 py-0.5 text-[10px] font-semibold text-emerald-300">
              Langkah 1 · Utama
            </span>
            <h4 className="mt-1.5 text-xs font-semibold text-white">Top-up Paket & Storage</h4>
            <p className="mt-1 text-[11px] leading-relaxed text-gray-400">
              Pilih paket untuk mengaktifkan kuota harian, saldo token, dan media penyimpanan dokumen (75–200 MB).
            </p>
          </div>
          <Link
            href="/topup"
            className="mt-3 inline-flex items-center justify-center rounded-xl bg-emerald-400 px-3 py-1.5 text-xs font-semibold text-slate-950 transition hover:bg-emerald-300"
          >
            Top-up Sekarang →
          </Link>
        </div>

        <div className="flex flex-col justify-between rounded-2xl border border-gray-800 bg-neutral-950/90 p-3.5">
          <div>
            <span className="rounded-md bg-sky-500/15 px-2 py-0.5 text-[10px] font-semibold text-sky-300">
              Langkah 2
            </span>
            <h4 className="mt-1.5 text-xs font-semibold text-white">Integrasi Bot Telegram</h4>
            <p className="mt-1 text-[11px] leading-relaxed text-gray-400">
              Tautkan akun Anda dengan <span className="text-gray-200">@OMAI_user_Bot</span> untuk chat AI dan kelola file dari Telegram.
            </p>
          </div>
          <div className="mt-3 flex flex-wrap items-center gap-1.5">
            <Link
              href="/telegram"
              className="inline-flex flex-1 items-center justify-center rounded-xl border border-gray-700 bg-neutral-900 whitespace-nowrap px-2.5 py-1.5 text-xs font-medium text-gray-200 transition hover:border-gray-600 hover:text-white"
            >
              Hubungkan
            </Link>
            <a
              href="https://t.me/OMAI_user_Bot"
              target="_blank"
              rel="noopener noreferrer"
              className="inline-flex items-center justify-center rounded-xl border border-gray-800 bg-neutral-950 whitespace-nowrap px-2.5 py-1.5 text-xs font-medium text-sky-300 transition hover:bg-neutral-900"
            >
              Bot ↗
            </a>
          </div>
        </div>

        <div className="flex flex-col justify-between rounded-2xl border border-gray-800 bg-neutral-950/90 p-3.5">
          <div>
            <span className="rounded-md bg-purple-500/15 px-2 py-0.5 text-[10px] font-semibold text-purple-300">
              Langkah 3
            </span>
            <h4 className="mt-1.5 text-xs font-semibold text-white">Workspace & Otomasi</h4>
            <p className="mt-1 text-[11px] leading-relaxed text-gray-400">
              Gunakan perintah cepat (<span className="text-gray-200">/template</span>, <span className="text-gray-200">/daftar_file</span>) dan jadwalkan alur kerja otomatis.
            </p>
          </div>
          <div className="mt-3 flex flex-wrap items-center gap-1.5">
            <Link
              href="/automation"
              className="inline-flex flex-1 items-center justify-center rounded-xl border border-gray-700 bg-neutral-900 whitespace-nowrap px-2.5 py-1.5 text-xs font-medium text-gray-200 transition hover:border-gray-600 hover:text-white"
            >
              Otomasi
            </Link>
            <button
              type="button"
              onClick={onStartChat}
              className="inline-flex items-center justify-center rounded-xl border border-gray-800 bg-neutral-950 whitespace-nowrap px-2.5 py-1.5 text-xs font-medium text-gray-300 transition hover:bg-neutral-900 hover:text-white"
            >
              Mulai Chat
            </button>
          </div>
        </div>
      </div>
    </div>
  );
}
