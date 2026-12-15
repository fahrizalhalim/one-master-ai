"use client";

import { useState } from "react";
import { useRouter } from "next/navigation";
import { useAuth } from "@/app/auth-context";

const PROFESSION_OPTIONS = [
  "Guru", "Dosen", "Mahasiswa", "Pelajar", "Peneliti",
  "Instruktur", "Kepala Sekolah", "Tenaga Kependidikan",
  "Software Developer", "Web Developer", "Mobile Developer",
  "AI Engineer", "AI Specialist", "Data Analyst", "Data Scientist",
  "Machine Learning Engineer", "Cybersecurity Specialist",
  "IT Support", "System Administrator", "UI/UX Designer",
  "Digital Transformation Specialist", "Cloud Engineer",
  "Pengusaha", "Pemilik UMKM", "Manajer", "Direktur",
  "Konsultan Bisnis", "Business Analyst", "Project Manager",
  "Staf Administrasi", "Sekretaris", "Akuntan", "Auditor",
  "Analis Keuangan", "HRD", "Marketing Specialist",
  "Digital Marketer", "Sales Executive", "Dokter", "Dokter Gigi",
  "Perawat", "Bidan", "Apoteker", "Tenaga Kesehatan",
  "Psikolog", "Content Creator", "Penulis", "Editor", "Jurnalis",
  "Desainer Grafis", "Fotografer", "Videografer", "Arsitek",
  "Insinyur", "Teknisi", "Kontraktor", "Quality Control",
  "Operator Produksi", "ASN", "TNI", "Polri", "Advokat",
  "Notaris", "Pekerja Sosial", "Petani", "Peternak", "Nelayan",
  "Ahli Lingkungan", "Praktisi Energi Terbarukan", "Freelancer",
  "Ibu Rumah Tangga", "Pensiunan", "Belum Bekerja", "Lainnya",
];

