"use client";
import { useCallback, useEffect, useState } from "react";
import { useRouter } from "next/navigation";
import { useAuth } from "@/app/auth-context";
import TelegramIcon from "@/app/telegram-icon";

const API_URL = process.env.NEXT_PUBLIC_API_URL || "";
type TgStatus = { bot_username: string | null; linked: boolean; telegram_username: string | null; linked_at: string | null };

export default function TelegramPage() {
  const { token, user, loading } = useAuth();
  const router = useRouter();
  const [status, setStatus] = useState<TgStatus | null>(null);
  const [linkUrl, setLinkUrl] = useState("");
  const [expAt, setExpAt] = useState("");
  const [busy, setBusy] = useState(false);
  const [copied, setCopied] = useState(false);
  const [msg, setMsg] = useState("");
  const [err, setErr] = useState("");

  const loadStatus = useCallback(async () => {
    if (!token) return;
    try {
      const r = await fetch(`${API_URL}/api/v1/telegram-central/status`, { headers: { Authorization: `Bearer ${token}` }, cache: "no-store" });
      const d = await r.json();
      if (!r.ok) throw new Error(d.detail || "Gagal memuat status");
      setStatus(d);
      if (d.linked) { setLinkUrl(""); setExpAt(""); }
      setErr("");
    } catch (e) { setErr(e instanceof Error ? e.message : "Gagal memuat status"); }
  }, [token]);

  useEffect(() => { if (!loading && !token) router.replace("/login"); }, [loading, token, router]);
  useEffect(() => { if (token) loadStatus(); }, [token, loadStatus]);
  useEffect(() => {
    if (!token || !linkUrl || status?.linked) return;
    const t = window.setInterval(loadStatus, 4000);
    return () => window.clearInterval(t);
  }, [token, linkUrl, status?.linked, loadStatus]);

  async function generateLink() {
    if (busy || !token) return;
    setBusy(true); setErr(""); setMsg(""); setCopied(false);
    try {
      const r = await fetch(`${API_URL}/api/v1/telegram-central/link-code`, { method: "POST", headers: { Authorization: `Bearer ${token}` } });
      const d = await r.json();
      if (!r.ok) throw new Error(d.detail || "Gagal membuat tautan");
      setLinkUrl(d.link);
      setExpAt(new Date(Date.now() + Number(d.expires_in_seconds || 900) * 1000).toLocaleTimeString("id-ID", { hour: "2-digit", minute: "2-digit" }));
    } catch (e) { setErr(e instanceof Error ? e.message : "Terjadi kesalahan"); }
    finally { setBusy(false); }
  }

  async function unlinkTelegram() {
    if (busy || !token || !window.confirm("Putuskan koneksi akun Telegram dari OM.AI? Riwayat chat dan file Anda tetap aman.")) return;
    setBusy(true); setErr(""); setMsg("");
    try {
      const r = await fetch(`${API_URL}/api/v1/telegram-central/unlink`, { method: "POST", headers: { Authorization: `Bearer ${token}` } });
      const d = await r.json();
      if (!r.ok) throw new Error(d.detail || "Gagal melepas akun");
      setLinkUrl(""); setExpAt(""); setMsg("Akun Telegram berhasil diputuskan.");
      await loadStatus();
    } catch (e) { setErr(e instanceof Error ? e.message : "Terjadi kesalahan"); }
    finally { setBusy(false); }
  }

  function copyText(val: string) {
    navigator.clipboard.writeText(val);
    setCopied(true);
    setTimeout(() => setCopied(false), 2000);
  }

  const startCmd = linkUrl.includes("?start=") ? `/start ${linkUrl.split("?start=")[1]}` : "";
  if (loading || !token || !user) return <main className="flex min-h-[100dvh] items-center justify-center bg-[#000000] text-sm text-neutral-500">Memuat…</main>;

  return (
    <main className="min-h-[100dvh] overflow-x-hidden bg-[#000000] px-4 py-8 text-neutral-100">
      <div className="mx-auto max-w-lg space-y-5">
        <div className="flex items-center justify-between">
          <a href="/" className="text-xs text-neutral-400 transition hover:text-white">← Kembali ke Chat</a>
          <span className="text-[11px] text-neutral-500">{user.email}</span>
        </div>
        <div className="rounded-2xl border border-neutral-800 bg-neutral-950 p-5">
          <div className="flex items-center justify-between gap-3">
            <div className="flex items-center gap-3">
              <TelegramIcon size={28} />
              <div>
                <h1 className="text-base font-bold text-white">Integrasi Telegram</h1>
                <p className="text-xs text-neutral-400">{status?.bot_username ? `@${status.bot_username}` : "Bot Pusat OM.AI"}</p>
              </div>
            </div>
            {status && <span className={`rounded-full border px-2.5 py-0.5 text-[11px] font-medium ${status.linked ? "border-emerald-800 bg-emerald-950/60 text-emerald-300" : "border-amber-800 bg-amber-950/60 text-amber-300"}`}>{status.linked ? "● Terhubung" : "● Belum Terhubung"}</span>}
          </div>
          {status?.linked ? (
            <div className="mt-4 space-y-3 border-t border-neutral-900 pt-4 text-xs">
              <div className="flex justify-between text-neutral-400"><span>Akun Telegram</span><span className="font-mono text-neutral-200">{status.telegram_username ? `@${status.telegram_username}` : "Aktif"}</span></div>
              {status.linked_at && <div className="flex justify-between text-neutral-400"><span>Terhubung sejak</span><span className="text-neutral-300">{new Date(status.linked_at).toLocaleString("id-ID", { dateStyle: "medium", timeStyle: "short" })}</span></div>}
              <button type="button" onClick={unlinkTelegram} disabled={busy} className="mt-2 w-full rounded-xl border border-red-900/70 bg-red-950/30 py-2.5 text-xs font-medium text-red-300 transition hover:bg-red-950/60 disabled:opacity-50">{busy ? "Memproses…" : "Putuskan Koneksi Telegram"}</button>
            </div>
          ) : (
            <div className="mt-4 space-y-4 border-t border-neutral-900 pt-4">
              {!linkUrl ? (
                <>
                  <p className="text-xs leading-relaxed text-neutral-400">Hubungkan akun Telegram Anda untuk berinteraksi dengan AI, mengelola file workspace, dan memantau kuota langsung dari aplikasi Telegram.</p>
                  <button type="button" onClick={generateLink} disabled={busy} className="w-full rounded-xl bg-white py-2.5 text-xs font-semibold text-black transition hover:bg-neutral-200 disabled:opacity-50">{busy ? "Menyiapkan Tautan…" : "Hubungkan Telegram Sekarang"}</button>
                </>
              ) : (
                <div className="space-y-3">
                  <a href={linkUrl} target="_blank" rel="noopener noreferrer" className="flex w-full items-center justify-center gap-2 rounded-xl bg-blue-600 py-2.5 text-xs font-semibold text-white transition hover:bg-blue-500"><TelegramIcon size={16} /> Buka Telegram & Tekan Start</a>
                  <div className="flex gap-2">
                    <button type="button" onClick={() => copyText(linkUrl)} className="flex-1 rounded-xl border border-neutral-800 bg-neutral-900 py-2 text-xs text-neutral-200 transition hover:bg-neutral-800">{copied ? "✓ Tautan Disalin" : "Salin Tautan"}</button>
                    <button type="button" onClick={generateLink} disabled={busy} className="rounded-xl border border-neutral-800 bg-neutral-900 px-3 py-2 text-xs text-neutral-400 transition hover:text-white">↻ Baru</button>
                  </div>
                  {startCmd && <div className="rounded-xl border border-neutral-900 bg-black p-3"><p className="text-[11px] text-neutral-500">Atau kirim perintah berikut ke bot secara manual:</p><div className="mt-1.5 flex items-center justify-between gap-2"><code className="truncate font-mono text-xs text-emerald-400">{startCmd}</code><button type="button" onClick={() => copyText(startCmd)} className="shrink-0 text-[11px] text-neutral-400 hover:text-white">Salin</button></div></div>}
                  <p className="text-center text-[11px] text-neutral-500">Berlaku hingga pukul <span className="text-neutral-300">{expAt}</span> · Status diperbarui otomatis</p>
                </div>
              )}
            </div>
          )}
        </div>
        {msg && <p className="rounded-xl border border-emerald-900/60 bg-emerald-950/30 p-3 text-center text-xs text-emerald-300">{msg}</p>}
        {err && <p className="rounded-xl border border-red-900/60 bg-red-950/30 p-3 text-center text-xs text-red-300">{err}</p>}
      </div>
    </main>
  );
}
