"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import { useRouter } from "next/navigation";
import Link from "next/link";
import { useAuth } from "@/app/auth-context";
import { NewUserOnboarding } from "@/app/new-user-onboarding";
import UploadButton, { VoiceRecordButton, type AttachedFile } from "@/app/upload-button";
import ChatMarkdown from "@/app/chat-markdown";
import { useConversations } from "@/app/use-conversations";
import TelegramIcon from "@/app/telegram-icon";
import { ChatActionButtons, SLASH_SUGGESTIONS, TEMPLATE_PRESETS, type ChatAction } from "@/app/chat-telegram-actions";
import { RagPersonaSidebarPanel, TelegramSyncBadge } from "@/app/phase-workspace-panels";

const API_URL = process.env.NEXT_PUBLIC_API_URL || "";

type Message = { role: "user" | "assistant"; content: string; skill?: string; actions?: ChatAction[] };

const PACKAGE_DISPLAY: Record<string, { icon: string; name: string }> = {
  starter: { icon: "🎓", name: "Starter" },
  regular: { icon: "⚡", name: "Reguler" },
  professional: { icon: "🏆", name: "Profesional" },
  business: { icon: "👑", name: "Bisnis" },

  // Alias kode paket lama di database.
  basic: { icon: "🎓", name: "Starter" },
  pro: { icon: "⚡", name: "Reguler" },
  premium: { icon: "🏆", name: "Profesional" },
};

function PackageStatus({ user }: { user: {
  role?: string;
  package_code?: string | null;
  package_name?: string | null;
  package_days_remaining?: number | null;
  package_is_default?: boolean;
} }) {
  if (user.role === "admin") {
    return (
      <p className="shrink-0 text-xs font-bold tracking-wider text-gray-300">
        ADMIN
      </p>
    );
  }

  if (!user.package_code || !user.package_name || user.package_is_default !== false) {
    return null;
  }

  const info = PACKAGE_DISPLAY[user.package_code] || PACKAGE_DISPLAY.starter;
  const name = user.package_name || info.name;

  const detail = `${user.package_days_remaining ?? 1} hari tersisa`;

  return (
    <div className="flex min-w-0 items-center gap-1.5" title={`Paket ${name} (${detail})`}>
      <span className="inline-block shrink-0 text-base leading-none">{info.icon}</span>
      <span className="truncate text-xs font-semibold text-white">Paket {name}</span>
      <span className="shrink-0 text-xs font-medium text-emerald-400">({detail})</span>
    </div>
  );
}


type StorageInfo = {
  status: string;
  eligible: boolean;
  package_code: string | null;
  used_bytes: number;
  used_mb: number;
  quota_bytes: number | null;
  quota_mb: number | null;
  remaining_mb: number | null;
  upload_allowed: boolean;
  purge_due: boolean;
};

function StoragePanel({ token }: { token: string }) {
  const [storage, setStorage] = useState<StorageInfo | null>(null);
  const [loading, setLoading] = useState(true);

  const refresh = useCallback(async () => {
    try {
      const res = await fetch(`${API_URL}/api/v1/files/storage`, {
        headers: { Authorization: `Bearer ${token}` },
        cache: "no-store",
      });
      if (!res.ok) throw new Error("Storage tidak tersedia");
      setStorage(await res.json());
    } catch {
      setStorage(null);
    } finally {
      setLoading(false);
    }
  }, [token]);

  useEffect(() => {
    refresh();
    const handler = () => refresh();
    window.addEventListener("oma-storage-updated", handler);
    return () => window.removeEventListener("oma-storage-updated", handler);
  }, [refresh]);

  const usedPercent =
    storage?.quota_bytes && storage.quota_bytes > 0
      ? Math.min(100, (storage.used_bytes / storage.quota_bytes) * 100)
      : 0;

  const packageNames: Record<string, string> = {
    starter: "Starter",
    regular: "Reguler",
    professional: "Profesional",
    business: "Bisnis",
    basic: "Starter",
    pro: "Reguler",
    premium: "Profesional",
  };

  const statusLabels: Record<string, string> = {
    active: "Paket aktif",
    grace: "Masa tenggang 7 hari",
    upload_locked: "Upload dikunci",
    purge_due: "Masa penyimpanan berakhir",
    exempt: "Dikecualikan dari batas storage baru",
    not_eligible: "Belum dikenai kuota paket baru",
    subscription_unavailable: "Status paket perlu diperiksa",
  };

  if (loading || !storage || storage.status === "no_topup" || storage.status === "not_eligible") {
    return null;
  }

  return (
    <div className="rounded-2xl border border-gray-800 bg-neutral-950/60 p-3">
      <div className="mb-2 flex items-center justify-between gap-2">
        <p className="text-xs font-semibold text-gray-300">
          Penyimpanan Dokumen
        </p>
        <span className="text-xs text-gray-400">Storage</span>
      </div>

      {loading ? (
        <p className="text-xs text-gray-500">Memuat informasi penyimpanan…</p>
      ) : !storage ? (
        <p className="text-xs text-gray-500">
          Informasi storage belum tersedia.
        </p>
      ) : (
        <>
          <div className="flex items-center justify-between gap-2 text-xs">
            <span className="text-gray-400">Terpakai</span>
            <span className="font-medium text-gray-200">
              {storage.used_bytes >= 1_000_000
                ? `${(storage.used_bytes / 1_000_000).toFixed(2)} MB`
                : storage.used_bytes >= 1_000
                ? `${(storage.used_bytes / 1_000).toFixed(1)} KB`
                : storage.used_bytes > 0
                ? `${storage.used_bytes} B`
                : "0.00 MB"}
              {storage.quota_mb !== null
                ? ` / ${storage.quota_mb} MB`
                : " · Tanpa batas baru"}
            </span>
          </div>

          {storage.quota_bytes !== null ? (
            <>
              <div className="mt-1.5 h-1 overflow-hidden rounded-full bg-gray-800">
                <div
                  className="h-full rounded-full bg-emerald-500 transition-all"
                  style={{ width: `${usedPercent}%` }}
                />
              </div>
              <div className="mt-2 flex justify-between gap-2 text-xs">
                <span className="text-gray-400">Sisa storage</span>
                <span className="text-emerald-300">
                  {Math.max(0, storage.remaining_mb ?? 0).toFixed(2)} MB
                </span>
              </div>
              {storage.package_code && (
                <p className="mt-1 text-xs text-gray-500">
                  Paket {packageNames[storage.package_code] || storage.package_code}
                </p>
              )}
            </>
          ) : (
            <p className="mt-1 text-xs text-gray-400">
              Tidak ada batas storage paket baru yang diterapkan.
            </p>
          )}

          <p
            className={`mt-2 border-t border-gray-800 pt-2 text-xs ${
              storage.upload_allowed ? "text-emerald-400" : "text-amber-400"
            }`}
          >
            {statusLabels[storage.status] || storage.status}
          </p>

          {!storage.upload_allowed && (
            <p className="mt-1 text-xs text-gray-500">
              File lama tetap dapat diakses dan diunduh.
            </p>
          )}
        </>
      )}
    </div>
  );
}

