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

type Message = { role: "user" | "assistant"; content: string; skill?: string; actions?: ChatAction[]; __streaming?: boolean };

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
  const [expanded, setExpanded] = useState(false);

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
      <button type="button" onClick={() => setExpanded((v) => !v)} aria-expanded={expanded} className="flex w-full items-center justify-between gap-2 text-left">
        <p className="text-xs font-semibold text-gray-300">Penyimpanan Dokumen</p>
        <span className="inline-flex items-center gap-1 text-[11px] font-medium text-gray-400 transition-colors hover:text-white">
          <span>{expanded ? "Tutup" : "Detail"}</span>
          <span className="text-[10px]">{expanded ? "▴" : "▾"}</span>
        </span>
      </button>
      {expanded && (
        <div className="mt-2 border-t border-gray-800/80 pt-2">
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
    fetchMessagesAfter,
    newConversation,
    deleteConversation, deleteAllConversations,
  } = useConversations(token);

  const [showPasswordModal, setShowPasswordModal] = useState(false);
  const [pwCurrent, setPwCurrent] = useState("");
  const [pwNew, setPwNew] = useState("");
  const [pwConfirm, setPwConfirm] = useState("");
  const [pwShow, setPwShow] = useState(false);
  const [pwBusy, setPwBusy] = useState(false);
  const [pwError, setPwError] = useState<string | null>(null);
  const [pwSuccess, setPwSuccess] = useState<string | null>(null);
  const [showPackageInfoModal, setShowPackageInfoModal] = useState(false);
  const [publicPackages, setPublicPackages] = useState<Array<{
    code: string;
    name: string;
    description: string;
    amount_idr: number;
    token_amount: number;
    daily_token_limit: number;
    duration_days: number;
    memory_limit: number;
    max_rag_files: number;
    max_upload_mb: number;
    max_automations: number;
    telegram_access: boolean;
    badge_label: string;
    features_summary: string;
    max_users: number | null;
    active_users: number;
    available_slots: number | null;
    is_full: boolean;
  }>>([]);
  const [loadingPackages, setLoadingPackages] = useState(false);

  const openPackageInfoModal = useCallback(async () => {
    setShowPackageInfoModal(true);
    setLoadingPackages(true);
    try {
      const res = await fetch(`${API_URL}/api/v1/topup/packages`, {
        headers: token ? { Authorization: `Bearer ${token}` } : {},
        cache: "no-store",
      });
      if (res.ok) {
        const data = await res.json();
        setPublicPackages(Array.isArray(data.packages) ? data.packages : []);
      }
    } catch {
      // Abaikan gangguan jaringan sementara; tampilan tetap menampilkan info akun aktif.
    } finally {
      setLoadingPackages(false);
    }
  }, [token]);

  async function handleChangePassword(e: React.FormEvent) {
    e.preventDefault();
    setPwError(null);
    setPwSuccess(null);
    if (!pwCurrent || !pwNew || !pwConfirm) {
      setPwError("Semua kolom password wajib diisi.");
      return;
    }
    if (pwNew.length < 12) {
      setPwError("Password baru minimal 12 karakter.");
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
  const [streamStatus, setStreamStatus] = useState("");
  const [busySeconds, setBusySeconds] = useState(0);
  const [sidebarOpen, setSidebarOpen] = useState(false);
  const [sidebarCollapsed, setSidebarCollapsed] = useState(false);
  const [attached, setAttached] = useState<AttachedFile | null>(null);
  const [fileNotice, setFileNotice] = useState<string | null>(null);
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
  // Kunci ke identitas akun, bukan token: token dapat berganti tanpa pergantian akun.
  useEffect(() => {
    setSidebarOpen(false);
    setSidebarCollapsed(true);
  }, [user?.id]);


  // Jangan tampilkan pesan dari akun sebelumnya saat sesi berubah.
  useEffect(() => {
    setMessages([]);
    setInput("");
    setAttached(null);
    setQuota(null);
    setBusy(false);
  }, [user?.id]);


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

  // Sinkronisasi pesan baru dari Telegram / automasi ke percakapan aktif
  useEffect(() => {
    if (!token || !activeId || busy) return;
    let cancelled = false;

    const tick = async () => {
      if (cancelled || typeof document !== "undefined" && document.visibilityState === "hidden") return;
      const incoming = await fetchMessagesAfter(activeId);
      if (cancelled || !incoming) return;

      setMessages((prev) => {
        if (incoming.length === prev.length) {
          const sameTail =
            prev.length === 0 ||
            (prev[prev.length - 1]?.content === incoming[incoming.length - 1]?.content &&
              prev[prev.length - 1]?.role === incoming[incoming.length - 1]?.role);
          if (sameTail) return prev;
        }
        if (incoming.length < prev.length) return prev;

        const existingKeys = new Set(prev.map((m) => `${m.role}::${m.content}`));
        const appended = incoming
          .filter((m) => !existingKeys.has(`${m.role}::${m.content}`))
          .map((m) => ({
            role: m.role as "user" | "assistant",
            content: m.content,
            skill: m.skill || undefined,
          }));

        if (appended.length > 0) {
          void loadQuota();
          void refresh();
          return [...prev, ...appended];
        }
        return prev;
      });
    };

    const timer = window.setInterval(() => {
      void tick();
    }, 3500);

    return () => {
      cancelled = true;
      window.clearInterval(timer);
    };
  }, [token, activeId, busy, fetchMessagesAfter, loadQuota, refresh]);

  // Auto-scroll ke bawah saat pesan baru
  useEffect(() => {
    bottomRef.current?.scrollIntoView({ behavior: "smooth" });
  }, [messages, busy]);

  // Timer indikator proses agar pengguna tahu OM.AI masih bekerja saat provider lambat.
  useEffect(() => {
    if (!busy) {
      setBusySeconds(0);
      return;
    }
    setBusySeconds(0);
    const timer = window.setInterval(() => {
      setBusySeconds((prev) => prev + 1);
    }, 1000);
    return () => window.clearInterval(timer);
  }, [busy]);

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

  async function removeAllConversations() {
    await deleteAllConversations();
    setMessages([]);
  }

  async function send(overrideText?: string, opts?: { skipFileMenu?: boolean }) {
    const text = (typeof overrideText === "string" ? overrideText : input).trim();
    if ((!text && !attached) || busy || !token) return;
    const skipFileMenu = Boolean(opts?.skipFileMenu || (attached?.id && text.length > 0));

    const displayText = attached
      ? `📎 ${attached.filename}\n${text || (/\.(jpg|jpeg|png|webp|gif|bmp|tiff|tif|heic)$/i.test(attached.filename) ? "Analisis gambar ini." : /\.(mp3|wav|m4a|ogg|webm|flac|opus|aac|wma|aif|aiff|oga|mp4|mov|mkv|avi|3gp)$/i.test(attached.filename) ? "Review, rapikan transkrip, dan tanggapi poin penting dari rekaman audio ini." : "Analisis dokumen ini.")}`
      : text;
    setMessages((m) => [...m, { role: "user", content: displayText }]);
    setInput("");
    const fileId = attached?.id;
    setAttached(null);
    setFileNotice(null);
    setStreamStatus("Menyiapkan permintaan…");
    setBusy(true);

    try {
      const messageText = text || (attached && /\.(jpg|jpeg|png|webp|gif|bmp|tiff|tif|heic)$/i.test(attached.filename) ? "Analisis gambar ini." : attached && /\.(mp3|wav|m4a|ogg|webm|flac|opus|aac|wma|aif|aiff|oga|mp4|mov|mkv|avi|3gp)$/i.test(attached.filename) ? "Review, rapikan transkrip, dan tanggapi poin penting dari rekaman audio ini." : "Analisis dokumen ini.");
      let assistantText = "";
      let donePayload: any = null;
      let fallbackToSync = false;
      try {
        const res = await fetch(`${API_URL}/api/v1/chat/stream`, {
          method: "POST",
          headers: {
            "Content-Type": "application/json",
            Authorization: `Bearer ${token}`,
          },
          body: JSON.stringify({
            message: messageText,
            conversation_id: activeId,
            file_id: fileId,
            skip_file_menu: skipFileMenu,
            model_id: "default",
            template_id: templateId || undefined,
          }),
        }).catch(() => {
          // Hanya kegagalan koneksi sebelum respons yang boleh memicu
          // fallback non-stream; respons server berarti reservasi mungkin
          // sudah diproses sehingga retry otomatis berisiko tagih ganda.
          fallbackToSync = true;
          return null;
        });
        if (res) {
          if (!res.ok) {
            const rawErr = await res.text();
            let detail = "";
            try {
              const parsed = rawErr ? JSON.parse(rawErr) : {};
              detail = parsed.detail || "";
            } catch {
              detail = rawErr.slice(0, 400);
            }
            throw new Error(
              detail || `Server mengalami kendala sementara (HTTP ${res.status}). Silakan coba kembali.`
            );
          }
          if (!res.body) {
            throw new Error("Respons streaming tidak tersedia.");
          }
          const reader = res.body.getReader();
          const decoder = new TextDecoder();
          let buffer = "";
          let finished = false;
          while (true) {
            const { value, done: streamDone } = await reader.read();
            if (streamDone) break;
            buffer += decoder.decode(value, { stream: true });
            let idx;
            while ((idx = buffer.indexOf("\n\n")) !== -1) {
              const rawEvent = buffer.slice(0, idx);
              buffer = buffer.slice(idx + 2);
              for (const line of rawEvent.split("\n")) {
                if (!line.startsWith("data: ")) continue;
                let payload;
                try { payload = JSON.parse(line.slice(6)); } catch { continue; }
                if (payload && typeof payload.status === "string") {
                  setStreamStatus(payload.status);
                }
                if (payload && payload.delta) {
                  setStreamStatus("");
                  assistantText += payload.delta;
                  setMessages((m) => {
                    const last = m[m.length - 1];
                    if (last && last.role === "assistant" && last.__streaming) {
                      return [...m.slice(0, -1), { ...last, content: assistantText }];
                    }
                    return [...m, { role: "assistant", content: assistantText, __streaming: true }];
                  });
                }
                if (payload && payload.done) {
                  finished = true;
                  donePayload = payload;
                  assistantText = payload.answer || assistantText;
                }
                if (payload && payload.error) throw new Error(payload.error);
              }
            }
          }
          if (!finished) {
            throw new Error("Aliran jawaban terputus sebelum selesai. Silakan coba kembali.");
          }
          const doneActions = Array.isArray(donePayload?.actions) ? donePayload.actions : [];
          const doneSkill = donePayload?.skill || "general";
          if (donePayload?.file_context?.filename) {
            const fc = donePayload.file_context;
            const figureNote =
              typeof fc.figures === "number" && fc.figures > 0
                ? ` · ${fc.figures} gambar ditinjau dengan vision`
                : fc.figures === 0
                  ? " · tidak ada gambar tertanam terdeteksi"
                  : "";
            setFileNotice(
              (fc.auto
                ? `Server otomatis melampirkan file terakhir untuk jawaban ini: ${fc.filename}`
                : `Jawaban ini berdasarkan file: ${fc.filename}`) + figureNote
            );
          }
          setMessages((m) => {
            const last = m[m.length - 1];
            if (last && last.role === "assistant" && last.__streaming) {
              return [...m.slice(0, -1), { ...last, content: assistantText, skill: doneSkill, actions: doneActions, __streaming: false }];
            }
            return [...m, { role: "assistant", content: assistantText, skill: doneSkill, actions: doneActions, __streaming: false }];
          });
        }
      } catch (streamErr) {
        if (!fallbackToSync) throw streamErr;
      }

      if (fallbackToSync) {
        setStreamStatus("Menyiapkan jawaban…");
        const res = await fetch(`${API_URL}/api/v1/chat`, {
          method: "POST",
          headers: {
            "Content-Type": "application/json",
            Authorization: `Bearer ${token}`,
          },
          body: JSON.stringify({
            message: messageText,
            conversation_id: activeId,
            file_id: fileId,
            skip_file_menu: skipFileMenu,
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
        assistantText = data.answer || "";
        if (data.file_context?.filename) {
          const figureNote =
            typeof data.file_context.figures === "number" && data.file_context.figures > 0
              ? ` · ${data.file_context.figures} gambar ditinjau dengan vision`
              : data.file_context.figures === 0
                ? " · tidak ada gambar tertanam terdeteksi"
                : "";
          setFileNotice(
            (data.file_context.auto
              ? `Server otomatis melampirkan file terakhir untuk jawaban ini: ${data.file_context.filename}`
              : `Jawaban ini berdasarkan file: ${data.file_context.filename}`) + figureNote
          );
        }
        setMessages((m) => [
          ...m,
          { role: "assistant", content: assistantText, skill: data.skill || "general", actions: data.actions || [] },
        ]);
      }
      window.dispatchEvent(new Event("oma-storage-updated"));
      // Percakapan baru mungkin saja terbuat — refresh sidebar
      refresh();
      loadQuota();
    } catch (err) {
      setMessages((m) => {
        if (!m.some((msg) => msg.__streaming)) return m;
        return m.map((msg) =>
          msg.__streaming ? { ...msg, __streaming: false } : msg
        );
      });
      const errorMessage =
        err instanceof Error ? err.message : "tidak diketahui";

      const neverToppedUp =
        user?.role !== "admin" &&
        (isNewUnpaidUser || /belum memiliki paket aktif/i.test(errorMessage));

      if (neverToppedUp) {
        setMessages((m) => [
          ...m,
          {
            role: "assistant",
            content:
              "🪙 **Akun Anda belum memiliki paket aktif maupun saldo token.**\n\nSilakan lakukan **Top Up** terlebih dahulu untuk mengaktifkan kuota harian, saldo token, dan seluruh fitur workspace ONE MASTER AI.\n\n👉 [Pilih Paket & Top Up Sekarang](/topup)",
          },
        ]);
        return;
      }

      const isDailyLimitErr =
        /sisa batas harian tidak mencukupi|batas pemakaian token harian tidak mencukupi|kuota paket harian tidak mencukupi/i.test(errorMessage);

      if (user?.role !== "admin" && isDailyLimitErr) {
        setMessages((m) => [
          ...m,
          {
            role: "assistant",
            content: `⚠️ **Batas Kuota Harian Tercapai**\n\n${errorMessage}\n\nKuota harian Anda akan direset otomatis pukul **00.00 WIT**, atau Anda dapat melakukan [Top Up / perpanjang paket](/topup) untuk memperbarui kuota.`,
          },
        ]);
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
      setStreamStatus("");

      requestAnimationFrame(() => {
        chatInputRef.current?.focus();
      });
    }
  }

  const [theme, setTheme] = useState<"dark" | "light">("dark");
  const [tokenCardExpanded, setTokenCardExpanded] = useState(false);
  const [infoMenuOpen, setInfoMenuOpen] = useState(false);

  useEffect(() => {
    try {
      const saved = localStorage.getItem("omai_theme");
      const active = saved === "light" || saved === "dark"
        ? saved
        : document.documentElement.dataset.theme === "light"
          ? "light"
          : "dark";
      setTheme(active);
      document.documentElement.dataset.theme = active;
    } catch {
      document.documentElement.dataset.theme = "dark";
    }
  }, []);

  const toggleTheme = useCallback(() => {
    setTheme((prev) => {
      const next = prev === "dark" ? "light" : "dark";
      try {
        localStorage.setItem("omai_theme", next);
      } catch {}
      document.documentElement.dataset.theme = next;
      return next;
    });
  }, []);

  if (loading || !token || !user) {
    return (
      <main className="flex min-h-[100dvh] items-center justify-center bg-black text-gray-400">
        Memuat…
      </main>
    );
  }

  const composerBox = (
    <form onSubmit={(e) => { e.preventDefault(); void send(); }} className="w-full">
      <div className="mx-auto w-full max-w-3xl rounded-[26px] border border-gray-800 bg-neutral-950 px-4 py-3.5 transition-colors focus-within:border-gray-700">
        {attached && (
          <div className="mb-2.5 rounded-xl border border-gray-800 bg-black/90 px-3 py-2 text-xs text-gray-200">
            <div className="flex items-center justify-between gap-2">
              <span className="truncate font-medium text-emerald-300">📎 {attached.filename}</span>
              <button type="button" onClick={() => setAttached(null)} className="ml-2 shrink-0 text-gray-500 hover:text-gray-200" title="Lepas lampiran">✕</button>
            </div>
            {(attached.followupOptions?.length ?? 0) > 0 && (
              <div className="mt-2 space-y-1.5">
                <p className="text-[11px] text-gray-400">File berhasil diunggah. Pilih tindakan selanjutnya atau ketik perintah sendiri:</p>
                <div className="flex flex-wrap gap-1.5">
                  {attached.followupOptions!.map((opt, idx) => (
                    <button
                      key={idx}
                      type="button"
                      disabled={busy}
                      onClick={() => void send(opt, { skipFileMenu: true })}
                      className="rounded-lg border border-neutral-700 bg-neutral-900 px-2.5 py-1 text-left text-[11px] text-gray-100 transition hover:border-emerald-500/70 hover:bg-neutral-800 disabled:opacity-40"
                    >
                      {idx + 1}. {opt}
                    </button>
                  ))}
                  <button
                    type="button"
                    disabled={busy}
                    onClick={() => {
                      const savedName = attached.filename;
                      setAttached(null);
                      setFileNotice(`File ${savedName} tersimpan di File Saya.`);
                    }}
                    className="rounded-lg border border-neutral-800 bg-transparent px-2.5 py-1 text-[11px] text-gray-400 transition hover:border-neutral-600 hover:text-gray-200 disabled:opacity-40"
                  >
                    Simpan saja
                  </button>
                </div>
              </div>
            )}
          </div>
        )}
        {fileNotice && (
          <div className="mb-2.5 flex items-center justify-between rounded-xl border border-amber-900/60 bg-amber-950/30 px-3 py-1.5 text-xs text-amber-200">
            <span className="truncate">📎 {fileNotice}</span>
            <button type="button" onClick={() => setFileNotice(null)} className="ml-2 text-amber-400 hover:text-amber-100">✕</button>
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
          placeholder="Minta OM.AI..."
          disabled={busy}
          className="w-full resize-none bg-transparent px-1 text-sm leading-relaxed text-white placeholder-gray-400 outline-none sm:text-[15px]"
        />
        <div className="mt-2.5 flex items-center justify-between gap-2">
          <div className="omai-tool-btn-wrap flex flex-wrap items-center gap-1.5">
            <UploadButton token={token} attached={attached} onAttached={(f) => setAttached(f)} onClear={() => setAttached(null)} />
          </div>
          <div className="flex shrink-0 items-center gap-1.5">
            <div className="omai-tool-btn-wrap">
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
        titlePrefix: "Siap ",
        titleFocus: "mengolah file",
        titleSuffix: " Anda",
        subtitle: "Pilih aksi cepat di bawah atau tulis instruksi analisis yang Anda inginkan.",
      }
    : activeTpl
    ? {
        badge: activeTpl.label,
        titlePrefix: "Siap menyusun ",
        titleFocus: "dokumen terstruktur",
        titleSuffix: "",
        subtitle: "Tuliskan topik, kerangka, atau detail isi dokumen yang ingin dibuat.",
      }
    : user.role === "admin"
    ? {
        badge: `${timeGreeting}${displayName ? `, ${displayName}` : ""}`,
        titlePrefix: "Apa yang ingin kita ",
        titleFocus: "rancang",
        titleSuffix: " hari ini?",
        subtitle: "Mulai diskusi, kelola otomatisasi sistem, atau olah dokumen workspace Anda.",
      }
    : conversations.length === 0
    ? {
        badge: `${timeGreeting}${displayName ? `, ${displayName}` : ""}`,
        titlePrefix: "Ide apa yang ingin kita ",
        titleFocus: "wujudkan",
        titleSuffix: " hari ini?",
        subtitle: "Tanyakan apa saja, lampirkan file untuk dianalisis, atau buat dokumen siap pakai.",
      }
    : {
        badge: `${timeGreeting}${displayName ? `, ${displayName}` : ""}`,
        titlePrefix: "Apa ",
        titleFocus: "fokus",
        titleSuffix: " kita hari ini?",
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
                <span>+</span><span>Chat Baru</span>
              </button>
              <button type="button" onClick={closeSidebar} title="Tutup sidebar" className="grid h-9 w-9 shrink-0 place-items-center rounded-full border border-gray-800 bg-neutral-950 text-xs text-gray-400 transition-colors hover:border-gray-700 hover:bg-neutral-900 hover:text-white">✕</button>
            </div>
            <div className="space-y-1.5 border-t border-gray-800/80 pt-2.5">
              <TelegramSyncBadge token={token} activeConversationId={activeId} />
              <RagPersonaSidebarPanel token={token} />
            </div>
          </div>
          <div className="flex-1 space-y-3 overflow-y-auto p-3 [&::-webkit-scrollbar]:w-1.5 [&::-webkit-scrollbar-track]:bg-transparent [&::-webkit-scrollbar-thumb]:rounded-full [&::-webkit-scrollbar-thumb]:bg-gray-800">
            <div className="space-y-1">
              <div className="flex items-center justify-between px-2 pb-1">
                <p className="text-[11px] font-semibold uppercase tracking-wider text-gray-500">Riwayat Chat</p>
                {conversations.length > 0 && (
                  <button
                    type="button"
                    onClick={() => void removeAllConversations()}
                    title="Hapus semua riwayat chat"
                    style={{ fontSize: "11px", lineHeight: "16px" }}
                    className="p-0 text-[11px] font-semibold uppercase tracking-wider text-gray-500 transition-colors hover:text-red-400"
                  >
                    Hapus Semua
                  </button>
                )}
              </div>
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
            <div className="px-1">
              <PackageStatus user={user} />
            </div>
            <div className="flex items-center gap-2 px-1 text-xs text-gray-400">
              <span className="h-2 w-2 shrink-0 rounded-full bg-emerald-500" />
              <span className="truncate font-medium text-gray-300" title={user.full_name ? `${user.full_name} (${user.email || ""})` : user.email || ""}>
                {user.full_name ? `${user.full_name} (${user.email})` : user.email}
              </span>
            </div>
            <div className="rounded-2xl border border-gray-800 bg-neutral-950/60 p-3">
              <button type="button" onClick={() => setTokenCardExpanded((v) => !v)} aria-expanded={tokenCardExpanded} className="flex w-full items-center justify-between gap-2 text-left">
                <p className="text-xs font-semibold text-gray-300">Paket & Saldo Token</p>
                <span className="inline-flex items-center gap-1 text-[11px] font-medium text-gray-400 transition-colors hover:text-white">
                  <span>{tokenCardExpanded ? "Tutup" : "Detail"}</span>
                  <span className="text-[10px]">{tokenCardExpanded ? "▴" : "▾"}</span>
                </span>
              </button>
              {tokenCardExpanded && (
                <div className="mt-2 border-t border-gray-800/80 pt-2">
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
                    
                  </Link>
                ))}
              <div className="relative">
                <button
                  type="button"
                  onClick={() => setInfoMenuOpen((v) => !v)}
                  title="Info & Pengaturan Tema"
                  aria-label="Info & Pengaturan Tema"
                  aria-expanded={infoMenuOpen}
                  className="inline-flex h-7 w-7 shrink-0 items-center justify-center rounded-lg border border-gray-800 bg-neutral-950 text-gray-200 transition-colors hover:border-gray-700 hover:bg-gray-900 hover:text-white"
                >
                  <svg className="h-3.5 w-3.5" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round">
                    <circle cx="12" cy="12" r="10" />
                    <path d="M12 16v-4" />
                    <path d="M12 8h.01" />
                  </svg>
                </button>

                {infoMenuOpen && (
                  <>
                    <div
                      aria-hidden="true"
                      onClick={() => setInfoMenuOpen(false)}
                      className="fixed inset-0 z-40"
                    />
                    <div className="absolute right-0 z-50 mt-2 w-48 origin-top-right rounded-xl border border-gray-800 bg-neutral-950 p-1.5 shadow-xl">
                      {user && user.role !== "admin" && (
                        <button
                          type="button"
                          onClick={() => {
                            setInfoMenuOpen(false);
                            openPackageInfoModal();
                          }}
                          className="flex w-full items-center gap-2.5 rounded-lg px-3 py-2 text-left text-xs font-medium text-gray-200 transition-colors hover:bg-neutral-900 hover:text-white"
                        >
                          <svg className="h-3.5 w-3.5 shrink-0 text-emerald-400" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round">
                            <circle cx="12" cy="12" r="10" />
                            <path d="M12 16v-4" />
                            <path d="M12 8h.01" />
                          </svg>
                          <span>Info</span>
                        </button>
                      )}
                      <button
                        type="button"
                        onClick={() => {
                          toggleTheme();
                          setInfoMenuOpen(false);
                        }}
                        className="flex w-full items-center gap-2.5 rounded-lg px-3 py-2 text-left text-xs font-medium text-gray-200 transition-colors hover:bg-neutral-900 hover:text-white"
                      >
                        {theme === "dark" ? (
                          <>
                            <svg className="h-3.5 w-3.5 shrink-0 text-amber-400" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round"><circle cx="12" cy="12" r="4"/><path d="M12 2v2"/><path d="M12 20v2"/><path d="m4.93 4.93 1.41 1.41"/><path d="m17.66 17.66 1.41 1.41"/><path d="M2 12h2"/><path d="M20 12h2"/><path d="m6.34 17.66-1.41 1.41"/><path d="m19.07 4.93-1.41 1.41"/></svg>
                            <span>Tema Terang</span>
                          </>
                        ) : (
                          <>
                            <svg className="h-3.5 w-3.5 shrink-0 text-slate-400" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round"><path d="M12 3a6 6 0 0 0 9 9 9 9 0 1 1-9-9Z"/></svg>
                            <span>Tema Gelap</span>
                          </>
                        )}
                      </button>
                      <div className="my-1 border-t border-gray-800" />
                      <button
                        type="button"
                        onClick={() => {
                          setInfoMenuOpen(false);
                          void logout();
                        }}
                        className="flex w-full items-center gap-2.5 rounded-lg px-3 py-2 text-left text-xs font-medium text-red-300 transition-colors hover:bg-red-950/40 hover:text-red-200"
                      >
                        <svg className="h-3.5 w-3.5 shrink-0" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round">
                          <path d="M9 21H5a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2h4" />
                          <polyline points="16 17 21 12 16 7" />
                          <line x1="21" y1="12" x2="9" y2="12" />
                        </svg>
                        <span>Keluar</span>
                      </button>
                    </div>
                  </>
                )}
              </div>
          </div>
        </header>

        {messages.length === 0 ? (
          <div className="flex min-h-0 flex-1 flex-col items-center justify-start overflow-y-auto px-4 pt-3 pb-16 sm:pt-4 sm:pb-12">
            <div className="my-auto w-full max-w-3xl">
              {isNewUnpaidUser ? (
                <NewUserOnboarding timeGreeting={timeGreeting} displayName={displayName} profession={user.profession} onStartChat={() => chatInputRef.current?.focus()} />
              ) : (
                <div className="mb-6 text-center">
                  <div className="mb-3 inline-flex max-w-full items-center gap-1.5 rounded-full border border-gray-800 bg-neutral-950 px-3.5 py-1 text-xs font-medium text-gray-300">
                    <span className="h-1.5 w-1.5 shrink-0 rounded-full bg-emerald-400" />
                    <span className="truncate">{heroContext.badge}</span>
                  </div>
                  <h2 style={{ fontFamily: "var(--font-plus-jakarta), var(--font-geist-sans), sans-serif" }} className="mx-auto max-w-2xl text-[1.85rem] leading-[1.18] tracking-[-0.025em] sm:text-[2.45rem]"><span className="font-light text-zinc-400">{heroContext.titlePrefix}</span><span className="font-semibold text-white">{heroContext.titleFocus}</span><span className="font-light text-zinc-400">{heroContext.titleSuffix}</span></h2>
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
                        const top = ["/help", "/prompt", "/template", "/persona", "/memori", "/daftar_file", "/rag", "/automation", "/status"];
                        const main = top.map((c) => avail.find((x) => x.cmd.trim() === c)).filter((x): x is (typeof avail)[number] => Boolean(x));
                        const adminExtras = avail.filter((x) => x.adminOnly && !top.includes(x.cmd.trim()));
                        const shown = [...main, ...adminExtras];
                        const cls = "rounded-full border border-gray-800 bg-neutral-950 px-3.5 py-1.5 text-xs text-gray-300 transition-colors hover:border-gray-700 hover:bg-neutral-900 hover:text-white";
                        return (
                          <>
                            {shown.map((item) => (
                              <button key={item.cmd} type="button" onClick={() => void send(item.cmd)} title={item.desc} className={cls}>
                                {item.cmd}
                              </button>
                            ))}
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
                    {m.role === "assistant" && m.__streaming && (
                      <div className="mt-1.5 flex items-center gap-1.5 text-[11px] text-gray-500">
                        <span className="h-1.5 w-1.5 animate-pulse rounded-full bg-emerald-400" />
                        <span>Menerima jawaban bertahap…</span>
                      </div>
                    )}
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
              {busy && (() => {
                const hasStreamingBubble = messages.some((msg) => msg.__streaming);
                const statusText = hasStreamingBubble ? "Menulis jawaban…" : (streamStatus || "Memproses…");
                return (
                  <div className="flex justify-start">
                    <div className="flex items-center gap-2 rounded-xl border border-gray-800 bg-black px-4 py-2.5 text-xs text-gray-400">
                      <span className="h-2 w-2 animate-pulse rounded-full bg-emerald-400" />
                      <span>{statusText}</span>
                      {!/dtk/.test(statusText) && busySeconds >= 2 && (
                        <span className="tabular-nums text-gray-500">· {busySeconds} dtk</span>
                      )}
                    </div>
                  </div>
                );
              })()}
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
                <label className="mb-1 block text-xs text-gray-400">Password Baru (min. 12 karakter)</label>
                <input
                  type={pwShow ? "text" : "password"}
                  autoComplete="new-password"
                  value={pwNew}
                  onChange={(e) => setPwNew(e.target.value)}
                  placeholder="Minimal 12 karakter"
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

      {showPackageInfoModal && user && user.role !== "admin" && (() => {
        const currentPkg =
          publicPackages.find((p) => p.code === user.package_code) || null;
        const activePkgName =
          user.package_name ||
          currentPkg?.name ||
          (user.package_code ? user.package_code : "Paket Gratis / Dasar");
        const activeBadge =
          PACKAGE_DISPLAY[user.package_code || ""]?.icon || "📦";

        return (
          <div
            className="fixed inset-0 z-50 flex items-center justify-center overflow-y-auto bg-black/80 p-3 sm:p-5"
            onClick={() => setShowPackageInfoModal(false)}
          >
            <div
              className="my-auto w-full max-w-3xl rounded-2xl border border-gray-800 bg-neutral-950 p-5 text-gray-100 shadow-2xl"
              onClick={(e) => e.stopPropagation()}
            >
              <div className="flex items-start justify-between gap-3 border-b border-gray-800 pb-3.5">
                <div>
                  <h2 className="text-base font-bold text-white">
                    ℹ️ Informasi Paket & Kuota Fasilitas
                  </h2>
                  <p className="mt-0.5 text-xs text-gray-400">
                    Rincian status paket aktif Anda beserta perbandingan kuota seluruh paket standar.
                  </p>
                </div>
                <button
                  type="button"
                  onClick={() => setShowPackageInfoModal(false)}
                  className="rounded-lg border border-gray-800 px-2.5 py-1 text-xs text-gray-300 hover:bg-gray-900"
                >
                  ✕ Tutup
                </button>
              </div>

              {/* Ringkasan Paket Aktif User */}
              <div className="mt-4 rounded-xl border border-emerald-500/25 bg-emerald-950/15 p-4">
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <div className="flex items-center gap-2">
                    <span className="text-xl leading-none">{activeBadge}</span>
                    <div>
                      <p className="text-xs text-gray-400">Paket Aktif Anda Saat Ini</p>
                      <p className="text-sm font-bold text-white">
                        {activePkgName}
                        {user.package_days_remaining != null && user.package_is_default === false && (
                          <span className="ml-2 rounded-full bg-emerald-500/15 px-2 py-0.5 text-[11px] font-medium text-emerald-300">
                            {user.package_days_remaining} hari tersisa
                          </span>
                        )}
                      </p>
                    </div>
                  </div>
                  <div className="text-right">
                    <p className="text-[11px] text-gray-400">Saldo Token Tersedia</p>
                    <p className="text-sm font-bold tabular-nums text-emerald-300">
                      {(quota?.topup_balance ?? 0).toLocaleString("id-ID")} token
                    </p>
                  </div>
                </div>

                {currentPkg && (
                  <div className="mt-3 grid grid-cols-2 gap-2 border-t border-emerald-500/20 pt-3 text-[11px] sm:grid-cols-3">
                    <div className="rounded-lg bg-black/50 px-2.5 py-2">
                      <span className="text-gray-400">Batas Token Harian</span>
                      <p className="mt-0.5 font-semibold text-white">
                        {currentPkg.daily_token_limit.toLocaleString("id-ID")} tok/hari
                      </p>
                    </div>
                    <div className="rounded-lg bg-black/50 px-2.5 py-2">
                      <span className="text-gray-400">Memori Permanen</span>
                      <p className="mt-0.5 font-semibold text-white">
                        {currentPkg.memory_limit} memori
                      </p>
                    </div>
                    <div className="rounded-lg bg-black/50 px-2.5 py-2">
                      <span className="text-gray-400">Dokumen RAG</span>
                      <p className="mt-0.5 font-semibold text-white">
                        Maks. {currentPkg.max_rag_files} file
                      </p>
                    </div>
                    <div className="rounded-lg bg-black/50 px-2.5 py-2">
                      <span className="text-gray-400">Ukuran Upload</span>
                      <p className="mt-0.5 font-semibold text-white">
                        Maks. {currentPkg.max_upload_mb} MB/file
                      </p>
                    </div>
                    <div className="rounded-lg bg-black/50 px-2.5 py-2">
                      <span className="text-gray-400">Otomasi Terjadwal</span>
                      <p className="mt-0.5 font-semibold text-white">
                        {currentPkg.max_automations > 0
                          ? `Maks. ${currentPkg.max_automations} tugas`
                          : "Tidak tersedia"}
                      </p>
                    </div>
                    <div className="rounded-lg bg-black/50 px-2.5 py-2">
                      <span className="text-gray-400">Bot Telegram</span>
                      <p className="mt-0.5 font-semibold text-white">
                        {currentPkg.telegram_access ? "Aktif" : "Tidak aktif"}
                      </p>
                    </div>
                  </div>
                )}
              </div>

              {/* Daftar Seluruh Paket Standar */}
              <div className="mt-4">
                <div className="mb-2 flex items-center justify-between">
                  <h3 className="text-xs font-semibold uppercase tracking-wider text-gray-400">
                    Daftar Paket Standar Tersedia
                  </h3>
                  {loadingPackages && (
                    <span className="text-[11px] text-gray-500">Memuat data paket...</span>
                  )}
                </div>

                {publicPackages.length === 0 && !loadingPackages ? (
                  <p className="rounded-xl border border-gray-800 bg-black/50 p-3 text-xs text-gray-400">
                    Data paket belum tersedia. Silakan buka halaman Top Up untuk melihat penawaran terbaru.
                  </p>
                ) : (
                  <div className="grid gap-3 sm:grid-cols-2">
                    {publicPackages.map((pkg) => {
                      const isCurrent = pkg.code === user.package_code && user.package_is_default === false;
                      const icon = PACKAGE_DISPLAY[pkg.code]?.icon || "📦";
                      const extraNotes = pkg.features_summary
                        ? pkg.features_summary
                            .split(String.fromCharCode(10))
                            .flatMap((line) => line.split(";"))
                            .map((s) => s.trim())
                            .filter(Boolean)
                        : [];

                      return (
                        <div
                          key={pkg.code}
                          className={`flex flex-col justify-between rounded-xl border p-3.5 ${
                            isCurrent
                              ? "border-emerald-500/50 bg-emerald-950/10"
                              : "border-gray-800 bg-black/60"
                          }`}
                        >
                          <div>
                            <div className="flex items-start justify-between gap-2">
                              <div>
                                <div className="flex flex-wrap items-center gap-1.5">
                                  <span className="text-base leading-none">{icon}</span>
                                  <span className="text-sm font-bold text-white">{pkg.name}</span>
                                  {pkg.badge_label && (
                                    <span className="rounded bg-amber-500/20 px-1.5 py-0.5 text-[10px] font-semibold text-amber-300">
                                      {pkg.badge_label}
                                    </span>
                                  )}
                                  {isCurrent && (
                                    <span className="rounded bg-emerald-500/20 px-1.5 py-0.5 text-[10px] font-semibold text-emerald-300">
                                      Aktif
                                    </span>
                                  )}
                                </div>
                                {pkg.description && (
                                  <p className="mt-1 text-[11px] text-gray-400">{pkg.description}</p>
                                )}
                              </div>
                              <div className="text-right shrink-0">
                                <p className="text-sm font-bold text-white">
                                  Rp {pkg.amount_idr.toLocaleString("id-ID")}
                                </p>
                                <p className="text-[10px] text-gray-400">
                                  / {pkg.duration_days} hari
                                </p>
                              </div>
                            </div>

                            <ul className="mt-3 space-y-1 border-t border-gray-800/80 pt-2.5 text-[11px] text-gray-300">
                              <li>• Total Token Top Up: <strong>{pkg.token_amount.toLocaleString("id-ID")} token</strong></li>
                              <li>• Batas Pemakaian Harian: <strong>{pkg.daily_token_limit.toLocaleString("id-ID")} token/hari</strong></li>
                              <li>• Memori Permanen: <strong>{pkg.memory_limit} item</strong> · RAG: <strong>{pkg.max_rag_files} file</strong></li>
                              <li>• Ukuran Upload Maksimal: <strong>{pkg.max_upload_mb} MB/file</strong></li>
                              <li>
                                • Otomasi: <strong>{pkg.max_automations > 0 ? `${pkg.max_automations} tugas` : "Tidak termasuk"}</strong> · Bot Telegram: <strong>{pkg.telegram_access ? "Ya" : "Tidak"}</strong>
                              </li>
                              {extraNotes.map((line, idx) => (
                                <li key={idx} className="text-gray-400">• {line}</li>
                              ))}
                            </ul>
                          </div>

                          <div className="mt-3 flex items-center justify-between border-t border-gray-800/80 pt-2.5 text-[11px]">
                            <span className="text-gray-400">
                              {pkg.available_slots != null
                                ? pkg.is_full
                                  ? "Kuota penuh"
                                  : `Sisa slot: ${pkg.available_slots}`
                                : "Slot terbuka"}
                            </span>
                            <Link
                              href="/topup"
                              onClick={() => setShowPackageInfoModal(false)}
                              className="rounded-lg border border-emerald-500/40 bg-emerald-950/30 px-3 py-1 font-semibold text-emerald-300 hover:bg-emerald-900/40"
                            >
                              {isCurrent ? "Perpanjang / Top Up" : "Pilih Paket →"}
                            </Link>
                          </div>
                        </div>
                      );
                    })}
                  </div>
                )}
              </div>
            </div>
          </div>
        );
      })()}
    </main>
  );
}