export default function LoginPage() {
  const { login, register } = useAuth();
  const router = useRouter();

  const [mode, setMode] = useState<"login" | "register">("login");
  const [identifier, setIdentifier] = useState("");
  const [email, setEmail] = useState("");
  const [phone, setPhone] = useState("");
  const [password, setPassword] = useState("");
  const [fullName, setFullName] = useState("");
  const [profession, setProfession] = useState("");
  const [organization, setOrganization] = useState("");
  const [showPassword, setShowPassword] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  function switchMode(nextMode: "login" | "register") {
    setMode(nextMode);
    setError(null);
    setNotice(null);
  }

  async function submit(e: React.FormEvent) {
    e.preventDefault();
    setError(null);
    setNotice(null);
    setBusy(true);

    try {
      const err =
        mode === "login"
          ? await login(identifier, password)
          : await register({
              email,
              password,
              full_name: fullName,
              profession: profession || "umum",
              organization,
              phone: phone.trim() || undefined,
            });

      if (err) {
        setError(err);
        return;
      }

      router.replace("/");
    } catch {
      setError(
        mode === "login"
          ? "Email / No. HP atau password tidak valid."
          : "Tidak dapat terhubung ke server."
      );
    } finally {
      setBusy(false);
    }
  }

  function showForgotPasswordNotice() {
    setNotice(
      "Untuk mengatur ulang password, silakan hubungi administrator ONE MASTER AI."
    );
  }

  return (
    <main className="relative flex min-h-[100dvh] flex-col items-center justify-center overflow-x-hidden bg-black px-4 py-8 text-gray-100">
      <div
        aria-hidden="true"
        className="pointer-events-none absolute top-1/2 left-1/2 h-[420px] w-[420px] -translate-x-1/2 -translate-y-1/2 rounded-full bg-[radial-gradient(circle,rgba(16,185,129,0.10)_0%,rgba(6,182,212,0.06)_45%,transparent_72%)] blur-2xl"
      />

      <section style={{ width: "100%", maxWidth: "430px" }} className="relative z-10 mx-auto w-full max-w-[430px] rounded-2xl border border-gray-800/90 bg-neutral-950/95 px-6 pt-6 pb-6 shadow-[0_24px_60px_rgba(0,0,0,0.85)] sm:px-8 sm:pt-7 sm:pb-7">
        {/* Logo dengan pendar lembut menyatu */}
        <div className="relative mx-auto mb-5 flex h-24 w-full max-w-[300px] items-center justify-center sm:h-28">
          <div
            aria-hidden="true"
            className="pointer-events-none absolute inset-x-4 inset-y-2 rounded-full bg-[radial-gradient(ellipse_at_center,rgba(34,211,238,0.16)_0%,rgba(16,185,129,0.10)_50%,transparent_75%)] blur-xl"
          />
          <img
            src="/qris/AIku.jpg"
            alt="Logo ONE MASTER AI"
            className="relative z-10 h-full w-full object-contain mix-blend-lighten"
          />
        </div>

        {/* Capsule Tab Switcher: Masuk | Daftar */}
        <div
          role="tablist"
          aria-label="Pilih mode akses"
          className="mb-5 grid grid-cols-2 rounded-xl border border-gray-800 bg-black/80 p-1"
        >
          <button
            type="button"
            role="tab"
            aria-selected={mode === "login"}
            onClick={() => switchMode("login")}
            className={`flex min-h-10 items-center justify-center gap-2 rounded-lg text-sm font-medium transition-all ${
              mode === "login"
                ? "border border-gray-700/80 bg-neutral-900 text-white shadow-sm"
                : "text-gray-400 hover:text-gray-200"
            }`}
          >
            <span>Masuk</span>
            {mode === "login" && (
              <span className="h-1.5 w-1.5 rounded-full bg-emerald-400 shadow-[0_0_8px_rgba(52,211,153,0.85)]" />
            )}
          </button>

          <button
            type="button"
            role="tab"
            aria-selected={mode === "register"}
            onClick={() => switchMode("register")}
            className={`flex min-h-10 items-center justify-center gap-2 rounded-lg text-sm font-medium transition-all ${
              mode === "register"
                ? "border border-gray-700/80 bg-neutral-900 text-white shadow-sm"
                : "text-gray-400 hover:text-gray-200"
            }`}
          >
            <span>Daftar</span>
            {mode === "register" && (
              <span className="h-1.5 w-1.5 rounded-full bg-emerald-400 shadow-[0_0_8px_rgba(52,211,153,0.85)]" />
            )}
          </button>
        </div>

        <form onSubmit={submit} className="space-y-3.5">
          {mode === "register" && (
            <>
              <Field
                label="Nama Lengkap"
                value={fullName}
                onChange={setFullName}
                placeholder="Nama lengkap Anda"
                required
              />

              <label className="block">
                <span className="mb-1.5 block text-xs font-medium text-gray-300">
                  Profesi
                </span>
                <input
                  type="text"
                  list="profession-options"
                  value={profession}
                  onChange={(e) => setProfession(e.target.value)}
                  placeholder="Pilih atau ketik profesi"
                  autoComplete="off"
                  className="w-full rounded-xl border border-gray-800 bg-black/80 px-3.5 py-2.5 text-base text-white outline-none transition placeholder:text-gray-600 sm:text-sm focus:border-emerald-500/60 focus:ring-1 focus:ring-emerald-500/30"
                />
                <datalist id="profession-options">
                  {PROFESSION_OPTIONS.map((item) => (
                    <option key={item} value={item} />
                  ))}
                </datalist>
              </label>

              <Field
                label="Organisasi"
                value={organization}
                onChange={setOrganization}
                placeholder="Nama instansi/perusahaan (opsional)"
              />

              <Field
                label="No. HP (opsional)"
                type="tel"
                value={phone}
                onChange={setPhone}
                placeholder="08xxxxxxxxxx (bisa dipakai saat login)"
              />
            </>
          )}

          {mode === "login" ? (
            <Field
              label="Email / No. HP"
              type="text"
              value={identifier}
              onChange={setIdentifier}
              placeholder="nama@gmail.com / 08xxxxxxxxxx"
              required
            />
          ) : (
            <div>
              <Field
                label="Email"
                type="email"
                value={email}
                onChange={setEmail}
                placeholder="nama@gmail.com"
                required
              />
              <p className="mt-1 text-[11px] text-gray-400">
                Disarankan menggunakan <span className="font-medium text-emerald-300">Gmail</span> (opsional).
              </p>
            </div>
          )}

          <label className="block">
            <span className="mb-1.5 block text-xs font-medium text-gray-300">
              Password
            </span>

            <div className="relative">
              <input
                type={showPassword ? "text" : "password"}
                value={password}
                onChange={(e) => setPassword(e.target.value)}
                placeholder={
                  mode === "register"
                    ? "Minimal 12 karakter"
                    : "Masukkan password"
                }
                required
                className="w-full rounded-xl border border-gray-800 bg-black/80 px-3.5 py-2.5 pr-11 text-base text-white outline-none transition placeholder:text-gray-600 sm:text-sm focus:border-emerald-500/60 focus:ring-1 focus:ring-emerald-500/30"
              />

              <button
                type="button"
                onClick={() => setShowPassword((value) => !value)}
                aria-label={showPassword ? "Sembunyikan password" : "Tampilkan password"}
                className="absolute inset-y-0 right-0 flex items-center px-3.5 text-gray-400 transition hover:text-emerald-300"
              >
                {showPassword ? (
                  <svg viewBox="0 0 24 24" className="h-4 w-4" fill="none" stroke="currentColor" strokeWidth="1.8">
                    <path d="M3 3l18 18M10.6 10.6a2 2 0 002.8 2.8" />
                    <path d="M9.9 5.2A10.8 10.8 0 0112 5c5 0 8.5 4.5 9 7-.2 1-1 2.3-2.2 3.5M6.2 6.2C3.8 7.8 2.2 10.2 2 12c.5 2.5 4 7 10 7 1.1 0 2.1-.2 3-.5" />
                  </svg>
                ) : (
                  <svg viewBox="0 0 24 24" className="h-4 w-4" fill="none" stroke="currentColor" strokeWidth="1.8">
                    <path d="M2 12s3.5-7 10-7 10 7 10 7-3.5 7-10 7S2 12 2 12z" />
                    <circle cx="12" cy="12" r="3" />
                  </svg>
                )}
              </button>
            </div>
          </label>

          {mode === "login" && (
            <div className="flex justify-end pt-0.5">
              <button
                type="button"
                onClick={showForgotPasswordNotice}
                className="text-xs text-gray-400 transition hover:text-emerald-300"
              >
                Lupa password?
              </button>
            </div>
          )}

          {error && (
            <p
              role="alert"
              className="rounded-xl border border-red-900/80 bg-red-950/40 px-3.5 py-2 text-xs leading-relaxed text-red-300"
            >
              {error}
            </p>
          )}

          {notice && (
            <p
              role="status"
              className="rounded-xl border border-gray-800 bg-neutral-900/90 px-3.5 py-2 text-xs leading-relaxed text-gray-300"
            >
              {notice}
            </p>
          )}

          <button
            type="submit"
            disabled={busy}
            className="mt-1 min-h-11 w-full rounded-xl bg-emerald-400 py-2.5 text-sm font-semibold text-slate-950 shadow-[0_0_20px_rgba(52,211,153,0.22)] transition hover:bg-emerald-300 disabled:cursor-not-allowed disabled:opacity-50"
          >
            {busy
              ? "Memproses..."
              : mode === "login"
                ? "Masuk"
                : "Buat Akun & Masuk"}
          </button>
        </form>

        <p className="mt-5 text-center text-xs leading-relaxed text-gray-500">
          {mode === "login"
            ? "Satu asisten AI untuk berbagai kebutuhan Anda."
            : "Akun baru langsung aktif tanpa menunggu persetujuan admin."}
        </p>
      </section>

      <footer className="relative z-10 mt-6 px-3 text-center text-[11px] leading-relaxed text-gray-500">
        Developed by: GMHTech | Fahrizal Halim | 2026
      </footer>
    </main>
  );
}

function Field({
  label,
  value,
  onChange,
  placeholder,
  type = "text",
  required = false,
}: {
  label: string;
  value: string;
  onChange: (value: string) => void;
  placeholder?: string;
  type?: string;
  required?: boolean;
}) {
  return (
    <label className="block">
      <span className="mb-1.5 block text-xs font-medium text-gray-300">{label}</span>
      <input
        type={type}
        value={value}
        required={required}
        onChange={(e) => onChange(e.target.value)}
        placeholder={placeholder}
        className="w-full rounded-xl border border-gray-800 bg-black/80 px-3.5 py-2.5 text-base text-white outline-none transition placeholder:text-gray-600 sm:text-sm focus:border-emerald-500/60 focus:ring-1 focus:ring-emerald-500/30"
      />
    </label>
  );
}