export default function Home() {
  const { token, user, loading, logout } = useAuth();
  const router = useRouter();

  const {
    conversations,
    activeId,
    refresh,
    loadConversation,
    newConversation,
    deleteConversation,
  } = useConversations(token);

  const [showPasswordModal, setShowPasswordModal] = useState(false);
  const [pwCurrent, setPwCurrent] = useState("");
  const [pwNew, setPwNew] = useState("");
  const [pwConfirm, setPwConfirm] = useState("");
  const [pwShow, setPwShow] = useState(false);
  const [pwBusy, setPwBusy] = useState(false);
  const [pwError, setPwError] = useState<string | null>(null);
  const [pwSuccess, setPwSuccess] = useState<string | null>(null);
  const [showAllSlash, setShowAllSlash] = useState(false);

  async function handleChangePassword(e: React.FormEvent) {
    e.preventDefault();
    setPwError(null);
    setPwSuccess(null);
    if (!pwCurrent || !pwNew || !pwConfirm) {
      setPwError("Semua kolom password wajib diisi.");
      return;
    }
    if (pwNew.length < 8) {
      setPwError("Password baru minimal 8 karakter.");
      return;
    }
    if (pwNew !== pwConfirm) {
      setPwError("Konfirmasi password baru tidak cocok.");
      return;
    }
    setPwBusy(true);
    try {
      const res = await fetch(`${API_URL}/api/v1/auth/change-password`, {
        method: "POST",
        headers: {
          "Content-Type": "application/json",
          Authorization: `Bearer ${token}`,
        },
        body: JSON.stringify({
          current_password: pwCurrent,
          new_password: pwNew,
        }),
      });
      const data = await res.json().catch(() => ({}));
      if (!res.ok) {
        setPwError(data?.detail || "Gagal mengubah password.");
        return;
      }
      setPwSuccess(data?.message || "Password berhasil diperbarui.");
      setPwCurrent("");
      setPwNew("");
      setPwConfirm("");
      setTimeout(() => {
        setShowPasswordModal(false);
        setPwSuccess(null);
      }, 1200);
    } catch {
      setPwError("Terjadi kesalahan jaringan. Coba lagi.");
    } finally {
      setPwBusy(false);
    }
  }

  const [messages, setMessages] = useState<Message[]>([]);
  const [input, setInput] = useState("");
  const [templateId, setTemplateId] = useState("");
  const [busy, setBusy] = useState(false);
  const [sidebarOpen, setSidebarOpen] = useState(false);
  const [sidebarCollapsed, setSidebarCollapsed] = useState(false);
  const [attached, setAttached] = useState<AttachedFile | null>(null);
  const [quota, setQuota] = useState<{
    unlimited: boolean;
    daily_used: number;
    daily_limit: number | null;
    daily_remaining: number | null;
    topup_balance: number | null;
  } | null>(null);
  const bottomRef = useRef<HTMLDivElement>(null);
  const chatInputRef = useRef<HTMLTextAreaElement>(null);

  // Pastikan sidebar tertutup setelah login atau pergantian akun.
  useEffect(() => {
    setSidebarOpen(false);
    setSidebarCollapsed(true);
  }, [token]);


  // Jangan tampilkan pesan dari akun sebelumnya saat sesi berubah.
  useEffect(() => {
    setMessages([]);
    setInput("");
    setAttached(null);
    setQuota(null);
    setBusy(false);
  }, [token]);


  // Muat statistik pemakaian dan saldo token
  const loadQuota = useCallback(async () => {
    if (!token) return;
    try {
      const res = await fetch(`${API_URL}/api/v1/quota`, {
        headers: { Authorization: `Bearer ${token}` },
      });
      if (res.ok) setQuota(await res.json());
    } catch {
      /* kuota bersifat opsional */
    }
  }, [token]);

  useEffect(() => {
    if (token) loadQuota();
  }, [token, loadQuota]);


  // Guard: belum login -> ke /login
  useEffect(() => {
    if (!loading && !token) router.replace("/login");
  }, [loading, token, router]);

  // Auto-scroll ke bawah saat pesan baru
  useEffect(() => {
    bottomRef.current?.scrollIntoView({ behavior: "smooth" });
  }, [messages, busy]);

  async function pickConversation(id: string) {
    const msgs = await loadConversation(id);
    if (msgs) {
      setMessages(
        msgs.map((m) => ({
          role: m.role as "user" | "assistant",
          content: m.content,
          skill: m.skill || undefined,
        }))
      );
      setSidebarOpen(false);
    }
  }

  function closeSidebar() {
    setSidebarOpen(false);
    setSidebarCollapsed(true);
  }

  function startNew() {
    newConversation();
    setMessages([]);
    setInput("");
    setAttached(null);
    closeSidebar();

    requestAnimationFrame(() => {
      chatInputRef.current?.focus();
    });
  }

  async function removeConversation(id: string) {
    await deleteConversation(id);
    setMessages([]);
  }

  async function send(overrideText?: string) {
    const text = (typeof overrideText === "string" ? overrideText : input).trim();
    if ((!text && !attached) || busy || !token) return;

    const displayText = attached
      ? `📎 ${attached.filename}\n${text || (/\.(jpg|jpeg|png)$/i.test(attached.filename) ? "Analisis gambar ini." : /\.(mp3|wav|m4a|ogg|webm|flac)$/i.test(attached.filename) ? "Review, rapikan transkrip, dan tanggapi poin penting dari rekaman audio ini." : "Analisis dokumen ini.")}`
      : text;
    setMessages((m) => [...m, { role: "user", content: displayText }]);
    setInput("");
    const fileId = attached?.id;
    setAttached(null);
    setBusy(true);

    try {
      const res = await fetch(`${API_URL}/api/v1/chat`, {
        method: "POST",
        headers: {
          "Content-Type": "application/json",
          Authorization: `Bearer ${token}`,
        },
        body: JSON.stringify({
          message: text || (attached && /\.(jpg|jpeg|png)$/i.test(attached.filename) ? "Analisis gambar ini." : "Analisis dokumen ini."),
          conversation_id: activeId,
          file_id: fileId,
          model_id: "default",
            template_id: templateId || undefined,
        }),
      });
      const rawBody = await res.text();
      let data: Record<string, any> = {};
      try {
        data = rawBody ? JSON.parse(rawBody) : {};
      } catch {
        if (!res.ok) {
          throw new Error(`Server mengalami kendala sementara (HTTP ${res.status}). Silakan coba kembali.`);
        }
        throw new Error("Respons server tidak valid.");
      }
      if (!res.ok) throw new Error(data.detail || "Gagal memproses");
      setMessages((m) => [
        ...m,
        { role: "assistant", content: data.answer, skill: data.skill, actions: data.actions },
      ]);
      window.dispatchEvent(new Event("oma-storage-updated"));
      // Percakapan baru mungkin saja terbuat — refresh sidebar
      refresh();
      loadQuota();
    } catch (err) {
      const errorMessage =
        err instanceof Error ? err.message : "tidak diketahui";

      const tokenExhausted =
        /kuota paket harian tidak mencukupi|saldo top.?up tidak cukup|saldo top.?up tidak mencukupi|token tidak mencukupi/i.test(errorMessage);

      if (user?.role !== "admin" && tokenExhausted) {
        router.push("/topup");
        return;
      }

      setMessages((m) => [
        ...m,
        {
          role: "assistant",
          content: `❤️ Mohon maaf : ${errorMessage}.`,
        },
      ]);
    } finally {
      setBusy(false);

      requestAnimationFrame(() => {
        chatInputRef.current?.focus();
      });
    }
  }

  if (loading || !token || !user) {
    return (
      <main className="flex min-h-screen items-center justify-center bg-black text-gray-400">
        Memuat…
      </main>
    );
  }

  const composerBox = (
    <form onSubmit={(e) => { e.preventDefault(); void send(); }} className="w-full">
      <div className="mx-auto w-full max-w-3xl rounded-[26px] border border-gray-800 bg-neutral-950 px-4 py-3.5 transition-colors focus-within:border-gray-700">
        {attached && (
          <div className="mb-2.5 flex items-center justify-between rounded-xl border border-gray-800 bg-black px-3 py-1.5 text-xs text-gray-300">
            <span className="truncate">📎 {attached.filename}</span>
            <button type="button" onClick={() => setAttached(null)} className="ml-2 text-gray-500 hover:text-gray-200">✕</button>
          </div>
        )}
        <textarea
          ref={chatInputRef}
          rows={messages.length === 0 ? 2 : 1}
          value={input}
          onChange={(e) => {
            setInput(e.target.value);
            e.target.style.height = "auto";
            e.target.style.height = `${Math.min(e.target.scrollHeight, 160)}px`;
          }}
          onKeyDown={(e) => { if (e.key === "Enter" && !e.shiftKey) { e.preventDefault(); void send(); } }}
          placeholder="Minta ONE MASTER AI atau ketik perintah (mis. /daftar_file)..."
          disabled={busy}
          className="w-full resize-none bg-transparent px-1 text-sm leading-relaxed text-white placeholder-gray-400 outline-none sm:text-[15px]"
        />
        <div className="mt-2.5 flex items-center justify-between gap-2">
          <div className="flex flex-wrap items-center gap-1.5 [&_button]:!h-9 [&_button]:!rounded-full [&_button]:!border-gray-800 [&_button]:!bg-neutral-900/80 [&_button]:!px-3 [&_button]:!text-xs [&_button:hover]:!border-gray-700 [&_button:hover]:!bg-neutral-800">
            <UploadButton token={token} attached={attached} onAttached={(f) => setAttached(f)} onClear={() => setAttached(null)} />
            <div className="relative inline-flex items-center">
              <select value={templateId} onChange={(e) => setTemplateId(e.target.value)} aria-label="Template" className="h-9 cursor-pointer appearance-none rounded-full border border-transparent bg-transparent pl-3 pr-7 text-xs font-medium text-gray-300 outline-none transition-colors hover:border-gray-800 hover:bg-neutral-900 hover:text-white">
                <option value="" className="bg-neutral-950 text-gray-200">Template Default</option>
                {TEMPLATE_PRESETS.map((tpl) => (<option key={tpl.id} value={tpl.id} className="bg-neutral-950 text-gray-200">{tpl.label}</option>))}
              </select>
              <span className="pointer-events-none absolute right-2.5 text-[10px] text-gray-400">▾</span>
            </div>
          </div>
          <div className="flex shrink-0 items-center gap-1.5">
            <div className="[&_button]:!h-9 [&_button]:!rounded-full [&_button]:!border-gray-800 [&_button]:!bg-neutral-900/80 [&_button]:!px-3 [&_button]:!text-xs [&_button:hover]:!border-gray-700 [&_button:hover]:!bg-neutral-800">
              <VoiceRecordButton token={token} attached={attached} onAttached={(f) => setAttached(f)} disabled={busy} />
            </div>
            <button type="submit" title="Kirim" aria-label="Kirim" disabled={busy || (!input.trim() && !attached)} className="grid h-9 w-9 shrink-0 place-items-center rounded-full bg-white text-sm font-bold text-black transition-colors hover:bg-gray-200 disabled:cursor-not-allowed disabled:bg-neutral-800 disabled:text-gray-500">↑</button>
          </div>
        </div>
      </div>
    </form>
  );

  const hour = new Date().getHours();
  const timeGreeting =
    hour < 11 ? "Selamat pagi" : hour < 15 ? "Selamat siang" : hour < 18 ? "Selamat sore" : "Selamat malam";
  const displayName = (user.full_name || user.email?.split("@")[0] || "").trim();
  const activeTpl = templateId ? TEMPLATE_PRESETS.find((t) => t.id === templateId) : null;

  const heroContext = attached
    ? {
        badge: `📎 ${attached.filename}`,
        title: "Siap mengolah file Anda",
        subtitle: "Pilih aksi cepat di bawah atau tulis instruksi analisis yang Anda inginkan.",
      }
    : activeTpl
    ? {
        badge: activeTpl.label,
        title: "Siap menyusun dokumen terstruktur",
        subtitle: "Tuliskan topik, kerangka, atau detail isi dokumen yang ingin dibuat.",
      }
    : user.role === "admin"
    ? {
        badge: `${timeGreeting}${displayName ? `, ${displayName}` : ""}`,
        title: "Apa yang ingin kita rancang hari ini?",
        subtitle: "Mulai diskusi, kelola otomatisasi sistem, atau olah dokumen workspace Anda.",
      }
    : conversations.length === 0
    ? {
        badge: `${timeGreeting}${displayName ? `, ${displayName}` : ""}`,
        title: "Ide apa yang ingin kita wujudkan hari ini?",
        subtitle: "Tanyakan apa saja, lampirkan file untuk dianalisis, atau buat dokumen siap pakai.",
      }
    : {
        badge: `${timeGreeting}${displayName ? `, ${displayName}` : ""}`,
        title: "Apa fokus kita hari ini?",
        subtitle: "Lanjutkan riset, susun dokumen otomatis, atau eksplorasi file di workspace Anda.",
      };

  const isNewUnpaidUser = user.role !== "admin" && quota !== null && !user.has_topup && user.package_is_default !== false && (quota.topup_balance ?? 0) <= 0;

  const fileQuickPrompts = [
    { label: "✨ Ringkas poin utama", prompt: "Ringkas poin-poin utama dari file ini secara sistematis." },
    { label: "📊 Ekstrak data penting", prompt: "Ekstrak data, angka, dan temuan penting dari file ini dalam bentuk tabel." },
    { label: "📝 Review & perbaiki", prompt: "Tinjau isi file ini dan berikan saran perbaikan yang terstruktur." },
  ];

  return (
    <main className="flex h-[100dvh] min-h-0 overflow-hidden overscroll-none bg-black text-gray-100">
      {/* Sidebar riwayat */}
      {/* Sidebar riwayat */}
      {/* Sidebar riwayat */}
            <aside className={`fixed inset-y-0 left-0 z-20 w-72 shrink-0 transform border-r border-gray-800/90 bg-black transition-all duration-300 md:static md:translate-x-0 ${sidebarOpen ? "translate-x-0" : "-translate-x-full"} ${sidebarCollapsed ? "md:-ml-72" : "md:ml-0"}`}>
        <div className="flex h-full flex-col">
          <div className="space-y-2.5 border-b border-gray-800/80 p-3.5">
            <div className="flex items-center gap-2">
              <button type="button" onClick={startNew} className="flex h-9 flex-1 items-center justify-center gap-1.5 rounded-full border border-gray-700 bg-neutral-950 px-3.5 text-xs font-semibold text-white transition-colors hover:border-gray-600 hover:bg-neutral-900">
                <span>+</span><span>Percakapan Baru</span>
              </button>
              <button type="button" onClick={closeSidebar} title="Tutup sidebar" className="grid h-9 w-9 shrink-0 place-items-center rounded-full border border-gray-800 bg-neutral-950 text-xs text-gray-400 transition-colors hover:border-gray-700 hover:bg-neutral-900 hover:text-white">✕</button>
            </div>
            <div className="flex flex-col gap-1.5 rounded-2xl border border-gray-800/80 bg-neutral-950/70 p-2">
              <TelegramSyncBadge token={token} activeConversationId={activeId} />
              <RagPersonaSidebarPanel token={token} />
            </div>
          </div>
          <div className="flex-1 space-y-3 overflow-y-auto p-3 [&::-webkit-scrollbar]:w-1.5 [&::-webkit-scrollbar-track]:bg-transparent [&::-webkit-scrollbar-thumb]:rounded-full [&::-webkit-scrollbar-thumb]:bg-gray-800">
            <div className="space-y-1">
              <p className="px-2 pb-1 text-[11px] font-semibold uppercase tracking-wider text-gray-500">Riwayat Chat</p>
              {conversations.length === 0 ? (
                <p className="px-2 py-2 text-xs text-gray-500">Belum ada percakapan.</p>
              ) : (
                conversations.map((c) => (
                  <div key={c.id} className={`group flex items-center justify-between gap-1.5 rounded-xl px-3 py-2 text-xs transition-colors ${activeId === c.id ? "border border-gray-800 bg-neutral-900 text-white" : "text-gray-300 hover:bg-neutral-950 hover:text-white"}`}>
                    <button type="button" onClick={() => void pickConversation(c.id)} className="min-w-0 flex-1 truncate text-left" title={c.title || "Percakapan"}>{c.title || "Percakapan"}</button>
                    <button type="button" onClick={() => void removeConversation(c.id)} title="Hapus percakapan" className="rounded-md px-1.5 py-0.5 text-[11px] text-gray-500 opacity-0 transition-opacity hover:bg-red-950/60 hover:text-red-300 group-hover:opacity-100">✕</button>
                  </div>
                ))
              )}
            </div>
          </div>
          <div className="space-y-2.5 border-t border-gray-800/80 p-3">
            <div className="flex items-center gap-2 px-1 text-xs text-gray-400">
              <span className="h-2 w-2 shrink-0 rounded-full bg-emerald-500" />
              <span className="truncate font-medium text-gray-300" title={user.full_name ? `${user.full_name} (${user.email || ""})` : user.email || ""}>
                {user.full_name ? `${user.full_name} (${user.email})` : user.email}
              </span>
            </div>
            <div className="rounded-2xl border border-gray-800 bg-neutral-950/60 p-3">
              <div className="mb-1.5 flex items-center justify-between gap-2">
                <p className="text-xs font-semibold text-gray-300">Paket & Saldo Token</p>
                <span className="text-[11px] text-gray-400">{quota?.unlimited || user.role === "admin" ? "Tanpa batas" : "Token"}</span>
              </div>
              {quota?.unlimited || user.role === "admin" ? (
                <div className="space-y-1 text-xs">
                  <div className="flex justify-between"><span className="text-gray-400">Kuota harian</span><span className="font-semibold text-emerald-400">Tanpa batas</span></div>
                  <div className="flex justify-between"><span className="text-gray-400">Saldo top-up</span><span className="font-semibold text-emerald-400">Tanpa batas</span></div>
                </div>
              ) : quota ? (
                <div className="space-y-1 text-xs">
                  <div className="flex justify-between"><span className="text-gray-400">Kuota harian</span><span className="font-medium text-gray-200">{quota.daily_remaining ?? 0} / {quota.daily_limit ?? 0}</span></div>
                  <div className="flex justify-between"><span className="text-gray-400">Terpakai hari ini</span><span className="text-gray-300">{quota.daily_used ?? 0}</span></div>
                  <div className="flex justify-between"><span className="text-gray-400">Saldo top-up</span><span className="font-medium text-emerald-300">{quota.topup_balance ?? 0}</span></div>
                </div>
              ) : (
                <p className="text-xs text-gray-500">Memuat info paket…</p>
              )}
            </div>
            <StoragePanel token={token} />
            <div className="space-y-2 pt-0.5">
              <div className="grid grid-cols-2 gap-1.5 text-xs font-medium">
                <Link href="/telegram" className="flex items-center justify-center gap-1.5 rounded-xl border border-gray-800 bg-neutral-950 py-1.5 text-gray-300 transition-colors hover:border-gray-700 hover:bg-neutral-900 hover:text-white">
                  <TelegramIcon className="h-3.5 w-3.5" />
                  <span>Telegram</span>
                </Link>
                {user.role !== "admin" ? (
                  <Link href="/topup" className="flex items-center justify-center gap-1.5 rounded-xl border border-gray-800 bg-neutral-950 py-1.5 text-gray-300 transition-colors hover:border-gray-700 hover:bg-neutral-900 hover:text-white">
                    <svg className="h-3.5 w-3.5 text-emerald-400" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round"><rect x="2" y="5" width="20" height="14" rx="2"/><line x1="2" y1="10" x2="22" y2="10"/></svg>
                    <span>Top-up</span>
                  </Link>
                ) : (
                  <button type="button" onClick={() => router.push("/admin")} className="flex items-center justify-center gap-1.5 rounded-xl border border-gray-800 bg-neutral-950 py-1.5 text-gray-300 transition-colors hover:border-gray-700 hover:bg-neutral-900 hover:text-white">
                    <svg className="h-3.5 w-3.5 text-amber-400" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round"><path d="M12 22s8-4 8-10V5l-8-3-8 3v7c0 6 8 10 8 10z"/></svg>
                    <span>Admin</span>
                  </button>
                )}
                <Link href="/automation" className="flex items-center justify-center gap-1.5 rounded-xl border border-gray-800 bg-neutral-950 py-1.5 text-gray-300 transition-colors hover:border-gray-700 hover:bg-neutral-900 hover:text-white">
                  <svg className="h-3.5 w-3.5 text-sky-400" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round"><circle cx="12" cy="12" r="3"/><path d="M19.4 15a1.65 1.65 0 0 0 .33 1.82l.06.06a2 2 0 1 1-2.83 2.83l-.06-.06a1.65 1.65 0 0 0-1.82-.33 1.65 1.65 0 0 0-1 1.51V21a2 2 0 1 1-4 0v-.09A1.65 1.65 0 0 0 9 19.4a1.65 1.65 0 0 0-1.82.33l-.06.06a2 2 0 1 1-2.83-2.83l.06-.06a1.65 1.65 0 0 0 .33-1.82 1.65 1.65 0 0 0-1.51-1H3a2 2 0 1 1 0-4h.09A1.65 1.65 0 0 0 4.6 9a1.65 1.65 0 0 0-.33-1.82l-.06-.06a2 2 0 1 1 2.83-2.83l.06.06a1.65 1.65 0 0 0 1.82.33H9a1.65 1.65 0 0 0 1-1.51V3a2 2 0 1 1 4 0v.09a1.65 1.65 0 0 0 1 1.51 1.65 1.65 0 0 0 1.82-.33l.06-.06a2 2 0 1 1 2.83 2.83l-.06.06a1.65 1.65 0 0 0-.33 1.82V9a1.65 1.65 0 0 0 1.51 1H21a2 2 0 1 1 0 4h-.09a1.65 1.65 0 0 0-1.51 1z"/></svg>
                  <span>Otomasi</span>
                </Link>
                <button type="button" onClick={() => { setPwError(null); setPwSuccess(null); setShowPasswordModal(true); }} className="flex items-center justify-center gap-1.5 rounded-xl border border-gray-800 bg-neutral-950 py-1.5 text-gray-300 transition-colors hover:border-gray-700 hover:bg-neutral-900 hover:text-white">
                  <svg className="h-3.5 w-3.5 text-gray-400" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round"><circle cx="7.5" cy="15.5" r="5.5"/><path d="m21 2-9.6 9.6"/><path d="m15.5 7.5 3 3L22 7l-3-3"/></svg>
                  <span>Sandi</span>
                </button>
                <button type="button" onClick={logout} className="col-span-2 flex items-center justify-center gap-1.5 rounded-xl border border-red-950/70 bg-red-950/20 py-1.5 text-red-300 transition-colors hover:bg-red-950/50">
                  <svg className="h-3.5 w-3.5" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round"><path d="M9 21H5a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2h4"/><polyline points="16 17 21 12 16 7"/><line x1="21" y1="12" x2="9" y2="12"/></svg>
                  <span>Keluar</span>
                </button>
              </div>
            </div>
          </div>
        </div>
      </aside>


      {/* Area utama chat */}
      <div className="flex min-w-0 flex-1 flex-col bg-black">
        <header className="flex items-center justify-between gap-2 border-b border-gray-800 bg-black px-4 py-3">
          <div className="flex min-w-0 items-center gap-2.5">
            <button
              type="button"
              onClick={() => {
                setSidebarOpen((v) => !v);
                setSidebarCollapsed((v) => !v);
              }}
              className="rounded-lg border border-gray-800 px-2.5 py-1.5 text-xs font-medium text-gray-200 hover:bg-gray-900"
            >
              ☰
            </button>
            <PackageStatus user={user} />
          </div>

          <div className="flex items-center gap-2 text-xs text-gray-400">
              <a
                href="https://t.me/OMAI_user_Bot"
                target="_blank"
                rel="noopener noreferrer"
                title="Buka Bot Telegram User (@OMAI_user_Bot)"
                className="inline-flex items-center gap-1.5 rounded-lg border border-gray-800 bg-neutral-950 px-2.5 py-1 text-[11px] font-medium text-gray-200 hover:bg-gray-900"
              >
                <span>Bot</span>
                <TelegramIcon className="h-3.5 w-3.5" />
              </a>
              {quota &&
                (quota.unlimited || user?.role === "admin" ? (
                  <div title="Kuota & Saldo Token Tanpa Batas" className="inline-flex items-center gap-1.5 rounded-lg border border-emerald-500/25 bg-neutral-950 px-2.5 py-1 text-[11px]">
                    <svg className="h-3.5 w-3.5 shrink-0 text-emerald-400" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round"><circle cx="12" cy="12" r="9"/><path d="M12 7v10"/><path d="M9.5 9.5a2.5 2.5 0 0 1 5 0c0 1.5-2.5 2-2.5 3.5"/></svg>
                    <span className="hidden text-gray-400 sm:inline">Saldo</span>
                    <span className="font-semibold text-emerald-400">Tanpa batas</span>
                  </div>
                ) : (
                  <Link href="/topup" title="Klik untuk Top-up Saldo Token" className="group inline-flex items-center gap-1.5 rounded-lg border border-emerald-500/25 bg-neutral-950 px-2.5 py-1 text-[11px] transition-colors hover:border-emerald-400/50 hover:bg-emerald-950/20">
                    <svg className="h-3.5 w-3.5 shrink-0 text-emerald-400 transition-transform group-hover:scale-105" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round"><circle cx="12" cy="12" r="9"/><path d="M12 7v10"/><path d="M9.5 9.5a2.5 2.5 0 0 1 5 0c0 1.5-2.5 2-2.5 3.5"/></svg>
                    <span className="hidden text-gray-400 sm:inline">Saldo</span>
                    <span className="font-semibold tabular-nums text-emerald-300">{(quota.topup_balance ?? 0).toLocaleString("id-ID")}</span>
                    <span className="text-[10px] font-medium text-emerald-500/80">token</span>
                  </Link>
                ))}
          </div>
        </header>

        {messages.length === 0 ? (
          <div className="flex flex-1 flex-col items-center justify-center overflow-y-auto px-4 pb-12">
            <div className="w-full max-w-3xl">
              {isNewUnpaidUser ? (
                <NewUserOnboarding timeGreeting={timeGreeting} displayName={displayName} profession={user.profession} onStartChat={() => chatInputRef.current?.focus()} />
              ) : (
                <div className="mb-6 text-center">
                  <div className="mb-3 inline-flex max-w-full items-center gap-1.5 rounded-full border border-gray-800 bg-neutral-950 px-3.5 py-1 text-xs font-medium text-gray-300">
                    <span className="h-1.5 w-1.5 shrink-0 rounded-full bg-emerald-400" />
                    <span className="truncate">{heroContext.badge}</span>
                  </div>
                  <h2 className="text-2xl font-semibold tracking-tight text-white sm:text-3xl">{heroContext.title}</h2>
                  <p className="mx-auto mt-2 max-w-xl text-xs leading-relaxed text-gray-400 sm:text-sm">{heroContext.subtitle}</p>
                </div>
              )}
              {composerBox}
              <div className="mt-4 flex flex-wrap justify-center gap-2">
                {attached
                  ? fileQuickPrompts.map((qp) => (
                      <button
                        key={qp.label}
                        type="button"
                        onClick={() => void send(qp.prompt)}
                        className="rounded-full border border-emerald-900/60 bg-emerald-950/25 px-3.5 py-1.5 text-xs text-emerald-200 transition-colors hover:border-emerald-700 hover:bg-emerald-950/50 hover:text-white"
                      >
                        {qp.label}
                      </button>
                    ))
                    : (() => {
                        const avail = SLASH_SUGGESTIONS.filter((x) => !x.adminOnly || user.role === "admin");
                        const top = ["/prompt", "/blueprint", "/template", "/persona", "/memori", "/daftar_file", "/status"];
                        const main = top.map((c) => avail.find((x) => x.cmd.trim() === c)).filter((x): x is (typeof avail)[number] => Boolean(x));
                        const rest = avail.filter((x) => !top.includes(x.cmd.trim()));
                        const shown = showAllSlash ? [...main, ...rest] : main;
                        const cls = "rounded-full border border-gray-800 bg-neutral-950 px-3.5 py-1.5 text-xs text-gray-300 transition-colors hover:border-gray-700 hover:bg-neutral-900 hover:text-white";
                        return (
                          <>
                            {shown.map((item) => (
                              <button key={item.cmd} type="button" onClick={() => void send(item.cmd)} title={item.desc} className={cls}>
                                {item.cmd}
                              </button>
                            ))}
                            {rest.length > 0 && (
                              <button type="button" onClick={() => setShowAllSlash((v) => !v)} className={cls.replace("text-gray-300", "text-gray-400")}>
                                {showAllSlash ? "Ringkas" : `+${rest.length} lainnya`}
                              </button>
                            )}
                          </>
                        );
                      })()}
              </div>
            </div>
          </div>
        ) : (
          <>
            <div className="flex-1 space-y-4 overflow-y-auto px-4 py-5">
            <div className="mx-auto max-w-3xl space-y-4">
              {messages.map((m, idx) => (
                <div
                  key={idx}
                  className={`flex ${m.role === "user" ? "justify-end" : "justify-start"}`}
                >
                  <div
                    className={`max-w-[85%] rounded-xl border px-4 py-3 text-sm ${
                      m.role === "user"
                        ? "border-gray-700 bg-neutral-900 text-white"
                        : "border-gray-800 bg-black text-gray-100"
                    }`}
                  >
                    <ChatMarkdown content={m.content} />
                    {m.role === "assistant" && m.actions && m.actions.length > 0 && (
                      <ChatActionButtons
                        token={token}
                        apiUrl={API_URL}
                        actions={m.actions.filter((act) => {
                          const lbl = "label" in act ? String(act.label || "") : "";
                          return !/buat dalam docx|buat dalam pdf|variasi template|cek storage/i.test(lbl);
                        })}
                        onRunCommand={(cmd) => void send(cmd)}
                        onAppendMessage={(text, skill) =>
                          setMessages((prev) => [...prev, { role: "assistant", content: text, skill }])
                        }
                      />
                    )}
                  </div>
                </div>
              ))}
              {busy && (
                <div className="flex justify-start">
                  <div className="rounded-xl border border-gray-800 bg-black px-4 py-2.5 text-xs text-gray-400">
                    Memproses…
                  </div>
                </div>
              )}
            </div>
              <div ref={bottomRef} />
            </div>
            <div className="bg-black px-4 pb-4 pt-2">{composerBox}</div>
          </>
        )}
      </div>

      {showPasswordModal && (
        <div
          className="fixed inset-0 z-50 flex items-center justify-center bg-black/85 p-4"
          onClick={() => !pwBusy && setShowPasswordModal(false)}
        >
          <div
            className="w-full max-w-md rounded-xl border border-gray-800 bg-black p-5 text-gray-100"
            onClick={(e) => e.stopPropagation()}
          >
            <div className="flex items-center justify-between border-b border-gray-800 pb-3">
              <h2 className="text-base font-semibold text-white">🔑 Ganti Password</h2>
              <button
                type="button"
                disabled={pwBusy}
                onClick={() => setShowPasswordModal(false)}
                className="rounded-lg px-2 py-1 text-sm text-gray-400 hover:bg-gray-900 hover:text-white"
              >
                ✕
              </button>
            </div>

            <form onSubmit={handleChangePassword} className="mt-4 space-y-3">
              <div>
                <label className="mb-1 block text-xs text-gray-400">Password Saat Ini</label>
                <input
                  type={pwShow ? "text" : "password"}
                  autoComplete="current-password"
                  value={pwCurrent}
                  onChange={(e) => setPwCurrent(e.target.value)}
                  placeholder="Masukkan password saat ini"
                  className="w-full rounded-lg border border-gray-800 bg-neutral-950 px-3 py-2 text-sm text-white outline-none focus:border-gray-600"
                />
              </div>

              <div>
                <label className="mb-1 block text-xs text-gray-400">Password Baru (min. 8 karakter)</label>
                <input
                  type={pwShow ? "text" : "password"}
                  autoComplete="new-password"
                  value={pwNew}
                  onChange={(e) => setPwNew(e.target.value)}
                  placeholder="Minimal 8 karakter"
                  className="w-full rounded-lg border border-gray-800 bg-neutral-950 px-3 py-2 text-sm text-white outline-none focus:border-gray-600"
                />
              </div>

              <div>
                <label className="mb-1 block text-xs text-gray-400">Konfirmasi Password Baru</label>
                <input
                  type={pwShow ? "text" : "password"}
                  autoComplete="new-password"
                  value={pwConfirm}
                  onChange={(e) => setPwConfirm(e.target.value)}
                  placeholder="Ulangi password baru"
                  className="w-full rounded-lg border border-gray-800 bg-neutral-950 px-3 py-2 text-sm text-white outline-none focus:border-gray-600"
                />
              </div>

              <label className="flex cursor-pointer items-center gap-2 text-xs text-gray-400 select-none">
                <input
                  type="checkbox"
                  checked={pwShow}
                  onChange={(e) => setPwShow(e.target.checked)}
                  className="rounded border-gray-700 bg-black"
                />
                Tampilkan password
              </label>

              {pwError && (
                <p className="rounded-lg border border-red-900/60 bg-red-950/40 px-3 py-2 text-xs text-red-400">
                  {pwError}
                </p>
              )}

              {pwSuccess && (
                <p className="rounded-lg border border-emerald-900/60 bg-emerald-950/40 px-3 py-2 text-xs text-emerald-400">
                  {pwSuccess}
                </p>
              )}

              <div className="flex justify-end gap-2 pt-2">
                <button
                  type="button"
                  disabled={pwBusy}
                  onClick={() => setShowPasswordModal(false)}
                  className="rounded-lg border border-gray-800 px-4 py-2 text-xs text-gray-300 hover:bg-gray-900"
                >
                  Batal
                </button>
                <button
                  type="submit"
                  disabled={pwBusy}
                  className="rounded-lg border border-gray-700 bg-white px-4 py-2 text-xs font-semibold text-black hover:bg-gray-200 disabled:opacity-50"
                >
                  {pwBusy ? "Menyimpan..." : "Simpan Password"}
                </button>
              </div>
            </form>
          </div>
        </div>
      )}
    </main>
  );
}