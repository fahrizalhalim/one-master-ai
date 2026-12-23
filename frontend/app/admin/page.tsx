"use client";

import { useCallback, useEffect, useState } from "react";
import { useRouter } from "next/navigation";
import { useAuth } from "@/app/auth-context";
import TelegramIcon from "@/app/telegram-icon";
import AutomationPanel from "./automation-panel";
import { AdminMonitoringOverviewCard } from "@/app/phase-workspace-panels";

const API_URL = process.env.NEXT_PUBLIC_API_URL || "";

type SystemOverview = {
  provider: unknown;
  embedding_engine: string;
  rag_chunks: number | null;
  rag_users: number | null;
  active_sessions: number | null;
  active_sessions_30d: number | null;
  login_attempts_1h: number | null;
  top_login_attempts_24h: Array<{ key_hash: string; count: number }>;
  semantic_cache: {
    enabled: boolean;
    ttl_hours: number;
    threshold: number;
    row_count: number | null;
  };
  storage_risk_users: Array<{
    user_id: string;
    email: string;
    status: string;
    upload_allowed?: boolean;
  }>;
  storage_risk_count: number | null;
  errors: string[];
};

type AdminUser = {
  id: string;
  email: string;
  full_name: string;
  profession: string;
  organization: string;
  role: string;
  status: string;
  is_active: boolean;
  created_at: string;
  package_name?: string;
  topup_balance?: number;
  last_login_at?: string | null;
};

type Stats = {
  total_users: number;
  active_users: number;
  total_conversations: number;
  total_messages: number;
  total_tokens: number;
};

type Skill = { name: string; instruction_file: string; chars: number };

type FreeProv = { configured: boolean; model: string; daily_limit: number; used: number; blocked_until_utc: string | null; cooldown: boolean };
type FreeStatus = { openrouter: FreeProv; groq: FreeProv };

type SumopodModelItem = { model_name: string; display_name: string; is_default: boolean; initial_tokens: number; used_tokens_since_calibration: number; remaining_tokens: number; tokens_calibrated: boolean; credit_calibrated: boolean; is_configured: boolean; calibrated_credit_usd: number; latest_key_spend_usd: number; spent_since_calibration_usd: number; remaining_credit_usd: number; calibrated_at: string; updated_at: string; };

type TokenRow = {
  user_id: string;
  email: string;
  full_name: string;
  role: string;
  prompt_tokens: number;
  completion_tokens: number;
  total_tokens: number;
  requests: number;
  topup_balance: number;
  daily_limit: number | null;
  daily_used: number;
  daily_remaining: number | null;
};

type TokenTransactionHistoryItem = {
  id: string;
  user_id: string;
  email: string;
  full_name: string;
  transaction_type: string;
  amount: number;
  balance_after: number;
  reference: string;
  reservation_id: string | null;
  description: string;
  created_at: string | null;
  amount_semantics: "actual_usage" | "balance_movement";
};

type TokenTransactionHistoryResponse = {
  items: TokenTransactionHistoryItem[];
  total: number;
  limit: number;
  offset: number;
};

type ReservationReview = {
  reservation_id: string;
  user_id: string;
  email: string;
  full_name: string;
  reservation_status: string;
  result_status: string | null;
  reserved_topup: number;
  reserved_daily: number;
  actual_tokens: number;
  prompt_tokens: number | null;
  completion_tokens: number | null;
  total_tokens: number | null;
  skill: string | null;
  assistant_message_id: string | null;
  result_preview: string | null;
  reference: string | null;
  description: string | null;
  created_at: string | null;
  expires_at: string | null;
  completed_at: string | null;
  result_created_at: string | null;
  is_expired?: boolean;
};

type TopUpAdminRequest = {
  id: string;
  package_code: string;
  amount_idr: number;
  token_amount: number;
  status: "pending" | "approved" | "rejected";
  admin_note: string;
  created_at: string | null;
  reviewed_at: string | null;
  user_id: string;
  user_name: string;
  user_email: string;
};

type AdminPackage = {
  id: string;
  code: string;
  name: string;
  description: string;
  price_idr: number;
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
  sort_order: number;
  is_active: boolean;
  qris_image: string | null;
  qris_image_url: string | null;
  has_qris: boolean;
};

type PackageForm = {
  code: string;
  name: string;
  description: string;
  price_idr: string;
  token_amount: string;
  daily_token_limit: string;
  duration_days: string;
  memory_limit: string;
  max_rag_files: string;
  max_upload_mb: string;
  max_automations: string;
  telegram_access: boolean;
  badge_label: string;
  features_summary: string;
  max_users: string;
  sort_order: string;
  is_active: boolean;
};

const STANDARD_PACKAGE_PRESETS: Record<string, Omit<PackageForm, "is_active">> = {
  starter: {
    code: "starter",
    name: "Starter",
    badge_label: "Pemula",
    price_idr: "17000",
    token_amount: "75000",
    daily_token_limit: "75000",
    duration_days: "7",
    memory_limit: "10",
    max_rag_files: "3",
    max_upload_mb: "5",
    max_automations: "0",
    telegram_access: true,
    max_users: "10",
    sort_order: "1",
    features_summary: "WebChat & Bot Telegram, 10 Memori Permanen, 3 Dokumen RAG (maks. 5 MB)",
    description: "Paket Starter ONE MASTER AI untuk kebutuhan harian ringan.",
  },
  regular: {
    code: "regular",
    name: "Reguler",
    badge_label: "Populer",
    price_idr: "25000",
    token_amount: "100000",
    daily_token_limit: "100000",
    duration_days: "7",
    memory_limit: "25",
    max_rag_files: "5",
    max_upload_mb: "10",
    max_automations: "1",
    telegram_access: true,
    max_users: "10",
    sort_order: "2",
    features_summary: "WebChat & Bot Telegram, 25 Memori Permanen, 5 Dokumen RAG (maks. 10 MB), Ekspor Dokumen",
    description: "Paket Reguler ONE MASTER AI untuk aktivitas akademik dan kerja rutin.",
  },
  professional: {
    code: "professional",
    name: "Profesional",
    badge_label: "Pro",
    price_idr: "50000",
    token_amount: "200000",
    daily_token_limit: "150000",
    duration_days: "14",
    memory_limit: "75",
    max_rag_files: "15",
    max_upload_mb: "15",
    max_automations: "5",
    telegram_access: true,
    max_users: "15",
    sort_order: "3",
    features_summary: "Semua Skill Spesialis, 75 Memori Permanen, 15 Dokumen RAG (maks. 15 MB), 5 Jadwal Automasi",
    description: "Paket Profesional ONE MASTER AI dengan kapasitas riset, dokumen, dan memori besar.",
  },
  business: {
    code: "business",
    name: "Bisnis",
    badge_label: "Terlengkap",
    price_idr: "100000",
    token_amount: "500000",
    daily_token_limit: "200000",
    duration_days: "21",
    memory_limit: "200",
    max_rag_files: "30",
    max_upload_mb: "20",
    max_automations: "15",
    telegram_access: true,
    max_users: "25",
    sort_order: "4",
    features_summary: "Akses Penuh & Prioritas, 200 Memori Permanen, 30 Dokumen RAG (maks. 20 MB), 15 Jadwal Automasi",
    description: "Paket Bisnis ONE MASTER AI untuk operasional intensif dan automasi skala penuh.",
  },
};

type TelegramCentralReviewItem = {
  update_id: number;
  user_id: string | null;
  email: string | null;
  full_name: string | null;
  telegram_user_id: number;
  status: string;
  error_code: string | null;
  created_at: string | null;
  updated_at: string | null;
};

type TelegramCentralUser = {
  user_id: string;
  email: string;
  full_name: string | null;
  telegram_user_id: number;
  telegram_username: string | null;
  link_is_active: boolean;
  user_status: string;
  user_is_active: boolean;
  linked_at: string | null;
};

type TelegramFollowupJobItem = {
  id: string;
  user_id: string;
  email: string | null;
  full_name: string | null;
  file_id: string;
  option_index: number;
  chosen: string;
  file_name: string;
  status: string;
  attempts: number;
  error_code: string | null;
  reservation_status: string | null;
  reservation_actual_tokens: number;
  retry_allowed: boolean;
  close_allowed: boolean;
  created_at: string | null;
  updated_at: string | null;
  completed_at: string | null;
};

type ProtectedAdminAction = {
  title: string;
  url: string;
  method: "POST" | "PATCH" | "DELETE";
  body: Record<string, unknown>;
  successMessage: string;
};

export default function AdminPage() {
  const { token, user, loading, logout } = useAuth();
  const router = useRouter();

  const [stats, setStats] = useState<Stats | null>(null);
  const [users, setUsers] = useState<AdminUser[]>([]);
  const [skills, setSkills] = useState<Skill[]>([]);
  const [tab, setTab] = useState<
  | "users"
  | "skills"
  | "tokens"
  | "pending"
  | "topups"
  | "packages"
  | "review"
  | "telegram-central"
  | "automation"
  | "system"
>("users");
  const [error, setError] = useState<string | null>(null);
  const [toast, setToast] = useState<string | null>(null);
  const [tokenRows, setTokenRows] = useState<TokenRow[]>([]);
  const [sumopodModels, setSumopodModels] = useState<SumopodModelItem[]>([]);
  const [syncingSumopod, setSyncingSumopod] = useState(false);
  const [calcOpen, setCalcOpen] = useState(false);
  const [calcTab, setCalcTab] = useState<"calibrate" | "margin">("calibrate");
  const [calcModel, setCalcModel] = useState("deepseek-v4-pro");
  const [calcDisplayName, setCalcDisplayName] = useState("");
  const [calcCurrency, setCalcCurrency] = useState<"USD" | "IDR">("USD");
  const [calcAmount, setCalcAmount] = useState("10");
  const [calcRateIdr, setCalcRateIdr] = useState("16500");
  const [calcPriceInPer1M, setCalcPriceInPer1M] = useState("0.28");
  const [calcPriceOutPer1M, setCalcPriceOutPer1M] = useState("1.10");
  const [calcInputSharePct, setCalcInputSharePct] = useState(70);
  const [calcMode, setCalcMode] = useState<"add" | "replace">("add");
  const [calcCreditMode, setCalcCreditMode] = useState<"add" | "replace" | "reset_zero">("add");
  const [calcManualTokens, setCalcManualTokens] = useState("");
  const [calcManualCreditUsd, setCalcManualCreditUsd] = useState("");
  const [pkgSimPriceIdr, setPkgSimPriceIdr] = useState("50000");
  const [pkgSimTokens, setPkgSimTokens] = useState("1500000");
  const [pkgSimTier2Pct, setPkgSimTier2Pct] = useState(30);
  const [freeModels, setFreeModels] = useState<FreeStatus | null>(null);
  const [transactionHistory, setTransactionHistory] =
    useState<TokenTransactionHistoryResponse>({
      items: [],
      total: 0,
      limit: 25,
      offset: 0,
    });
  const [historyUserId, setHistoryUserId] = useState("");
  const [historyType, setHistoryType] = useState("");
  const [historyOffset, setHistoryOffset] = useState(0);
  const [historyLoading, setHistoryLoading] = useState(false);
  const [historyError, setHistoryError] = useState<string | null>(null);
  const [selectedHistoryIds, setSelectedHistoryIds] = useState<string[]>([]);

  const [systemOverview, setSystemOverview] = useState<SystemOverview | null>(null);

const [telegramCentralReview, setTelegramCentralReview] =
  useState<TelegramCentralReviewItem[]>([]);
const [telegramCentralUsers, setTelegramCentralUsers] =
  useState<TelegramCentralUser[]>([]);
const [telegramFollowupJobs, setTelegramFollowupJobs] =
  useState<TelegramFollowupJobItem[]>([]);
const [telegramFollowupCounts, setTelegramFollowupCounts] =
  useState<Record<string, number>>({});
const [telegramCentralSection, setTelegramCentralSection] =
  useState<"users" | "monitoring" | "followup">("users");
  const [topupRequests, setTopupRequests] = useState<TopUpAdminRequest[]>([]);
  const [adminPackages, setAdminPackages] = useState<AdminPackage[]>([]);
  const [packageEditor, setPackageEditor] = useState<PackageForm | null>(null);
  const [editingPackageCode, setEditingPackageCode] = useState<string | null>(null);
  const [packageBusy, setPackageBusy] = useState(false);
  const [qrisFiles, setQrisFiles] = useState<Record<string, File | null>>({});
  const [reservationReviews, setReservationReviews] = useState<ReservationReview[]>([]);
  const [reviewFilter, setReviewFilter] = useState<"all" | "needs_review" | "expired" | "pending">("all");
  const [topupBusy, setTopupBusy] = useState<string | null>(null);
  const [proofUrl, setProofUrl] = useState<string | null>(null);
  const [proofType, setProofType] = useState("");
  const [proofBusy, setProofBusy] = useState<string | null>(null);
  const [theme, setTheme] = useState<"dark" | "light">("dark");
  const [infoMenuOpen, setInfoMenuOpen] = useState(false);
  const [pendingAdminAction, setPendingAdminAction] =
    useState<ProtectedAdminAction | null>(null);
  const [adminPassword, setAdminPassword] = useState("");
  const [adminActionBusy, setAdminActionBusy] = useState(false);
  const headers = useCallback(
    () => ({ Authorization: `Bearer ${token}` }),
    [token]
  );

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

  const load = useCallback(async () => {
    if (!token) return;
    try {
        const [s, u, k, tk, rv, tp, pk, tc, tu, tf, sm, sy] = await Promise.all([
fetch(`${API_URL}/api/v1/admin/stats`, { headers: headers() }),
        fetch(`${API_URL}/api/v1/admin/users`, { headers: headers() }),
        fetch(`${API_URL}/api/v1/admin/skills`, { headers: headers() }),
        fetch(`${API_URL}/api/v1/admin/tokens`, { headers: headers() }),
        fetch(`${API_URL}/api/v1/admin/reservations/review`, { headers: headers() }),
        fetch(`${API_URL}/api/v1/topup/admin/requests?status_filter=pending`, {
          headers: headers(),
        }),
        fetch(`${API_URL}/api/v1/topup/admin/packages`, {
          headers: headers(),
        }),

        fetch(`${API_URL}/api/v1/admin/telegram-central/review`, {
          headers: headers(),
        }),
        fetch(`${API_URL}/api/v1/admin/telegram-central/users`, {
          headers: headers(),
        }),
        fetch(`${API_URL}/api/v1/admin/telegram-central/followup-jobs`, {
          headers: headers(),
        }),
        fetch(`${API_URL}/api/v1/admin/sumopod-models`, {
          headers: headers(),
        }),
        fetch(`${API_URL}/api/v1/admin/system/overview`, {
          headers: headers(),
        }),
      ]);
      if (s.status === 403) {
        router.replace("/");
        return;
      }
      if (s.ok) setStats(await s.json());
      if (u.ok) setUsers(await u.json());
      if (k.ok) setSkills(await k.json());
      if (tk.ok) setTokenRows(await tk.json());
      if (sm.ok) {
        const smData = await sm.json();
        setSumopodModels(smData.models || []);
        fetch(`${API_URL}/api/v1/admin/free-models`, { headers: headers() }).then((r) => (r.ok ? r.json() : null)).then((d) => { if (d) setFreeModels(d); }).catch(() => {});
      }
      if (sy.ok) setSystemOverview(await sy.json());


if (tc.ok) {
  const centralData = await tc.json();
  setTelegramCentralReview(centralData.items || []);
}
if (tu.ok) {
  const centralUsersData = await tu.json();
  setTelegramCentralUsers(centralUsersData.items || []);
}
if (tf.ok) {
  const followupData = await tf.json();
  setTelegramFollowupJobs(followupData.items || []);
  setTelegramFollowupCounts(followupData.counts || {});
}
      if (rv.ok) {
        const reviewData = await rv.json();
        setReservationReviews(reviewData.items || []);
      }
      if (tp.ok) {
        const topupData = await tp.json();
        setTopupRequests(topupData.requests || []);
      }
      if (pk.ok) {
        const packageData = await pk.json();
        setAdminPackages(packageData.packages || []);
      }
    } catch {
      setError("Gagal memuat data admin.");
    }
  }, [token, headers, router]);

  const loadTokenHistory = useCallback(async () => {
    if (!token) return;

    setHistoryLoading(true);
    setHistoryError(null);

    try {
      const params = new URLSearchParams({
        limit: String(transactionHistory.limit),
        offset: String(historyOffset),
      });
      if (historyUserId) params.set("user_id", historyUserId);
      if (historyType) params.set("transaction_type", historyType);

      const response = await fetch(
        `${API_URL}/api/v1/admin/tokens/history?${params.toString()}`,
        { headers: headers() }
      );

      if (!response.ok) {
        throw new Error(`Gagal memuat riwayat transaksi (${response.status}).`);
      }

      setTransactionHistory(await response.json());
    } catch (err) {
      setHistoryError(
        err instanceof Error ? err.message : "Gagal memuat riwayat transaksi."
      );
    } finally {
      setHistoryLoading(false);
    }
  }, [
    token,
    headers,
    historyUserId,
    historyType,
    historyOffset,
    transactionHistory.limit,
  ]);

  useEffect(() => {
    if (tab === "tokens" && token) loadTokenHistory();
  }, [tab, token, loadTokenHistory]);
  useEffect(() => {
    const visibleIds = new Set(transactionHistory.items.map((item) => item.id));
    setSelectedHistoryIds((prev) => prev.filter((id) => visibleIds.has(id)));
  }, [transactionHistory.items]);

  useEffect(() => {
    if (!loading && !token) router.replace("/login");
  }, [loading, token, router]);

  useEffect(() => {
    if (token) load();
  }, [token, load]);

  useEffect(() => {
    if (!token || user?.role !== "admin") return;
    const timer = window.setInterval(() => load(), 30000);
    return () => window.clearInterval(timer);
  }, [token, user?.role, load]);

  // Tangkap error global (termasuk unhandled rejection dari load()) agar
  // halaman admin tidak crash total saat satu bagian gagal.
  useEffect(() => {
    const onUnhandledRejection = (ev: PromiseRejectionEvent) => {
      ev.preventDefault();
      setError("Terjadi kesalahan saat memuat data admin. Coba muat ulang halaman.");
    };
    const onError = (ev: ErrorEvent) => {
      ev.preventDefault();
      setError("Terjadi kesalahan saat memuat data admin. Coba muat ulang halaman.");
    };
    window.addEventListener("unhandledrejection", onUnhandledRejection);
    window.addEventListener("error", onError);
    return () => {
      window.removeEventListener("unhandledrejection", onUnhandledRejection);
      window.removeEventListener("error", onError);
    };
  }, [setError]);

  useEffect(() => {
    return () => {
      if (proofUrl) URL.revokeObjectURL(proofUrl);
    };
  }, [proofUrl]);

  function flash(msg: string) {
    setToast(msg);
    setTimeout(() => setToast(null), 2500);
  }

  function requestAdminPassword(action: ProtectedAdminAction) {
    setError(null);
    setAdminPassword("");
    setPendingAdminAction(action);
  }

  async function submitAdminPassword() {
    if (!pendingAdminAction || adminActionBusy) return;

    if (!adminPassword.trim()) {
      setError("Masukkan password login admin.");
      return;
    }

    setAdminActionBusy(true);
    setError(null);

    try {
      const res = await fetch(pendingAdminAction.url, {
        method: pendingAdminAction.method,
        headers: {
          ...headers(),
          "Content-Type": "application/json",
        },
        body: JSON.stringify({
          ...pendingAdminAction.body,
          admin_password: adminPassword,
        }),
      });

      const data = await res.json().catch(() => ({}));

      if (!res.ok) {
        setError(data.detail || "Tindakan admin gagal.");
        setAdminPassword("");
        return;
      }

      const successMessage =
        data.detail || pendingAdminAction.successMessage;

      setPendingAdminAction(null);
      setAdminPassword("");
      await load();
      if (tab === "tokens") {
        await loadTokenHistory();
      }
      flash(successMessage);
    } catch {
      setError("Tidak dapat menghubungi server.");
    } finally {
      setAdminActionBusy(false);
    }
  }

  function settleReservation(r: ReservationReview) {
    const maxInteger = 2_147_483_647;
    const prompt = r.prompt_tokens;
    const completion = r.completion_tokens;
    const total = r.total_tokens;

    if (
      !["pending", "needs_review"].includes(r.reservation_status) ||
      !["received", "needs_review"].includes(r.result_status || "") ||
      prompt === null ||
      completion === null ||
      total === null ||
      !Number.isSafeInteger(prompt) ||
      !Number.isSafeInteger(completion) ||
      !Number.isSafeInteger(total) ||
      prompt < 0 ||
      completion < 0 ||
      total <= 0 ||
      prompt > maxInteger ||
      completion > maxInteger ||
      total > maxInteger ||
      prompt + completion !== total ||
      !r.skill
    ) {
      setError("Bukti token belum memenuhi syarat settlement. Periksa status dan data token.");
      return;
    }

    const confirmed = window.confirm(
      `Setujui settlement reservasi untuk ${r.email}?\\n\\n` +
      `Token input: ${prompt.toLocaleString("id-ID")}\\n` +
      `Token output: ${completion.toLocaleString("id-ID")}\\n` +
      `Total pemakaian aktual: ${total.toLocaleString("id-ID")} token\\n\\n` +
      "Saldo reservasi akan disesuaikan berdasarkan pemakaian aktual. Tindakan ini tidak dapat dibatalkan."
    );

    if (!confirmed) return;

    requestAdminPassword({
      title: `Konfirmasi settlement ${total.toLocaleString("id-ID")} token untuk ${r.email}`,
      url: `${API_URL}/api/v1/admin/reservations/${r.reservation_id}/settle`,
      method: "POST",
      body: {},
      successMessage: `Settlement ${total.toLocaleString("id-ID")} token untuk ${r.email} berhasil.`,
    });
  }

  function settleReservationManual(r: ReservationReview) {
    const rawIn = window.prompt(`Masukkan jumlah Input Token (prompt) terverifikasi untuk ${r.email}:`, String(r.prompt_tokens ?? 0));
    if (rawIn === null) return;
    const rawOut = window.prompt(`Masukkan jumlah Output Token (completion) terverifikasi untuk ${r.email}:`, String(r.completion_tokens ?? 0));
    if (rawOut === null) return;
    const promptVal = Number(rawIn.trim());
    const completionVal = Number(rawOut.trim());
    if (!Number.isSafeInteger(promptVal) || promptVal < 0 || !Number.isSafeInteger(completionVal) || completionVal < 0 || promptVal + completionVal <= 0) {
      setError("Jumlah token input dan output harus bilangan bulat non-negatif dengan total > 0.");
      return;
    }
    const totalVal = promptVal + completionVal;
    requestAdminPassword({
      title: `Konfirmasi settlement manual ${totalVal.toLocaleString("id-ID")} token (${promptVal.toLocaleString("id-ID")} in + ${completionVal.toLocaleString("id-ID")} out) untuk ${r.email}`,
      url: `${API_URL}/api/v1/admin/reservations/${r.reservation_id}/settle`,
      method: "POST",
      body: { prompt_tokens: promptVal, completion_tokens: completionVal, skill: r.skill || "general" },
      successMessage: `Settlement manual ${totalVal.toLocaleString("id-ID")} token berhasil.`,
    });
  }

  function cancelReservationReview(r: ReservationReview) {
    const confirmed = window.confirm(
      `Kembalikan saldo cadangan ${r.reserved_topup.toLocaleString("id-ID")} token ke ${r.email}?\n\n` +
      `ID reservasi: ${r.reservation_id}\n` +
      "Saldo yang tertahan akan dikembalikan penuh ke wallet pengguna."
    );
    if (!confirmed) return;
    requestAdminPassword({
      title: `Konfirmasi refund ${r.reserved_topup.toLocaleString("id-ID")} token ke ${r.email}`,
      url: `${API_URL}/api/v1/admin/reservations/${r.reservation_id}/cancel`,
      method: "POST",
      body: {},
      successMessage: `Saldo ${r.reserved_topup.toLocaleString("id-ID")} token berhasil dikembalikan ke ${r.email}.`,
    });
  }

  function releaseExpiredReservations() {
    const expiredCount = reservationReviews.filter((item) => item.is_expired && !item.result_status).length;
    if (expiredCount === 0) {
      setError("Tidak ada reservasi pending kedaluwarsa tanpa hasil AI.");
      return;
    }
    requestAdminPassword({
      title: `Lepas ${expiredCount} reservasi pending kedaluwarsa dan kembalikan saldonya ke pengguna?`,
      url: `${API_URL}/api/v1/admin/reservations/release-expired`,
      method: "POST",
      body: {},
      successMessage: "Reservasi kedaluwarsa berhasil dilepas.",
    });
  }

  function dismissCancelledReservationReview(r: ReservationReview) {
    const confirmed = window.confirm(
      `Tutup dan arsipkan bukti hasil AI untuk ${r.email}?\n\n` +
      `ID reservasi: ${r.reservation_id}\n` +
      "Reservasi ini sudah berstatus cancelled (saldo cadangan telah dikembalikan). Tidak ada pemotongan saldo ulang."
    );
    if (!confirmed) return;
    requestAdminPassword({
      title: `Konfirmasi tutup & arsipkan antrean ${r.email}`,
      url: `${API_URL}/api/v1/admin/reservations/${r.reservation_id}/dismiss`,
      method: "POST",
      body: {},
      successMessage: `Antrean review token untuk ${r.email} berhasil ditutup dan diarsipkan.`,
    });
  }

  async function syncSumopodMeter() {
    if (syncingSumopod) return;
    setSyncingSumopod(true);
    setError("");
    try {
      const r = await fetch(`${API_URL}/api/v1/admin/sumopod-models/sync`, { method: "POST", headers: headers() });
      const d = await r.json().catch(() => ({}));
      if (!r.ok) {
        setError(d.detail || `Gagal sinkronisasi Sumopod (HTTP ${r.status}).`);
        return;
      }
      await load();
      const spendStr = typeof d.key_spend_usd === "number" ? ` (Key Spend: $${d.key_spend_usd.toFixed(4)})` : "";
      flash(`${d.detail || "Meteran Sumopod tersinkron."}${spendStr}`);
    } catch (err: any) {
      setError(`Gagal menghubungi server: ${err?.message || "network error"}`);
    } finally {
      setSyncingSumopod(false);
    }
  }

  function getPresetRatesForModel(modelName: string): { inRate: string; outRate: string } {
    const low = modelName.toLowerCase();
    if (low.includes("deepseek") || low.includes("pro")) {
      return { inRate: "0.28", outRate: "1.10" };
    }
    if (low.includes("claude") || low.includes("haiku")) {
      return { inRate: "0.80", outRate: "4.00" };
    }
    if (low.includes("gpt-4o")) {
      return { inRate: "2.50", outRate: "10.00" };
    }
    return { inRate: "0.01", outRate: "0.01" };
  }

  function calibrateSumopodModel(
    m = "",
    label = "",
    t = 1000000,
    u = 0,
    initialTab: "calibrate" | "margin" = "calibrate"
  ) {
    const selected =
      sumopodModels.find((item) => item.model_name === m) || sumopodModels[0];
    const targetName = (m || selected?.model_name || "deepseek-v4-pro").trim();
    const rates = getPresetRatesForModel(targetName);
    setCalcTab(initialTab);
    setCalcModel(targetName);
    setCalcDisplayName(label || selected?.display_name || targetName);
    setCalcPriceInPer1M(rates.inRate);
    setCalcPriceOutPer1M(rates.outRate);
    setCalcCurrency("USD");
    setCalcAmount("10");
    setCalcMode(t > 0 ? "add" : "replace");
    setCalcCreditMode(u < 0 ? "reset_zero" : u > 0 ? "add" : "replace");
    setCalcManualTokens("");
    setCalcManualCreditUsd("");
    setCalcOpen(true);
  }

  async function resetTokenBalance(r: TokenRow) {
    if (r.topup_balance < 0) {
      window.alert(
        `Saldo ${r.email} memiliki utang ${Math.abs(r.topup_balance).toLocaleString("id-ID")} token. Utang tidak dapat dihapus melalui reset saldo.`
      );
      return;
    }

    const confirmed = window.confirm(
      `Reset seluruh data token KHUSUS untuk ${r.email}?\n\n` +
      `• Permintaan, Input, Output & Total Token (${r.total_tokens.toLocaleString("id-ID")}) → 0\n` +
      `• Pemakaian Hari Ini (${r.daily_used.toLocaleString("id-ID")}) → 0\n` +
      `• Batas Harian & Sisa → 0\n` +
      `• Saldo Token (${r.topup_balance.toLocaleString("id-ID")}) → 0\n\n` +
      `Data pengguna lain tidak akan berubah.`
    );
    if (!confirmed) return;

    requestAdminPassword({
      title: `Konfirmasi reset saldo token ${r.email}`,
      url: `${API_URL}/api/v1/admin/tokens/${r.user_id}/reset-balance`,
      method: "POST",
      body: {},
      successMessage: `Saldo token ${r.email} berhasil direset.`,
    });
  }

  function toggleSelectHistoryItem(id: string) {
    setSelectedHistoryIds((prev) =>
      prev.includes(id) ? prev.filter((item) => item !== id) : [...prev, id]
    );
  }

  function toggleSelectAllHistory() {
    const pageIds = transactionHistory.items.map((item) => item.id);
    if (pageIds.length === 0) return;
    const allSelected = pageIds.every((id) => selectedHistoryIds.includes(id));
    if (allSelected) {
      setSelectedHistoryIds((prev) => prev.filter((id) => !pageIds.includes(id)));
    } else {
      setSelectedHistoryIds((prev) => Array.from(new Set([...prev, ...pageIds])));
    }
  }

  async function deleteSelectedTokenHistory() {
    if (selectedHistoryIds.length === 0) {
      setError("Pilih minimal satu riwayat transaksi token terlebih dahulu.");
      return;
    }

    const confirmed = window.confirm(
      `Hapus ${selectedHistoryIds.length} riwayat transaksi token terpilih?\n\n` +
      "Tindakan ini hanya menghapus catatan riwayat transaksi dan tidak mengubah saldo token pengguna."
    );
    if (!confirmed) return;

    requestAdminPassword({
      title: `Konfirmasi penghapusan ${selectedHistoryIds.length} riwayat transaksi token`,
      url: `${API_URL}/api/v1/admin/tokens/history/delete`,
      method: "POST",
      body: { transaction_ids: selectedHistoryIds },
      successMessage: `${selectedHistoryIds.length} riwayat transaksi token berhasil dihapus.`,
    });
    setSelectedHistoryIds([]);
  }

  async function deleteAllTokenHistory() {
    if (transactionHistory.total === 0) {
      setError("Tidak ada riwayat transaksi token untuk dihapus.");
      return;
    }

    const confirmed = window.confirm(
      `HAPUS SELURUH (${transactionHistory.total.toLocaleString("id-ID")}) riwayat transaksi token?\n\n` +
      "Semua catatan riwayat transaksi akan dihapus permanen. Saldo token pengguna tidak berubah."
    );
    if (!confirmed) return;

    requestAdminPassword({
      title: `Konfirmasi penghapusan SELURUH (${transactionHistory.total.toLocaleString("id-ID")}) riwayat transaksi token`,
      url: `${API_URL}/api/v1/admin/tokens/history/delete-all`,
      method: "POST",
      body: {},
      successMessage: "Seluruh riwayat transaksi token berhasil dihapus.",
    });
    setSelectedHistoryIds([]);
    setHistoryOffset(0);
  }

  async function addDailyTokenLimit(r: TokenRow) {
    const currentLimitLabel =
      r.daily_limit === null ? "Tanpa batas" : `${r.daily_limit.toLocaleString("id-ID")} token/hari`;
    const raw = window.prompt(
      `Jumlah penambahan batas token harian untuk ${r.email} (saat ini: ${currentLimitLabel}):`,
      "50000"
    );

    if (raw === null) return;

    const amount = Number(raw.trim());

    if (!Number.isSafeInteger(amount) || amount <= 0) {
      setError("Jumlah penambahan batas harian harus bilangan bulat positif yang valid.");
      return;
    }

    const nextLimit =
      r.daily_limit === null ? null : r.daily_limit + amount;

    const confirmed = window.confirm(
      `Tambahkan +${amount.toLocaleString("id-ID")} ke batas token harian ${r.email}?\n\n` +
      `Batas harian saat ini: ${currentLimitLabel}\n` +
      (nextLimit === null
        ? "Batas harian setelah penambahan: Tanpa batas"
        : `Batas harian setelah penambahan: ${nextLimit.toLocaleString("id-ID")} token/hari`)
    );

    if (!confirmed) return;

    requestAdminPassword({
      title: `Konfirmasi penambahan +${amount.toLocaleString("id-ID")} batas token harian untuk ${r.email}`,
      url: `${API_URL}/api/v1/admin/tokens/${r.user_id}/add-daily-limit`,
      method: "POST",
      body: { amount },
      successMessage: `Batas token harian ${r.email} berhasil ditambahkan.`,
    });
  }

  async function addTokenBalance(r: TokenRow) {
    const raw = window.prompt(
      `Jumlah token yang akan ditambahkan untuk ${r.email}:`,
      "100000"
    );

    if (raw === null) return;

    const amount = Number(raw.trim());

    if (!Number.isSafeInteger(amount) || amount <= 0) {
      setError("Jumlah token harus bilangan bulat positif yang valid.");
      return;
    }

    const confirmed = window.confirm(
      `Tambahkan ${amount.toLocaleString("id-ID")} token ke ${r.email}?\n\n` +
      `Saldo saat ini: ${r.topup_balance.toLocaleString("id-ID")} token.\n` +
      `Saldo setelah penambahan: ${(r.topup_balance + amount).toLocaleString("id-ID")} token.`
    );

    if (!confirmed) return;

    requestAdminPassword({
      title: `Konfirmasi penambahan ${amount.toLocaleString("id-ID")} token untuk ${r.email}`,
      url: `${API_URL}/api/v1/admin/tokens/${r.user_id}/add-balance`,
      method: "POST",
      body: { amount },
      successMessage: `Saldo token ${r.email} berhasil ditambahkan.`,
    });
  }

  async function toggleActive(u: AdminUser) {
    const nextActive = !u.is_active;

    requestAdminPassword({
      title: `Konfirmasi ${nextActive ? "mengaktifkan" : "menonaktifkan"} akun ${u.email}`,
      url: `${API_URL}/api/v1/admin/users/${u.id}/active`,
      method: "PATCH",
      body: { is_active: nextActive },
      successMessage: `${u.email} ${nextActive ? "diaktifkan" : "dinonaktifkan"}.`,
    });
  }

  async function toggleRole(u: AdminUser) {
    const newRole = u.role === "admin" ? "user" : "admin";

    requestAdminPassword({
      title: `Konfirmasi perubahan role ${u.email} menjadi ${newRole}`,
      url: `${API_URL}/api/v1/admin/users/${u.id}/role`,
      method: "PATCH",
      body: { role: newRole },
      successMessage: `Role ${u.email} berhasil diubah menjadi ${newRole}.`,
    });
  }

  function openNewPackage() {
    setEditingPackageCode(null);
    setPackageEditor({
      code: "",
      name: "",
      description: "",
      price_idr: "17000",
      token_amount: "75000",
      daily_token_limit: "75000",
      duration_days: "7",
      memory_limit: "10",
      max_rag_files: "3",
      max_upload_mb: "5",
      max_automations: "0",
      telegram_access: true,
      badge_label: "",
      features_summary: "WebChat & Bot Telegram, 10 Memori Permanen, 3 Dokumen RAG (maks. 5 MB)",
      max_users: "10",
      sort_order: String(adminPackages.length + 1),
      is_active: true,
    });
    setError(null);
  }

  function applyStandardPreset(presetKey: string) {
    const preset = STANDARD_PACKAGE_PRESETS[presetKey];
    if (!preset || !packageEditor) return;
    setPackageEditor({
      ...packageEditor,
      ...preset,
      code: editingPackageCode ? packageEditor.code : preset.code,
      is_active: packageEditor.is_active,
    });
    setError(null);
  }

  function openEditPackage(pkg: AdminPackage) {
    setEditingPackageCode(pkg.code);
    setPackageEditor({
      code: pkg.code,
      name: pkg.name,
      description: pkg.description || "",
      price_idr: String(pkg.price_idr),
      token_amount: String(pkg.token_amount),
      daily_token_limit: String(pkg.daily_token_limit),
      duration_days: String(pkg.duration_days),
      memory_limit: String(pkg.memory_limit ?? 10),
      max_rag_files: String(pkg.max_rag_files ?? 5),
      max_upload_mb: String(pkg.max_upload_mb ?? 10),
      max_automations: String(pkg.max_automations ?? 0),
      telegram_access: pkg.telegram_access ?? true,
      badge_label: pkg.badge_label || "",
      features_summary: pkg.features_summary || "",
      max_users: pkg.max_users === null ? "" : String(pkg.max_users),
      sort_order: String(pkg.sort_order),
      is_active: pkg.is_active,
    });
    setError(null);
  }

  async function savePackage(event: React.FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!packageEditor || packageBusy) return;

    const form = packageEditor;
    const positiveFields = [
      ["Harga paket", form.price_idr],
      ["Jumlah token", form.token_amount],
      ["Batas token harian", form.daily_token_limit],
      ["Masa aktif", form.duration_days],
      ["Memori didapat", form.memory_limit],
      ["Batas dokumen RAG", form.max_rag_files],
      ["Maksimal ukuran file", form.max_upload_mb],
    ] as const;

    for (const [label, raw] of positiveFields) {
      const value = Number(raw);
      if (!Number.isSafeInteger(value) || value <= 0) {
        setError(`${label} harus berupa bilangan bulat positif.`);
        return;
      }
    }

    const maxAutomations = Number(form.max_automations);
    if (!Number.isSafeInteger(maxAutomations) || maxAutomations < 0) {
      setError("Kuota automasi harus bilangan bulat nol atau lebih.");
      return;
    }

    const maxUsers = form.max_users.trim() === ""
      ? null
      : Number(form.max_users);

    if (
      maxUsers !== null &&
      (!Number.isSafeInteger(maxUsers) || maxUsers < 1)
    ) {
      setError("Kapasitas harus bilangan bulat minimal 1 atau dikosongkan untuk tanpa batas.");
      return;
    }

    const sortOrder = Number(form.sort_order);
    if (!Number.isSafeInteger(sortOrder) || sortOrder < 0) {
      setError("Urutan paket harus bilangan bulat nol atau lebih.");
      return;
    }

    if (!form.name.trim()) {
      setError("Standar nama paket wajib diisi.");
      return;
    }

    if (
      !editingPackageCode &&
      !/^[a-z0-9][a-z0-9_-]*$/.test(form.code)
    ) {
      setError("Kode paket hanya boleh berisi huruf kecil, angka, garis bawah, atau tanda hubung.");
      return;
    }

    const payload = {
      name: form.name.trim(),
      description: form.description.trim(),
      price_idr: Number(form.price_idr),
      token_amount: Number(form.token_amount),
      daily_token_limit: Number(form.daily_token_limit),
      duration_days: Number(form.duration_days),
      memory_limit: Number(form.memory_limit),
      max_rag_files: Number(form.max_rag_files),
      max_upload_mb: Number(form.max_upload_mb),
      max_automations: maxAutomations,
      telegram_access: form.telegram_access,
      badge_label: form.badge_label.trim(),
      features_summary: form.features_summary.trim(),
      max_users: maxUsers,
      sort_order: sortOrder,
      is_active: form.is_active,
    };

    setPackageBusy(true);
    setError(null);

    try {
      const res = await fetch(
        editingPackageCode
          ? `${API_URL}/api/v1/topup/admin/packages/${encodeURIComponent(editingPackageCode)}`
          : `${API_URL}/api/v1/topup/admin/packages`,
        {
          method: editingPackageCode ? "PATCH" : "POST",
          headers: {
            ...headers(),
            "Content-Type": "application/json",
          },
          body: JSON.stringify(
            editingPackageCode ? payload : { ...payload, code: form.code }
          ),
        }
      );

      const data = await res.json().catch(() => ({}));

      if (!res.ok) {
        setError(data.detail || "Gagal menyimpan paket.");
        return;
      }

      setPackageEditor(null);
      setEditingPackageCode(null);
      await load();
      flash(data.message || "Paket berhasil disimpan.");
    } catch {
      setError("Tidak dapat menghubungi server saat menyimpan paket.");
    } finally {
      setPackageBusy(false);
    }
  }

  async function uploadPackageQris(code: string) {
    const file = qrisFiles[code];
    if (!file || packageBusy) return;

    if (!["image/png", "image/jpeg"].includes(file.type)) {
      setError("QRIS harus berupa gambar PNG atau JPG.");
      return;
    }

    if (file.size <= 0 || file.size > 5 * 1024 * 1024) {
      setError("Ukuran gambar QRIS harus lebih dari 0 dan maksimal 5 MB.");
      return;
    }

    const body = new FormData();
    body.append("image", file);

    setPackageBusy(true);
    setError(null);

    try {
      const res = await fetch(
        `${API_URL}/api/v1/topup/admin/packages/${encodeURIComponent(code)}/qris`,
        {
          method: "POST",
          headers: headers(),
          body,
        }
      );

      const data = await res.json().catch(() => ({}));

      if (!res.ok) {
        setError(data.detail || "Gagal mengunggah QRIS.");
        return;
      }

      setQrisFiles((current) => ({ ...current, [code]: null }));
      await load();
      flash(data.message || "QRIS berhasil diunggah.");
    } catch {
      setError("Tidak dapat menghubungi server saat mengunggah QRIS.");
    } finally {
      setPackageBusy(false);
    }
  }

  async function togglePackage(pkg: AdminPackage) {
    const nextActive = !pkg.is_active;

    const confirmed = window.confirm(
      `${nextActive ? "Aktifkan" : "Nonaktifkan"} paket ${pkg.name}?\n\n` +
      (nextActive
        ? "Paket akan ditampilkan kembali jika QRIS tersedia."
        : "Paket tidak dapat dipilih oleh pelanggan baru. Riwayat transaksi dan pelanggan lama tidak dihapus.")
    );

    if (!confirmed || packageBusy) return;

    setPackageBusy(true);
    setError(null);

    try {
      const res = await fetch(
        `${API_URL}/api/v1/topup/admin/packages/${encodeURIComponent(pkg.code)}`,
        {
          method: "PATCH",
          headers: {
            ...headers(),
            "Content-Type": "application/json",
          },
          body: JSON.stringify({ is_active: nextActive }),
        }
      );

      const data = await res.json().catch(() => ({}));

      if (!res.ok) {
        setError(data.detail || "Gagal mengubah status paket.");
        return;
      }

      await load();
      flash(data.message || "Status paket berhasil diperbarui.");
    } catch {
      setError("Tidak dapat menghubungi server saat mengubah status paket.");
    } finally {
      setPackageBusy(false);
    }
  }

  async function removeUser(u: AdminUser) {
    requestAdminPassword({
      title: `HAPUS PERMANEN akun ${u.email}. Masukkan password login admin untuk melanjutkan.`,
      url: `${API_URL}/api/v1/admin/users/${u.id}`,
      method: "DELETE",
      body: {},
      successMessage: `Akun ${u.email} berhasil dihapus.`,
    });
  }

  async function resetPassword(u: AdminUser) {
    const newPw = window.prompt(
      `Password baru untuk ${u.email} (minimal 12 karakter):`
    );

    if (newPw === null) return;

    if (newPw.length < 12) {
      setError("Password baru minimal 12 karakter.");
      return;
    }

    requestAdminPassword({
      title: `Konfirmasi reset password akun ${u.email}`,
      url: `${API_URL}/api/v1/admin/users/${u.id}/reset-password`,
      method: "POST",
      body: { new_password: newPw },
      successMessage: `Password ${u.email} berhasil direset.`,
    });
  }

  async function _decideLegacy(u: AdminUser, decision: "approve" | "reject") {
    const res = await fetch(`${API_URL}/api/v1/admin/users/${u.id}/decision`, {
      method: "POST",
      headers: { ...headers(), "Content-Type": "application/json" },
      body: JSON.stringify({ decision }),
    });
    const data = await res.json();
    if (!res.ok) {
      setError(data.detail || "Gagal");
      return;
    }
    setUsers((list) =>
      list.map((x) => (x.id === u.id ? { ...x, status: data.status } : x))
    );
    flash(
      decision === "approve"
        ? `✅ ${u.email} DISETUJUI — bisa login & chat.`
        : `⛔ ${u.email} DITOLAK.`
    );
    load();
  }

  async function openTopupProof(request: TopUpAdminRequest) {
    setProofBusy(request.id);
    setError(null);

    try {
      const res = await fetch(
        `${API_URL}/api/v1/topup/admin/requests/${request.id}/proof`,
        { headers: headers() }
      );

      if (!res.ok) {
        const data = await res.json().catch(() => ({}));
        throw new Error(data.detail || "Gagal membuka bukti pembayaran.");
      }

      const blob = await res.blob();
      if (proofUrl) URL.revokeObjectURL(proofUrl);
      setProofType(res.headers.get("content-type") || blob.type);
      setProofUrl(URL.createObjectURL(blob));
    } catch (err) {
      setError(err instanceof Error ? err.message : "Gagal membuka bukti pembayaran.");
    } finally {
      setProofBusy(null);
    }
  }

  async function reviewTopup(
    request: TopUpAdminRequest,
    decision: "approved" | "rejected"
  ) {
    let note = "";

    if (decision === "approved") {
      if (!window.confirm(
        `Setujui Top Up ${request.user_email} sebesar ${request.token_amount.toLocaleString("id-ID")} token?`
      )) return;
    } else {
      const answer = window.prompt(
        `Alasan penolakan untuk ${request.user_email} (boleh dikosongkan):`
      );
      if (answer === null) return;
      note = answer;
    }

    setTopupBusy(request.id);
    setError(null);

    try {
      const res = await fetch(
        `${API_URL}/api/v1/topup/admin/requests/${request.id}/review`,
        {
          method: "POST",
          headers: {
            ...headers(),
            "Content-Type": "application/json",
          },
          body: JSON.stringify({
            decision,
            admin_note: note,
          }),
        }
      );

      const data = await res.json().catch(() => ({}));
      if (!res.ok) {
        throw new Error(data.detail || "Gagal memproses pengajuan Top Up.");
      }

      flash(data.message || "Pengajuan berhasil diproses.");
      await load();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Gagal memproses Top Up.");
    } finally {
      setTopupBusy(null);
    }
  }

  if (loading || !token || !user) {
    return (
      <main className="flex min-h-[100dvh] items-center justify-center bg-black text-gray-400">
        Memuat…
      </main>
    );
  }

  const isAdmin = user.role === "admin";

  return (
    <main className="min-h-[100dvh] overflow-x-hidden bg-black text-gray-100">
      {/* Header */}
      <header className="flex items-center justify-between gap-2 border-b border-gray-800 px-3 py-3 sm:px-6 sm:py-4">
        <h1 className="text-base font-bold sm:text-xl">👑 Panel SuperAdmin</h1>
        <div className="flex shrink-0 items-center gap-2">
          <a
            href="/"
            className="rounded-lg border border-gray-700 px-3 py-2 text-xs text-gray-300 hover:bg-gray-800 sm:px-4 sm:text-sm"
          >
            ← Chat
          </a>
          <div className="relative">
            <button
              type="button"
              onClick={() => setInfoMenuOpen((v) => !v)}
              title="Info & Pengaturan Tema"
              aria-label="Info & Pengaturan Tema"
              aria-expanded={infoMenuOpen}
              className="inline-flex h-8 w-8 shrink-0 items-center justify-center rounded-lg border border-gray-700 text-gray-300 transition-colors hover:bg-gray-800 hover:text-white"
            >
              <svg className="h-4 w-4" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round">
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

      {!isAdmin ? (
        <div className="mx-auto mt-24 max-w-md text-center">
          <p className="text-5xl">⛔</p>
          <p className="mt-4 text-gray-400">
            Halaman ini khusus administrator. Role Anda:{" "}
            <span className="text-gray-200">{user.role}</span>
          </p>
          <p className="mt-2 text-sm text-gray-500">
            Minta admin utama mengangkat role Anda melalui panel admin.
          </p>
        </div>
      ) : (
        <div className="mx-auto max-w-6xl space-y-3 px-3 py-4 sm:px-6 sm:py-6">
          {stats && (
            <div className="grid grid-cols-2 gap-2 sm:grid-cols-3 lg:grid-cols-5">
              <StatCard icon="👥" label="Total User" value={stats.total_users} />
              <StatCard icon="✅" label="User Aktif" value={stats.active_users} />
              <StatCard icon="💬" label="Percakapan" value={stats.total_conversations} />
              <StatCard icon="✉️" label="Total Pesan" value={stats.total_messages} />
              <StatCard icon="🎯" label="Total Token" value={stats.total_tokens} className="col-span-2 sm:col-span-1" />
            </div>
          )}

          <div className="rounded-xl border border-gray-800 bg-gray-900 p-3.5">
            <div className="flex items-center justify-between gap-2">
              <span className="text-xs font-semibold text-gray-200">🔋 Saldo & Meteran Sumopod</span>
              <div className="flex flex-wrap gap-1.5">
                <button type="button" onClick={() => calibrateSumopodModel(sumopodModels[0]?.model_name || "deepseek-v4-pro", sumopodModels[0]?.display_name || "", sumopodModels[0]?.remaining_tokens ?? 0, sumopodModels[0]?.remaining_credit_usd ?? 0, "calibrate")} className="rounded-md border border-amber-600/60 bg-amber-950/40 px-2.5 py-1 text-[11px] font-medium text-amber-200 hover:bg-amber-900/40">🧮 Kalkulator</button>
                <button type="button" disabled={syncingSumopod} onClick={syncSumopodMeter} className="rounded-md border border-emerald-700/60 bg-emerald-950/40 px-2 py-1 text-[11px] text-emerald-300 hover:bg-emerald-900/40 disabled:opacity-50">{syncingSumopod ? "⏳ Syncing..." : "🔄 Sync"}</button>
                <button type="button" onClick={() => calibrateSumopodModel("", "", 0, 0, "calibrate")} className="rounded-md border border-blue-600/60 bg-blue-950/40 px-2 py-1 text-[11px] text-blue-300">+ Model</button>
              </div>
            </div>
            <div className="mt-2.5 grid grid-cols-1 gap-3 sm:grid-cols-2">
              {sumopodModels.map((m) => {
                const isPro = m.model_name.toLowerCase().includes("pro") || m.model_name.toLowerCase().includes("deepseek");
                const tierTag = isPro ? "Tier 2 · Pro (>15k tok / /pro)" : "Tier 1 · Vision & Cache ($0,01/1M)";
                const tierCls = isPro ? "bg-purple-950/70 text-purple-300 border border-purple-700/50" : "bg-emerald-900/50 text-emerald-300";
                return (
                  <div key={m.model_name} className="rounded-lg border border-gray-800 bg-black/50 p-2.5">
                    <div className="flex flex-wrap items-center justify-between gap-1.5">
                      <div className="flex flex-wrap items-center gap-1.5">
                        <span className="font-mono text-xs font-bold text-white">{m.model_name}</span>
                        <span className={`rounded px-1.5 py-0.5 text-[10px] ${tierCls}`}>{tierTag}</span>
                      </div>
                      <button type="button" onClick={() => calibrateSumopodModel(m.model_name, m.display_name, m.remaining_tokens, m.remaining_credit_usd)} className="rounded border border-amber-700/60 bg-amber-950/30 px-2 py-0.5 text-[11px] text-amber-300">⚖️ Kalibrasi</button>
                    </div>
                    <div className="mt-1.5 flex items-end justify-between">
                      {m.tokens_calibrated ? (
                        <p className={`text-lg font-bold ${m.remaining_tokens <= 0 ? "text-red-400" : isPro ? "text-purple-300" : "text-emerald-300"}`}>{m.remaining_tokens.toLocaleString("id-ID")} <span className="text-xs font-normal text-gray-400">tok</span></p>
                      ) : (
                        <p className="text-sm font-semibold text-gray-400">Token: Belum dikalibrasi</p>
                      )}
                      <div className="text-right text-[11px] text-gray-400">
                        <p>Key: ${m.latest_key_spend_usd.toFixed(4)}</p>
                        <p>{m.credit_calibrated ? `Kredit: $${m.remaining_credit_usd.toFixed(4)}` : "Kredit: Belum dikalibrasi"}</p>
                      </div>
                    </div>
                    <div className="mt-1.5 flex justify-between border-t border-gray-800 pt-1 text-[10px] text-gray-400">
                      <span>Awal: {m.initial_tokens.toLocaleString("id-ID")}</span>
                      <span>Pakai: {m.used_tokens_since_calibration.toLocaleString("id-ID")}</span>
                    </div>
                  </div>
                );
              })}
            </div>
          </div>

          <div className="rounded-xl border border-gray-800 bg-gray-900 p-3.5">
            <div className="flex items-center justify-between gap-2">
              <div className="flex items-center gap-2">
                <span className="text-xs font-semibold text-gray-200">🆓 Meteran 2 Model Gratis (Chat Harian)</span>
                <span className="hidden rounded bg-gray-800 px-2 py-0.5 text-[10px] text-gray-400 sm:inline">Reset 09:00 WIT</span>
              </div>
              <button type="button" onClick={() => load()} className="rounded-md border border-sky-700/60 bg-sky-950/40 px-2.5 py-1 text-[11px] text-sky-300 hover:bg-sky-900/40">🔄 Refresh</button>
            </div>
            <div className="mt-2.5 grid grid-cols-1 gap-3 sm:grid-cols-2">
              {(["groq", "openrouter"] as const).map((prov) => {
                const info = freeModels?.[prov];
                const isOr = prov === "openrouter";
                const limit = Math.max(1, info?.daily_limit ?? (isOr ? 48 : 950));
                const used = info?.used ?? 0;
                const rem = Math.max(0, limit - used);
                const pct = Math.min(100, Math.round((used / limit) * 100));
                const blk = Boolean(info?.blocked_until_utc) || rem === 0;
                const cd = Boolean(info?.cooldown);
                const cfg = Boolean(info?.configured);
                const badge = !cfg ? "Belum Diset" : blk ? "Limit Habis" : cd ? "Cooldown" : isOr ? "Tier 0B · Cadangan Teks" : "Tier 0A · Utama Teks";
                const bCls = !cfg ? "bg-gray-800 text-gray-400" : blk ? "border border-red-800/60 bg-red-950/80 text-red-300" : cd ? "border border-amber-800/60 bg-amber-950/80 text-amber-300" : isOr ? "bg-emerald-900/50 text-emerald-300" : "bg-sky-900/50 text-sky-300";
                const barCls = blk ? "bg-red-500" : pct >= 80 ? "bg-amber-400" : isOr ? "bg-emerald-400" : "bg-sky-400";
                return (
                  <div key={prov} className="rounded-lg border border-gray-800 bg-black/50 p-3">
                    <div className="flex items-center justify-between gap-2">
                      <span className="text-xs font-semibold text-gray-200">{isOr ? "2. OpenRouter (:free)" : "1. Groq (Utama Teks)"}</span>
                      <span className={`rounded px-2 py-0.5 text-[10px] font-medium ${bCls}`}>{badge}</span>
                    </div>
                    <p className="mt-1 truncate font-mono text-[11px] text-gray-400">{info?.model || (isOr ? "google/gemma-4-26b-a4b-it:free" : "openai/gpt-oss-120b")}</p>
                    <div className="mt-2 flex items-baseline justify-between">
                      <p className={`text-lg font-bold ${blk ? "text-red-400" : isOr ? "text-emerald-300" : "text-sky-300"}`}>{rem.toLocaleString("id-ID")} <span className="text-xs font-normal text-gray-400">/ {limit.toLocaleString("id-ID")} req tersisa</span></p>
                      <span className="text-[11px] text-gray-400">{pct}%</span>
                    </div>
                    <div className="mt-1.5 h-1.5 w-full overflow-hidden rounded-full bg-gray-800"><div className={`h-full transition-all ${barCls}`} style={{ width: `${pct}%` }} /></div>
                    <div className="mt-2 flex justify-between border-t border-gray-800/80 pt-1.5 text-[10px] text-gray-400">
                      <span>Terpakai hari ini: {used.toLocaleString("id-ID")} req</span>
                      <span>{isOr ? "Fallback Teks <= 15.000 tok" : "Teks <= 6.500 tok"}</span>
                    </div>
                  </div>
                );
              })}
            </div>
          </div>

          {/* Tabs */}
          <div className="mt-5 flex max-w-full gap-2 overflow-x-auto rounded-xl bg-gray-900 p-2 text-sm">
            <button
              onClick={() => setTab("topups")}
              className={`relative min-w-max shrink-0 rounded-lg px-3 py-3 font-medium ${
                tab === "topups" ? "bg-blue-600" : "text-gray-400"
              }`}
            >
              💳 Pembayaran
              {topupRequests.length > 0 && (
                <span className="absolute -top-1 -right-1 flex h-5 min-w-5 items-center justify-center rounded-full bg-red-500 px-1 text-xs text-white">
                  {topupRequests.length}
                </span>
              )}
            </button>
            <button
              onClick={() => setTab("packages")}
              className={`min-w-max shrink-0 rounded-lg px-3 py-3 font-medium ${
                tab === "packages" ? "bg-blue-600" : "text-gray-400"
              }`}
            >
              📦 Paket
            </button>
            <button
              onClick={() => setTab("users")}
              className={`min-w-max shrink-0 rounded-lg px-3 py-3 font-medium ${
                tab === "users" ? "bg-blue-600" : "text-gray-400"
              }`}
            >
              👥 Pengguna
            </button>
            <button
              onClick={() => setTab("system")}
              className={`relative min-w-max shrink-0 rounded-lg px-3 py-3 font-medium ${
                tab === "system" ? "bg-blue-600" : "text-gray-400"
              }`}
            >
              🛡 Sistem
            </button>
              <button
                onClick={() => setTab("telegram-central")}
                className={`relative min-w-max shrink-0 rounded-lg px-3 py-3 font-medium ${
                  tab === "telegram-central" ? "bg-blue-600" : "text-gray-400"
                }`}
              >
                <span className="flex items-center gap-2">
                  <TelegramIcon size={18} />
                  Telegram Pusat
                </span>

                {telegramCentralReview.length > 0 && (
                  <span className="absolute -top-1 -right-1 flex h-5 min-w-5 items-center justify-center rounded-full bg-amber-500 px-1 text-xs text-black">
                    {telegramCentralReview.length}
                  </span>
                )}
              </button>

            <button
              onClick={() => setTab("tokens")}
              className={`min-w-max shrink-0 rounded-lg px-3 py-3 font-medium ${
                tab === "tokens" ? "bg-blue-600" : "text-gray-400"
              }`}
            >
              🎯 Token
            </button>

            <button
              onClick={() => setTab("review")}
              className={`relative min-w-max shrink-0 rounded-lg px-3 py-3 font-medium ${
                tab === "review" ? "bg-blue-600" : "text-gray-400"
              }`}
            >
              🛡️ Review Token
              {reservationReviews.length > 0 && (
                <span className="absolute -top-1 -right-1 flex h-5 min-w-5 items-center justify-center rounded-full bg-amber-500 px-1 text-xs text-black">
                  {reservationReviews.length}
                </span>
              )}
            </button>
            <button
              onClick={() => setTab("skills")}
              className={`min-w-max shrink-0 rounded-lg px-3 py-3 font-medium ${
                tab === "skills" ? "bg-blue-600" : "text-gray-400"
              }`}
            >
              🧩 Skill
            </button>
            <button
              onClick={() => setTab("automation")}
              className={`min-w-max shrink-0 rounded-lg px-3 py-3 font-medium ${
                tab === "automation" ? "bg-blue-600" : "text-gray-400"
              }`}
            >
              ⚙️ Automation
            </button>
               </div>

          {token && (
            <AdminMonitoringOverviewCard
              token={token}
              reviewTokenCount={reservationReviews.length}
              onNavigateTab={(targetTab) => setTab(targetTab)}
              onActionNotice={(msg, isErr) => {
                if (isErr) {
                  setError(msg);
                  setToast(null);
                } else {
                  setToast(msg);
                  setError(null);
                }
              }}
            />
          )}

        {error && (
            <p className="mt-4 rounded-lg bg-red-900/40 px-3 py-2 text-sm text-red-300">
              {error}
            </p>
          )}
          {toast && (
            <p className="mt-4 rounded-lg bg-emerald-900/40 px-3 py-2 text-sm text-emerald-300">
              {toast}
            </p>
          )}

          {/* Tab persetujuan pendaftaran */}
          {tab === "system" && (
            <ErrorBoundary>
              <SystemOverviewSection data={systemOverview} onRefresh={load} />
            </ErrorBoundary>
          )}

{/* Monitoring Telegram Pusat */}
{tab === "telegram-central" && (
  <div className="mt-6 space-y-4">
    <div className="flex flex-wrap gap-2">
      <button
        onClick={() => setTelegramCentralSection("users")}
        className={`rounded-lg px-4 py-2 text-sm font-medium ${
          telegramCentralSection === "users"
            ? "bg-blue-600 text-white"
            : "bg-gray-800 text-gray-300"
        }`}
      >
        Pengguna Terhubung ({telegramCentralUsers.length})
      </button>
      <button
        onClick={() => setTelegramCentralSection("monitoring")}
        className={`rounded-lg px-4 py-2 text-sm font-medium ${
          telegramCentralSection === "monitoring"
            ? "bg-blue-600 text-white"
            : "bg-gray-800 text-gray-300"
        }`}
      >
        Monitoring Pesan ({telegramCentralReview.length})
      </button>
      <button
        onClick={() => setTelegramCentralSection("followup")}
        className={`rounded-lg px-4 py-2 text-sm font-medium ${
          telegramCentralSection === "followup"
            ? "bg-blue-600 text-white"
            : "bg-gray-800 text-gray-300"
        }`}
      >
        Antrean Follow-up ({telegramFollowupJobs.length})
      </button>
    </div>

    {telegramCentralSection === "users" ? (
      <div className="space-y-4">
        <div className="flex flex-wrap items-center justify-between gap-3">
          <div>
            <h2 className="text-lg font-semibold">
              Pengguna Telegram Terhubung
            </h2>
            <p className="text-sm text-gray-400">
              Daftar akun OM.AI yang memiliki identitas Telegram terhubung.
            </p>
          </div>
          <button
            onClick={load}
            className="rounded-lg bg-gray-700 px-3 py-2 text-xs hover:bg-gray-600"
          >
            ↻ Muat Ulang
          </button>
        </div>

        <div className="rounded-xl border border-gray-800 bg-gray-900 p-4">
          <p className="text-sm text-gray-400">Total pengguna terhubung</p>
          <p className="mt-1 text-2xl font-bold">
            {telegramCentralUsers.length}
          </p>
        </div>

        {telegramCentralUsers.length === 0 ? (
          <div className="rounded-xl border border-gray-800 bg-gray-900 p-8 text-center text-gray-400">
            Belum ada pengguna Telegram yang terhubung.
          </div>
        ) : (
          <div className="space-y-3">
            {telegramCentralUsers.map((item) => (
              <div
                key={item.user_id}
                className="rounded-xl border border-gray-800 bg-gray-900 p-4"
              >
                <div className="flex flex-wrap items-start justify-between gap-3">
                  <div>
                    <p className="font-semibold">
                      {item.full_name || "Nama tidak tersedia"}
                    </p>
                    <p className="text-sm text-gray-400">{item.email}</p>
                  </div>
                  <span className={`rounded-full px-3 py-1 text-xs ${
                    item.link_is_active && item.user_is_active &&
                    item.user_status === "active"
                      ? "bg-emerald-900/50 text-emerald-300"
                      : "bg-amber-900/50 text-amber-300"
                  }`}>
                    {item.link_is_active ? "Terhubung" : "Tidak aktif"}
                  </span>
                </div>

                <div className="mt-3 grid gap-2 text-sm sm:grid-cols-2">
                  <div>
                    <span className="text-gray-500">Telegram:</span>{" "}
                    <span className="text-gray-300">
                      {item.telegram_username
                        ? `@${item.telegram_username.replace(/^@/, "")}`
                        : "Username tidak tersedia"}
                    </span>
                  </div>
                  <div>
                    <span className="text-gray-500">Telegram ID:</span>{" "}
                    <span className="text-gray-300">
                      {item.telegram_user_id}
                    </span>
                  </div>
                  <div>
                    <span className="text-gray-500">Status akun OM.AI:</span>{" "}
                    <span className="text-gray-300">
                      {item.user_status} / {item.user_is_active ? "Aktif" : "Nonaktif"}
                    </span>
                  </div>
                  <div>
                    <span className="text-gray-500">Tanggal pengaitan:</span>{" "}
                    <span className="text-gray-300">
                      {item.linked_at
                        ? new Date(item.linked_at).toLocaleString("id-ID")
                        : "—"}
                    </span>
                  </div>
                </div>
              </div>
            ))}
          </div>
        )}
      </div>
    ) : telegramCentralSection === "followup" ? (
      <div className="space-y-4">
        <div className="flex flex-wrap items-center justify-between gap-3">
          <div>
            <h2 className="text-lg font-semibold">
              Antrean Tindak Lanjut File Telegram
            </h2>
            <p className="text-sm text-gray-400">
              Job pasca-upload yang diproses di latar belakang. Retry hanya
              tersedia bila belum ada reservasi tercatat agar tidak menagih ganda.
            </p>
          </div>
          <button
            onClick={load}
            className="rounded-lg bg-gray-700 px-3 py-2 text-xs hover:bg-gray-600"
          >
            ↻ Muat Ulang
          </button>
        </div>

        <div className="grid gap-3 sm:grid-cols-2 lg:grid-cols-5">
          {(["pending", "processing", "completed", "failed", "needs_review"] as const).map(
            (statusKey) => (
              <div
                key={statusKey}
                className="rounded-xl border border-gray-800 bg-gray-900 p-4"
              >
                <p className="text-xs uppercase tracking-wide text-gray-500">
                  {statusKey.replaceAll("_", " ")}
                </p>
                <p className="mt-1 text-2xl font-bold">
                  {telegramFollowupCounts[statusKey] || 0}
                </p>
              </div>
            )
          )}
        </div>

        {telegramFollowupJobs.length === 0 ? (
          <div className="rounded-xl border border-gray-800 bg-gray-900 p-8 text-center text-gray-400">
            Belum ada job tindak lanjut file.
          </div>
        ) : (
          <div className="space-y-3">
            {telegramFollowupJobs.map((job) => (
              <div
                key={job.id}
                className="rounded-xl border border-gray-800 bg-gray-900 p-4"
              >
                <div className="flex flex-wrap items-start justify-between gap-3">
                  <div>
                    <p className="font-semibold">
                      {job.full_name || "Nama tidak tersedia"}
                    </p>
                    <p className="text-sm text-gray-400">
                      {job.email || "Email tidak tersedia"}
                    </p>
                  </div>
                  <span
                    className={`rounded-full px-3 py-1 text-xs font-medium ${
                      job.status === "completed"
                        ? "bg-emerald-900/50 text-emerald-300"
                        : job.status === "failed" || job.status === "needs_review"
                          ? "bg-amber-900/50 text-amber-300"
                          : "bg-blue-900/50 text-blue-300"
                    }`}
                  >
                    {job.status.replaceAll("_", " ")}
                  </span>
                </div>

                <div className="mt-3 grid gap-2 text-sm sm:grid-cols-2">
                  <div>
                    <span className="text-gray-500">Job ID:</span>{" "}
                    <span className="break-all text-gray-300">{job.id}</span>
                  </div>
                  <div>
                    <span className="text-gray-500">Tindakan:</span>{" "}
                    <span className="text-gray-300">{job.chosen || "—"}</span>
                  </div>
                  <div>
                    <span className="text-gray-500">File:</span>{" "}
                    <span className="text-gray-300">
                      {job.file_name || job.file_id} (opsi {job.option_index})
                    </span>
                  </div>
                  <div>
                    <span className="text-gray-500">Error:</span>{" "}
                    <span className="text-gray-300">{job.error_code || "—"}</span>
                  </div>
                  <div>
                    <span className="text-gray-500">Reservasi:</span>{" "}
                    <span className="text-gray-300">
                      {job.reservation_status
                        ? `${job.reservation_status} (${job.reservation_actual_tokens} token)`
                        : "belum ada"}
                    </span>
                  </div>
                  <div>
                    <span className="text-gray-500">Percobaan / Waktu:</span>{" "}
                    <span className="text-gray-300">
                      {job.attempts}× ·{" "}
                      {job.updated_at
                        ? new Date(job.updated_at).toLocaleString("id-ID")
                        : "—"}
                    </span>
                  </div>
                </div>

                {(job.retry_allowed || job.close_allowed) && (
                  <div className="mt-4 flex flex-wrap items-center justify-end gap-2 border-t border-gray-800 pt-3">
                    {job.retry_allowed && (
                      <button
                        onClick={() =>
                          requestAdminPassword({
                            title:
                              `Jadwalkan ulang job tindak lanjut ${job.id}? ` +
                              "Backend memeriksa reservasi lebih dulu agar tidak menagih ulang.",
                            url:
                              `${API_URL}/api/v1/admin/telegram-central/followup-jobs/` +
                              `${job.id}/retry`,
                            method: "POST",
                            body: {},
                            successMessage: "Job tindak lanjut dijadwalkan ulang.",
                          })
                        }
                        className="rounded-lg bg-amber-600 px-4 py-2 text-xs font-semibold text-white hover:bg-amber-500"
                      >
                        ↻ Retry Job
                      </button>
                    )}
                    {job.close_allowed && (
                      <button
                        onClick={() =>
                          requestAdminPassword({
                            title:
                              `Tutup job tindak lanjut ${job.id} (${job.error_code || job.status})? ` +
                              "Reservasi pending tanpa hasil akan dilepaskan otomatis.",
                            url:
                              `${API_URL}/api/v1/admin/telegram-central/followup-jobs/` +
                              `${job.id}/close`,
                            method: "POST",
                            body: {},
                            successMessage: `Job ${job.id} berhasil ditutup.`,
                          })
                        }
                        className="rounded-lg border border-gray-700 bg-gray-800 px-3.5 py-2 text-xs font-semibold text-gray-200 hover:border-red-700 hover:bg-red-950/60 hover:text-red-200"
                      >
                        ✕ Tutup Job
                      </button>
                    )}
                  </div>
                )}
              </div>
            ))}
          </div>
        )}
      </div>
    ) : (
      <>
    <div className="flex flex-wrap items-center justify-between gap-3">
      <div>
        <h2 className="text-lg font-semibold">
          Monitoring Telegram Pusat
        </h2>
        <p className="text-sm text-gray-400">
          Pemeriksaan pengiriman pesan dan pemulihan jawaban Telegram.
        </p>
      </div>

      <button
        onClick={load}
        className="rounded-lg bg-gray-700 px-3 py-2 text-xs hover:bg-gray-600"
      >
        ↻ Muat Ulang
      </button>
    </div>

    <div className="rounded-xl border border-gray-800 bg-gray-900 p-4">
      <p className="text-sm text-gray-400">
        Total kasus yang perlu diperiksa
      </p>
      <p className="mt-1 text-2xl font-bold">
        {telegramCentralReview.length}
      </p>
    </div>

    {telegramCentralReview.length === 0 ? (
      <div className="rounded-xl border border-gray-800 bg-gray-900 p-8 text-center text-gray-400">
        <p className="text-2xl">✅</p>
        <p className="mt-2 font-medium">
          Tidak ada kasus Telegram yang perlu diperiksa.
        </p>
      </div>
    ) : (
      <div className="space-y-3">
        {telegramCentralReview.map((item) => {
          const retryAllowed =
            (item.status === "needs_review" &&
              [
                "chat_result_uncertain",
                "chat_processing_uncertain",
              ].includes(item.error_code || "")) ||
            (item.status === "reply_pending" &&
              item.error_code === "telegram_send_failed");

          const recoveryAllowed =
            item.status === "needs_review" &&
            item.error_code === "reservation_or_user_missing";

          const manualOnly =
            item.status === "needs_review" && !retryAllowed && !recoveryAllowed;

          return (
            <div
              key={item.update_id}
              className="rounded-xl border border-gray-800 bg-gray-900 p-4"
            >
              <div className="flex flex-wrap items-start justify-between gap-3">
                <div>
                  <p className="font-semibold">
                    {item.full_name || "Nama tidak tersedia"}
                  </p>
                  <p className="text-sm text-gray-400">
                    {item.email || "Email tidak tersedia"}
                  </p>
                </div>

                <span
                  className={`rounded-full px-3 py-1 text-xs font-medium ${
                    manualOnly
                      ? "bg-red-900/50 text-red-300"
                      : recoveryAllowed || retryAllowed
                        ? "bg-amber-900/50 text-amber-300"
                        : "bg-gray-800 text-gray-300"
                  }`}
                >
                  {manualOnly
                    ? "Pemeriksaan Manual"
                    : recoveryAllowed
                      ? "Perlu Recovery Terverifikasi"
                      : retryAllowed
                        ? "Dapat Dipulihkan"
                        : item.status === "reply_pending"
                          ? "Menunggu Kirim Ulang"
                          : "Sedang Diproses"}
                </span>
              </div>

              <div className="mt-3 grid gap-2 text-sm sm:grid-cols-2">
                <div>
                  <span className="text-gray-500">Update ID:</span>{" "}
                  <span className="text-gray-300">{item.update_id}</span>
                </div>
                <div>
                  <span className="text-gray-500">Telegram ID:</span>{" "}
                  <span className="text-gray-300">{item.telegram_user_id}</span>
                </div>
                <div>
                  <span className="text-gray-500">Status:</span>{" "}
                  <span className="text-gray-300">{item.status}</span>
                </div>
                <div>
                  <span className="text-gray-500">Error:</span>{" "}
                  <span className="text-gray-300">{item.error_code || "—"}</span>
                </div>
                <div>
                  <span className="text-gray-500">Dibuat:</span>{" "}
                  <span className="text-gray-300">
                    {item.created_at
                      ? new Date(item.created_at).toLocaleString("id-ID")
                      : "—"}
                  </span>
                </div>
                <div>
                  <span className="text-gray-500">Diperbarui:</span>{" "}
                  <span className="text-gray-300">
                    {item.updated_at
                      ? new Date(item.updated_at).toLocaleString("id-ID")
                      : "—"}
                  </span>
                </div>
              </div>

              {manualOnly && (
                <div className="mt-3 rounded-lg border border-red-800/50 bg-red-950/30 p-3 text-xs text-red-300">
                  Kasus ini memerlukan pemeriksaan manual. Pengiriman
                  sebelumnya mungkin sudah diterima pengguna; jangan kirim
                  ulang otomatis untuk mencegah pesan ganda.
                </div>
              )}

              {recoveryAllowed && (
                <div className="mt-3 rounded-lg border border-amber-700/50 bg-amber-950/20 p-3">
                  <p className="text-sm font-medium text-amber-300">
                    Jawaban AI tersimpan menunggu pemulihan
                  </p>
                  <p className="mt-1 text-xs text-gray-300">
                    Backend akan memverifikasi kepemilikan akun, link Telegram,
                    pesan assistant, reservasi, dan settlement sebelum mengirim
                    jawaban yang sudah tersimpan. Tindakan ini tidak menjalankan
                    AI dan tidak melakukan penagihan token ulang.
                  </p>
                  <button
                    onClick={() =>
                      requestAdminPassword({
                        title:
                          `Pulihkan jawaban tersimpan untuk Update ID ${item.update_id}. ` +
                          "Backend akan memvalidasi bukti reservasi, settlement, pesan, dan kepemilikan sebelum mengirim.",
                        url:
                          `${API_URL}/api/v1/admin/telegram-central/` +
                          `${item.update_id}/recover-saved-reply`,
                        method: "POST",
                        body: {},
                        successMessage: "Recovery jawaban tersimpan diproses.",
                      })
                    }
                    className="mt-3 rounded-lg bg-amber-600 px-4 py-2 text-sm font-semibold text-white hover:bg-amber-500"
                  >
                    Verifikasi & Pulihkan Jawaban Tersimpan
                  </button>
                </div>
              )}

              {retryAllowed && (
                <div className="mt-4">
                  <button
                    onClick={() =>
                      requestAdminPassword({
                        title:
                          `Verifikasi retry Telegram untuk Update ID ${item.update_id}. ` +
                          "Backend akan memeriksa jawaban tersimpan sebelum mengirim ulang.",
                        url:
                          `${API_URL}/api/v1/admin/telegram-central/` +
                          `${item.update_id}/retry-delivery`,
                        method: "POST",
                        body: {},
                        successMessage: "Permintaan pemulihan Telegram diproses.",
                      })
                    }
                    className="rounded-lg bg-amber-600 px-4 py-2 text-sm font-semibold text-white hover:bg-amber-500"
                  >
                    ↻ Verifikasi & Retry Pengiriman
                  </button>
                </div>
              )}

              <div className="mt-4 flex flex-wrap items-center justify-end gap-2 border-t border-gray-800 pt-3">
                <button
                  onClick={() =>
                    requestAdminPassword({
                      title:
                        `Tutup kasus Telegram Update ID ${item.update_id} (${item.error_code || item.status}). ` +
                        "Kasus akan ditandai selesai ditangani admin (closed_by_admin) dan dihapus dari daftar pantauan aktif.",
                      url: `${API_URL}/api/v1/admin/telegram-central/${item.update_id}/close-case`,
                      method: "POST",
                      body: {},
                      successMessage: `Kasus Update ID ${item.update_id} berhasil ditutup.`,
                    })
                  }
                  className="rounded-lg border border-gray-700 bg-gray-800 px-3.5 py-2 text-xs font-semibold text-gray-200 hover:border-red-700 hover:bg-red-950/60 hover:text-red-200"
                >
                  ✕ Tutup Kasus
                </button>
              </div>
            </div>
          );
        })}
      </div>
    )}
      </>
    )}
  </div>
)}


          {/* Tab persetujuan pembayaran Top Up */}
          {tab === "topups" && (
            <div className="mt-6 space-y-4">
              <div className="flex flex-wrap items-center justify-between gap-3 rounded-xl border border-gray-800 bg-gray-900 p-4">
                <div>
                  <h2 className="font-semibold">Persetujuan Pembayaran Top Up</h2>
                  <p className="mt-1 text-xs text-gray-400">
                    Periksa bukti QRIS sebelum menyetujui penambahan saldo token.
                  </p>
                </div>
                <button
                  onClick={load}
                  className="rounded-lg bg-gray-700 px-3 py-2 text-xs hover:bg-gray-600"
                >
                  ↻ Muat Ulang
                </button>
              </div>

              {topupRequests.length === 0 ? (
                <div className="rounded-xl border border-gray-800 bg-gray-900 p-8 text-center text-gray-500">
                  ✅ Tidak ada pembayaran yang menunggu persetujuan.
                </div>
              ) : (
                topupRequests.map((request) => (
                  <div
                    key={request.id}
                    className="rounded-xl border border-amber-700/40 bg-gray-900 p-4"
                  >
                    <div className="flex flex-col gap-4 md:flex-row md:items-start md:justify-between">
                      <div className="min-w-0">
                        <p className="font-semibold">
                          {request.user_name || "Pengguna"}
                        </p>
                        <p className="text-sm text-gray-400">{request.user_email}</p>
                        <div className="mt-3 space-y-1 text-sm">
                          <p>
                            Paket: <span className="font-semibold">{request.package_code}</span>
                          </p>
                          <p>
                            Pembayaran:{" "}
                            <span className="font-semibold text-amber-300">
                              {new Intl.NumberFormat("id-ID", {
                                style: "currency",
                                currency: "IDR",
                                maximumFractionDigits: 0,
                              }).format(request.amount_idr)}
                            </span>
                          </p>
                          <p>
                            Token:{" "}
                            <span className="font-semibold text-emerald-300">
                              {request.token_amount.toLocaleString("id-ID")}
                            </span>
                          </p>
                          <p className="text-xs text-gray-500">
                            Diajukan:{" "}
                            {request.created_at
                              ? new Date(request.created_at).toLocaleString("id-ID", {
                                  dateStyle: "medium",
                                  timeStyle: "short",
                                  timeZone: "Asia/Jayapura",
                                })
                              : "-"}
                          </p>
                        </div>
                      </div>

                      <div className="flex flex-wrap gap-2">
                        <button
                          onClick={() => openTopupProof(request)}
                          disabled={proofBusy === request.id}
                          className="rounded-lg border border-blue-600/50 px-3 py-2 text-sm text-blue-300 hover:bg-blue-900/30 disabled:opacity-50"
                        >
                          {proofBusy === request.id ? "Memuat..." : "📎 Lihat Bukti"}
                        </button>
                        <button
                          onClick={() => reviewTopup(request, "approved")}
                          disabled={topupBusy === request.id}
                          className="rounded-lg bg-emerald-600 px-3 py-2 text-sm font-semibold text-white hover:bg-emerald-500 disabled:opacity-50"
                        >
                          {topupBusy === request.id ? "Memproses..." : "✅ Setujui"}
                        </button>
                        <button
                          onClick={() => reviewTopup(request, "rejected")}
                          disabled={topupBusy === request.id}
                          className="rounded-lg border border-red-700/50 px-3 py-2 text-sm text-red-300 hover:bg-red-900/30 disabled:opacity-50"
                        >
                          ⛔ Tolak
                        </button>
                      </div>
                    </div>
                  </div>
                ))
              )}

              {proofUrl && (
                <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/80 p-4">
                  <div className="flex max-h-[90vh] w-full max-w-4xl flex-col rounded-xl border border-gray-700 bg-gray-900 p-4">
                    <div className="mb-3 flex items-center justify-between gap-3">
                      <h3 className="font-semibold">Bukti Pembayaran</h3>
                      <button
                        onClick={() => {
                          URL.revokeObjectURL(proofUrl);
                          setProofUrl(null);
                          setProofType("");
                        }}
                        className="rounded-lg border border-gray-700 px-3 py-1 text-sm hover:bg-gray-800"
                      >
                        ✕ Tutup
                      </button>
                    </div>
                    {proofType.startsWith("image/") ? (
                      <img
                        src={proofUrl}
                        alt="Bukti pembayaran Top Up"
                        className="max-h-[75vh] w-full rounded-lg object-contain"
                      />
                    ) : (
                      <iframe
                        src={proofUrl}
                        title="Bukti pembayaran PDF"
                        className="h-[75vh] w-full rounded-lg bg-white"
                      />
                    )}
                  </div>
                </div>
              )}
            </div>
          )}

          {/* Manajemen paket langganan */}
          {tab === "packages" && (
            <div className="mt-6 space-y-5">
              <div className="flex flex-wrap items-center justify-between gap-3 rounded-xl border border-gray-800 bg-gray-900 p-4">
                <div>
                  <h2 className="text-lg font-semibold">📦 Manajemen Paket Standar</h2>
                  <p className="mt-1 text-xs text-gray-400">
                    Kelola standar nama paket, harga, jumlah token, batas harian, masa aktif, kuota memori, kapasitas RAG/automasi, dan QRIS.
                  </p>
                </div>
                <div className="flex gap-2">
                  <button
                    type="button"
                    onClick={load}
                    className="rounded-lg border border-gray-700 px-3 py-2 text-sm hover:bg-gray-800"
                  >
                    ↻ Muat Ulang
                  </button>
                  <button
                    type="button"
                    onClick={openNewPackage}
                    className="rounded-lg bg-blue-600 px-4 py-2 text-sm font-semibold text-white hover:bg-blue-500"
                  >
                    + Tambah Paket
                  </button>
                </div>
              </div>

              {packageEditor && (
                <form
                  onSubmit={savePackage}
                  className="space-y-4 rounded-xl border border-blue-700/50 bg-gray-900 p-4"
                >
                  <div className="flex flex-wrap items-center justify-between gap-2">
                    <h3 className="font-semibold">
                      {editingPackageCode ? `Edit Paket (${editingPackageCode})` : "Buat Paket Baru"}
                    </h3>
                    <button
                      type="button"
                      onClick={() => {
                        setPackageEditor(null);
                        setEditingPackageCode(null);
                        setError(null);
                      }}
                      className="rounded-lg border border-gray-700 px-3 py-1 text-sm text-gray-300 hover:bg-gray-800"
                    >
                      Batal
                    </button>
                  </div>

                  <div className="flex flex-wrap items-center gap-2 rounded-lg border border-gray-800 bg-black/50 p-2.5 text-xs">
                    <span className="text-gray-400">Terapkan Preset Standar:</span>
                    {(["starter", "regular", "professional", "business"] as const).map((key) => (
                      <button
                        key={key}
                        type="button"
                        onClick={() => applyStandardPreset(key)}
                        className="rounded-md border border-gray-700 bg-gray-800 px-2.5 py-1 font-medium text-gray-200 hover:border-blue-500 hover:text-white"
                      >
                        {STANDARD_PACKAGE_PRESETS[key].name}
                      </button>
                    ))}
                  </div>

                  <div className="grid gap-3 sm:grid-cols-2 lg:grid-cols-3">
                    {!editingPackageCode && (
                      <label className="space-y-1 text-sm">
                        <span className="text-gray-300">Kode paket</span>
                        <input
                          required
                          pattern="[a-z0-9][a-z0-9_-]*"
                          maxLength={50}
                          value={packageEditor.code}
                          onChange={(event) =>
                            setPackageEditor({ ...packageEditor, code: event.target.value })
                          }
                          placeholder="contoh: starter / regular"
                          className="w-full rounded-lg border border-gray-700 bg-black px-3 py-2 text-white outline-none focus:border-blue-500"
                        />
                      </label>
                    )}

                    <label className="space-y-1 text-sm">
                      <span className="text-gray-300">Standar nama paket</span>
                      <input
                        required
                        maxLength={100}
                        value={packageEditor.name}
                        onChange={(event) =>
                          setPackageEditor({ ...packageEditor, name: event.target.value })
                        }
                        placeholder="Starter / Reguler / Profesional / Bisnis"
                        className="w-full rounded-lg border border-gray-700 bg-black px-3 py-2 text-white outline-none focus:border-blue-500"
                      />
                    </label>

                    <label className="space-y-1 text-sm">
                      <span className="text-gray-300">Label sorotan (opsional)</span>
                      <input
                        maxLength={40}
                        value={packageEditor.badge_label}
                        onChange={(event) =>
                          setPackageEditor({ ...packageEditor, badge_label: event.target.value })
                        }
                        placeholder="Populer / Hemat / Pro"
                        className="w-full rounded-lg border border-gray-700 bg-black px-3 py-2 text-white outline-none focus:border-blue-500"
                      />
                    </label>

                    <label className="space-y-1 text-sm">
                      <span className="text-gray-300">Harga paket (Rupiah)</span>
                      <input
                        required
                        type="number"
                        min="1"
                        step="1"
                        value={packageEditor.price_idr}
                        onChange={(event) =>
                          setPackageEditor({ ...packageEditor, price_idr: event.target.value })
                        }
                        className="w-full rounded-lg border border-gray-700 bg-black px-3 py-2 text-white outline-none focus:border-blue-500"
                      />
                    </label>

                    <label className="space-y-1 text-sm">
                      <span className="text-gray-300">Jumlah token</span>
                      <input
                        required
                        type="number"
                        min="1"
                        step="1"
                        value={packageEditor.token_amount}
                        onChange={(event) =>
                          setPackageEditor({ ...packageEditor, token_amount: event.target.value })
                        }
                        className="w-full rounded-lg border border-gray-700 bg-black px-3 py-2 text-white outline-none focus:border-blue-500"
                      />
                    </label>

                    <label className="space-y-1 text-sm">
                      <span className="text-gray-300">Batas token harian</span>
                      <input
                        required
                        type="number"
                        min="1"
                        step="1"
                        value={packageEditor.daily_token_limit}
                        onChange={(event) =>
                          setPackageEditor({ ...packageEditor, daily_token_limit: event.target.value })
                        }
                        className="w-full rounded-lg border border-gray-700 bg-black px-3 py-2 text-white outline-none focus:border-blue-500"
                      />
                    </label>

                    <label className="space-y-1 text-sm">
                      <span className="text-gray-300">Masa aktif (hari)</span>
                      <input
                        required
                        type="number"
                        min="1"
                        max="365"
                        step="1"
                        value={packageEditor.duration_days}
                        onChange={(event) =>
                          setPackageEditor({ ...packageEditor, duration_days: event.target.value })
                        }
                        className="w-full rounded-lg border border-gray-700 bg-black px-3 py-2 text-white outline-none focus:border-blue-500"
                      />
                    </label>

                    <label className="space-y-1 text-sm">
                      <span className="text-gray-300">Memori didapat (item permanen)</span>
                      <input
                        required
                        type="number"
                        min="1"
                        max="1000"
                        step="1"
                        value={packageEditor.memory_limit}
                        onChange={(event) =>
                          setPackageEditor({ ...packageEditor, memory_limit: event.target.value })
                        }
                        className="w-full rounded-lg border border-gray-700 bg-black px-3 py-2 text-white outline-none focus:border-blue-500"
                      />
                    </label>

                    <label className="space-y-1 text-sm">
                      <span className="text-gray-300">Batas dokumen RAG (pin)</span>
                      <input
                        required
                        type="number"
                        min="1"
                        max="100"
                        step="1"
                        value={packageEditor.max_rag_files}
                        onChange={(event) =>
                          setPackageEditor({ ...packageEditor, max_rag_files: event.target.value })
                        }
                        className="w-full rounded-lg border border-gray-700 bg-black px-3 py-2 text-white outline-none focus:border-blue-500"
                      />
                    </label>

                    <label className="space-y-1 text-sm">
                      <span className="text-gray-300">Maks. ukuran unggah (MB)</span>
                      <input
                        required
                        type="number"
                        min="1"
                        max="200"
                        step="1"
                        value={packageEditor.max_upload_mb}
                        onChange={(event) =>
                          setPackageEditor({ ...packageEditor, max_upload_mb: event.target.value })
                        }
                        className="w-full rounded-lg border border-gray-700 bg-black px-3 py-2 text-white outline-none focus:border-blue-500"
                      />
                    </label>

                    <label className="space-y-1 text-sm">
                      <span className="text-gray-300">Kuota automasi aktif</span>
                      <input
                        required
                        type="number"
                        min="0"
                        max="100"
                        step="1"
                        value={packageEditor.max_automations}
                        onChange={(event) =>
                          setPackageEditor({ ...packageEditor, max_automations: event.target.value })
                        }
                        className="w-full rounded-lg border border-gray-700 bg-black px-3 py-2 text-white outline-none focus:border-blue-500"
                      />
                    </label>

                    <label className="space-y-1 text-sm">
                      <span className="text-gray-300">Kapasitas pengguna aktif</span>
                      <input
                        type="number"
                        min="1"
                        step="1"
                        value={packageEditor.max_users}
                        onChange={(event) =>
                          setPackageEditor({ ...packageEditor, max_users: event.target.value })
                        }
                        placeholder="Kosong = tidak terbatas"
                        className="w-full rounded-lg border border-gray-700 bg-black px-3 py-2 text-white outline-none focus:border-blue-500"
                      />
                    </label>

                    <label className="space-y-1 text-sm">
                      <span className="text-gray-300">Urutan tampilan</span>
                      <input
                        required
                        type="number"
                        min="0"
                        step="1"
                        value={packageEditor.sort_order}
                        onChange={(event) =>
                          setPackageEditor({ ...packageEditor, sort_order: event.target.value })
                        }
                        className="w-full rounded-lg border border-gray-700 bg-black px-3 py-2 text-white outline-none focus:border-blue-500"
                      />
                    </label>
                  </div>

                  <label className="block space-y-1 text-sm">
                    <span className="text-gray-300">Ringkasan benefit / fitur didapat</span>
                    <input
                      maxLength={1000}
                      value={packageEditor.features_summary}
                      onChange={(event) =>
                        setPackageEditor({ ...packageEditor, features_summary: event.target.value })
                      }
                      placeholder="Contoh: WebChat & Bot Telegram, 25 Memori Permanen, 5 Dokumen RAG"
                      className="w-full rounded-lg border border-gray-700 bg-black px-3 py-2 text-white outline-none focus:border-blue-500"
                    />
                  </label>

                  <label className="block space-y-1 text-sm">
                    <span className="text-gray-300">Deskripsi paket</span>
                    <textarea
                      rows={2}
                      value={packageEditor.description}
                      onChange={(event) =>
                        setPackageEditor({ ...packageEditor, description: event.target.value })
                      }
                      className="w-full rounded-lg border border-gray-700 bg-black px-3 py-2 text-white outline-none focus:border-blue-500"
                    />
                  </label>

                  <div className="flex flex-wrap gap-6 text-sm text-gray-300">
                    <label className="flex items-center gap-2">
                      <input
                        type="checkbox"
                        checked={packageEditor.telegram_access}
                        onChange={(event) =>
                          setPackageEditor({ ...packageEditor, telegram_access: event.target.checked })
                        }
                        className="h-4 w-4 accent-blue-600"
                      />
                      Akses Bot Telegram Pusat
                    </label>

                    <label className="flex items-center gap-2">
                      <input
                        type="checkbox"
                        checked={packageEditor.is_active}
                        onChange={(event) =>
                          setPackageEditor({ ...packageEditor, is_active: event.target.checked })
                        }
                        className="h-4 w-4 accent-blue-600"
                      />
                      Paket aktif
                    </label>
                  </div>

                  <p className="text-xs text-gray-500">
                    Kapasitas kosong berarti tidak terbatas. Kuota memori dan batas dokumen RAG langsung diterapkan ke penyimpanan pengetahuan pengguna saat paket aktif.
                  </p>

                  <button
                    type="submit"
                    disabled={packageBusy}
                    className="rounded-lg bg-blue-600 px-5 py-2.5 text-sm font-semibold text-white hover:bg-blue-500 disabled:opacity-50"
                  >
                    {packageBusy ? "Menyimpan..." : "Simpan Paket"}
                  </button>
                </form>
              )}

              {adminPackages.length === 0 ? (
                <div className="rounded-xl border border-gray-800 bg-gray-900 p-8 text-center text-gray-500">
                  Belum ada data paket atau data belum berhasil dimuat.
                </div>
              ) : (
                <div className="grid gap-4 md:grid-cols-2">
                  {adminPackages.map((pkg) => (
                    <section
                      key={pkg.id}
                      className="space-y-3 rounded-xl border border-gray-800 bg-gray-900 p-4"
                    >
                      <div className="flex items-start justify-between gap-3">
                        <div>
                          <div className="flex flex-wrap items-center gap-2">
                            <h3 className="text-lg font-bold">{pkg.name}</h3>
                            {pkg.badge_label && (
                              <span className="rounded-md bg-blue-950/80 px-2 py-0.5 text-[11px] font-medium text-blue-300 border border-blue-800/60">
                                {pkg.badge_label}
                              </span>
                            )}
                          </div>
                          <p className="text-xs text-gray-500">
                            Standar Kode: {pkg.code} · Urutan: {pkg.sort_order}
                          </p>
                        </div>
                        <span
                          className={`rounded-full px-2 py-1 text-xs ${
                            pkg.is_active
                              ? "bg-emerald-900/50 text-emerald-300"
                              : "bg-gray-800 text-gray-400"
                          }`}
                        >
                          {pkg.is_active ? "Aktif" : "Nonaktif"}
                        </span>
                      </div>

                      <div className="grid grid-cols-2 gap-2 text-sm">
                        <div className="rounded-lg bg-black/40 p-3">
                          <p className="text-xs text-gray-500">Harga paket</p>
                          <p className="font-semibold text-white">
                            {new Intl.NumberFormat("id-ID", {
                              style: "currency",
                              currency: "IDR",
                              maximumFractionDigits: 0,
                            }).format(pkg.price_idr)}
                          </p>
                        </div>
                        <div className="rounded-lg bg-black/40 p-3">
                          <p className="text-xs text-gray-500">Jumlah token</p>
                          <p className="font-semibold text-blue-300">
                            {pkg.token_amount.toLocaleString("id-ID")} token
                          </p>
                        </div>
                        <div className="rounded-lg bg-black/40 p-3">
                          <p className="text-xs text-gray-500">Batas token harian</p>
                          <p className="font-semibold">
                            {pkg.daily_token_limit.toLocaleString("id-ID")} / hari
                          </p>
                        </div>
                        <div className="rounded-lg bg-black/40 p-3">
                          <p className="text-xs text-gray-500">Masa aktif</p>
                          <p className="font-semibold">{pkg.duration_days} hari</p>
                        </div>
                        <div className="rounded-lg bg-black/40 p-3">
                          <p className="text-xs text-gray-500">Memori didapat</p>
                          <p className="font-semibold text-emerald-300">
                            {(pkg.memory_limit ?? 10).toLocaleString("id-ID")} memori
                          </p>
                        </div>
                        <div className="rounded-lg bg-black/40 p-3">
                          <p className="text-xs text-gray-500">Kapasitas RAG & Upload</p>
                          <p className="font-semibold">
                            {pkg.max_rag_files ?? 5} dok · maks {pkg.max_upload_mb ?? 10} MB
                          </p>
                        </div>
                        <div className="rounded-lg bg-black/40 p-3">
                          <p className="text-xs text-gray-500">Automasi & Kanal</p>
                          <p className="font-semibold">
                            {pkg.max_automations ?? 0} automasi · {pkg.telegram_access !== false ? "Telegram ✓" : "Web Saja"}
                          </p>
                        </div>
                        <div className="rounded-lg bg-black/40 p-3">
                          <p className="text-xs text-gray-500">Pengguna & Slot</p>
                          <p className="font-semibold">
                            {pkg.active_users.toLocaleString("id-ID")} aktif ·{" "}
                            {pkg.max_users === null
                              ? "∞"
                              : `${Math.max(0, pkg.available_slots ?? 0)}/${pkg.max_users} slot`}
                          </p>
                        </div>
                      </div>

                      {(pkg.features_summary || pkg.description) && (
                        <div className="rounded-lg border border-gray-800/80 bg-black/30 px-3 py-2 text-xs text-gray-300">
                          {pkg.features_summary && (
                            <p className="font-medium text-gray-200">{pkg.features_summary}</p>
                          )}
                          {pkg.description && (
                            <p className="mt-0.5 text-gray-400">{pkg.description}</p>
                          )}
                        </div>
                      )}

                      <div className="flex flex-wrap items-center gap-2 text-xs">
                        <span className={pkg.has_qris ? "text-emerald-300" : "text-amber-300"}>
                          {pkg.has_qris ? "✓ QRIS tersedia" : "⚠ QRIS belum tersedia"}
                        </span>
                        {pkg.is_full && (
                          <span className="text-red-300">Kapasitas penuh</span>
                        )}
                      </div>

                      {pkg.qris_image_url && (
                        <div className="rounded-lg border border-gray-800 bg-black p-3">
                          <p className="mb-2 text-xs text-gray-400">QRIS saat ini</p>
                          <img
                            key={`${pkg.code}-${pkg.qris_image_url}`}
                            src={`${API_URL}${pkg.qris_image_url}`}
                            alt={`QRIS ${pkg.name}`}
                            className="mx-auto max-h-48 w-auto max-w-full object-contain"
                          />
                        </div>
                      )}

                      <div className="space-y-2 border-t border-gray-800 pt-3">
                        <label className="block text-xs text-gray-400">
                          Unggah/ganti QRIS (PNG/JPG, maksimal 5 MB)
                          <input
                            type="file"
                            accept="image/png,image/jpeg"
                            disabled={packageBusy}
                            onChange={(event) =>
                              setQrisFiles((current) => ({
                                ...current,
                                [pkg.code]: event.target.files?.[0] || null,
                              }))
                            }
                            className="mt-2 block w-full text-xs text-gray-300 file:mr-3 file:rounded-lg file:border-0 file:bg-gray-700 file:px-3 file:py-2 file:text-white"
                          />
                        </label>

                        {qrisFiles[pkg.code] && (
                          <div className="flex flex-wrap items-center justify-between gap-2">
                            <span className="max-w-[65%] truncate text-xs text-gray-400">
                              {qrisFiles[pkg.code]?.name}
                            </span>
                            <button
                              type="button"
                              disabled={packageBusy}
                              onClick={() => uploadPackageQris(pkg.code)}
                              className="rounded-lg bg-emerald-700 px-3 py-2 text-xs font-semibold text-white hover:bg-emerald-600 disabled:opacity-50"
                            >
                              {packageBusy ? "Mengunggah..." : "Unggah QRIS"}
                            </button>
                          </div>
                        )}
                      </div>

                      <div className="flex flex-wrap gap-2 border-t border-gray-800 pt-3">
                        <button
                          type="button"
                          onClick={() => openEditPackage(pkg)}
                          className="rounded-lg border border-blue-600/50 px-3 py-2 text-xs text-blue-300 hover:bg-blue-900/30"
                        >
                          ✏️ Edit Paket
                        </button>
                        <button
                          type="button"
                          disabled={packageBusy}
                          onClick={async () => {
                            setPackageBusy(true);
                            setError(null);
                            try {
                              const res = await fetch(
                                `${API_URL}/api/v1/topup/admin/packages/${encodeURIComponent(pkg.code)}/sync-subscribers`,
                                { method: "POST", headers: headers() }
                              );
                              const data = await res.json().catch(() => ({}));
                              if (!res.ok) {
                                setError(data.detail || "Gagal menyinkronkan kuota paket.");
                              } else {
                                setToast(data.message || "Kuota paket berhasil disinkronkan.");
                                await load();
                              }
                            } catch {
                              setError("Koneksi gagal saat menyinkronkan paket.");
                            } finally {
                              setPackageBusy(false);
                            }
                          }}
                          className="rounded-lg border border-cyan-700/50 px-3 py-2 text-xs text-cyan-300 hover:bg-cyan-900/30 disabled:opacity-50"
                        >
                          🔄 Sinkronkan Pelanggan
                        </button>
                        <button
                          type="button"
                          disabled={packageBusy}
                          onClick={() => togglePackage(pkg)}
                          className={`rounded-lg border px-3 py-2 text-xs disabled:opacity-50 ${
                            pkg.is_active
                              ? "border-red-700/50 text-red-300 hover:bg-red-900/30"
                              : "border-emerald-700/50 text-emerald-300 hover:bg-emerald-900/30"
                          }`}
                        >
                          {pkg.is_active ? "Nonaktifkan" : "Aktifkan"}
                        </button>
                      </div>
                    </section>
                  ))}
                </div>
              )}
            </div>
          )}

          {/* Tabel user */}
          {tab === "users" && (
            <div className="mt-6 overflow-x-auto rounded-xl border border-gray-800">
              <table className="w-full text-left text-sm">
                <thead className="bg-gray-900 text-gray-400">
                  <tr>
                    <th className="px-4 py-3">Email</th>
                    <th className="px-4 py-3">Nama</th>
                    <th className="px-4 py-3">Profesi</th>
                    <th className="px-4 py-3">Paket / Saldo</th>
                    <th className="px-4 py-3">Login Terakhir</th>
                    <th className="px-4 py-3">Role</th>
                    <th className="px-4 py-3">Status</th>
                    <th className="px-4 py-3">Aksi</th>
                  </tr>
                </thead>
                <tbody>
                  {users.map((u) => {
                    const isSelf = u.id === user.id || u.email === user.email;
                    return (
                      <tr key={u.id} className="border-t border-gray-800">
                        <td className="px-4 py-3">{u.email}</td>
                        <td className="px-4 py-3">{u.full_name || "—"}</td>
                        <td className="px-4 py-3 text-gray-400">{u.profession}</td>
                        <td className="px-4 py-3">
                          <span className="text-xs font-medium text-amber-300">
                            {u.package_name || "Starter"}
                          </span>
                          <p className="text-xs text-gray-400">
                            {`${(u.topup_balance ?? 0).toLocaleString("id-ID")} token`}
                          </p>
                        </td>
                        <td className="whitespace-nowrap px-4 py-3 text-xs text-gray-400">
                          {u.last_login_at
                            ? new Date(u.last_login_at).toLocaleString("id-ID", {
                                dateStyle: "medium",
                                timeStyle: "short",
                              })
                            : "Belum pernah"}
                        </td>
                        <td className="px-4 py-3">
                          <span
                            className={`rounded-full px-2 py-0.5 text-xs ${
                              u.role === "admin"
                                ? "bg-amber-600/30 text-amber-300"
                                : "bg-gray-700 text-gray-300"
                            }`}
                          >
                            {u.role}
                          </span>
                        </td>
                        <td className="px-4 py-3">
                          <span
                            className={`rounded-full px-2 py-0.5 text-xs ${
                              u.status === "active"
                                ? "bg-emerald-600/30 text-emerald-300"
                                : u.status === "pending"
                                  ? "bg-amber-600/30 text-amber-300"
                                  : "bg-red-600/30 text-red-300"
                            }`}
                          >
                            {u.status === "active"
                              ? "aktif"
                              : u.status === "pending"
                                ? "⏳ menunggu"
                                : "ditolak"}
                          </span>
                        </td>
                        <td className="px-4 py-3">
                          {isSelf ? (
                            <span className="inline-flex items-center rounded-full border border-blue-700/50 bg-blue-950/40 px-2.5 py-0.5 text-xs font-medium text-blue-300">
                              Akun Anda
                            </span>
                          ) : (
                            <div className="inline-flex flex-nowrap items-center gap-1.5">
                              <IconBtn onClick={() => toggleActive(u)} title={u.is_active ? "Nonaktifkan akun" : "Aktifkan akun"} variant={u.is_active ? "amber" : "emerald"}>
                                {u.is_active
                                  ? <svg viewBox="0 0 20 20" fill="none" stroke="currentColor" strokeWidth="1.8" className="h-4 w-4"><circle cx="10" cy="10" r="7" /><path strokeLinecap="round" d="M5.2 5.2l9.6 9.6" /></svg>
                                  : <svg viewBox="0 0 20 20" fill="none" stroke="currentColor" strokeWidth="1.8" className="h-4 w-4"><circle cx="10" cy="10" r="7" /><path strokeLinecap="round" strokeLinejoin="round" d="M7 10.2l2 2 4-4.2" /></svg>}
                              </IconBtn>
                              <IconBtn onClick={() => toggleRole(u)} title={u.role === "admin" ? "Ubah ke User" : "Jadikan Admin"} variant={u.role === "admin" ? "neutral" : "blue"}>
                                {u.role === "admin"
                                  ? <svg viewBox="0 0 20 20" fill="none" stroke="currentColor" strokeWidth="1.8" className="h-4 w-4"><circle cx="10" cy="6.5" r="3" /><path strokeLinecap="round" d="M4.5 16.5c.8-2.8 3-4.2 5.5-4.2s4.7 1.4 5.5 4.2" /></svg>
                                  : <svg viewBox="0 0 20 20" fill="none" stroke="currentColor" strokeWidth="1.8" className="h-4 w-4"><path strokeLinecap="round" strokeLinejoin="round" d="M10 2.5l6 2.5v4.5c0 4.1-2.6 7.4-6 8.5-3.4-1.1-6-4.4-6-8.5V5l6-2.5z" /></svg>}
                              </IconBtn>
                              <IconBtn onClick={() => resetPassword(u)} title="Reset Password" variant="neutral">
                                <svg viewBox="0 0 20 20" fill="none" stroke="currentColor" strokeWidth="1.8" className="h-4 w-4"><circle cx="7" cy="10" r="3.5" /><path strokeLinecap="round" strokeLinejoin="round" d="M10.5 10H17v2.5M14.5 10v2" /></svg>
                              </IconBtn>
                              <IconBtn onClick={() => removeUser(u)} title="Hapus Akun" variant="red">
                                <svg viewBox="0 0 20 20" fill="none" stroke="currentColor" strokeWidth="1.8" className="h-4 w-4"><path strokeLinecap="round" strokeLinejoin="round" d="M3.5 5.5h13M8 5.5V4a1 1 0 011-1h2a1 1 0 011 1v1.5m-6.5 0l.7 10a1.5 1.5 0 001.5 1.4h4.6a1.5 1.5 0 001.5-1.4l.7-10" /></svg>
                              </IconBtn>
                            </div>
                          )}
                        </td>
                      </tr>
                    );
                  })}
                </tbody>
              </table>
            </div>
          )}

          {/* Tabel token per user */}
          {tab === "tokens" && (
            <div className="mt-6 overflow-x-auto rounded-xl border border-gray-800">
              <table className="w-full text-left text-sm">
                <thead className="bg-gray-900 text-gray-400">
                  <tr>
                    <th className="px-4 py-3">Email</th>
                    <th className="px-4 py-3">Nama</th>
                    <th className="px-4 py-3 text-right">Permintaan</th>
                    <th className="px-4 py-3 text-right">Input</th>
                    <th className="px-4 py-3 text-right">Output</th>
                    <th className="px-4 py-3 text-right">Total Token</th>
                    <th className="px-4 py-3 text-right">Pemakaian Hari Ini</th>
                    <th className="px-4 py-3 text-right">Batas Harian</th>
                    <th className="px-4 py-3 text-right">Saldo Token</th>
                    <th className="px-4 py-3 text-center">Aksi</th>
                  </tr>
                </thead>
                <tbody>
                  {tokenRows.length === 0 && (
                    <tr>
                      <td colSpan={10} className="px-4 py-6 text-center text-gray-500">
                        Belum ada pemakaian token tercatat
                      </td>
                    </tr>
                  )}
                  {tokenRows.map((r) => (
                    <tr key={r.email} className="border-t border-gray-800">
                      <td className="px-4 py-3">{r.email}</td>
                      <td className="px-4 py-3">{r.full_name || "—"}</td>
                      <td className="px-4 py-3 text-right">{r.requests}</td>
                      <td className="px-4 py-3 text-right text-gray-400">
                        {r.prompt_tokens.toLocaleString("id-ID")}
                      </td>
                      <td className="px-4 py-3 text-right text-gray-400">
                        {r.completion_tokens.toLocaleString("id-ID")}
                      </td>
                      <td className="px-4 py-3 text-right font-semibold text-amber-300">
                        {r.total_tokens.toLocaleString("id-ID")}
                      </td>
                      <td className="px-4 py-3 text-right text-blue-300">
                        {r.daily_used.toLocaleString("id-ID")}
                      </td>
                      <td className="px-4 py-3 text-right text-gray-300">
                        {r.role === "admin" || r.daily_limit === null ? "Tanpa batas" : r.daily_limit.toLocaleString("id-ID")}<p className="text-xs text-gray-500">Sisa: {r.role === "admin" || r.daily_remaining === null ? "∞" : r.daily_remaining.toLocaleString("id-ID")}</p>
                      </td>
                      <td className={`px-4 py-3 text-right font-semibold ${r.role !== "admin" && r.topup_balance < 0 ? "text-red-400" : "text-emerald-300"}`}>{r.role === "admin" ? "Tanpa batas" : r.topup_balance < 0 ? `Utang ${Math.abs(r.topup_balance).toLocaleString("id-ID")}` : r.topup_balance.toLocaleString("id-ID")}</td>
                      <td className="px-4 py-3 text-center">
                        {true && (
                          <div className="inline-flex items-center justify-center gap-1.5">
                            <button
                              type="button"
                              onClick={() => addTokenBalance(r)}
                              title="Tambah Saldo"
                              aria-label="Tambah Saldo"
                              className="inline-flex h-8 w-8 items-center justify-center rounded-lg border border-emerald-700 text-emerald-300 hover:bg-emerald-950"
                            >
                              <svg viewBox="0 0 20 20" fill="none" stroke="currentColor" strokeWidth="2" className="h-4 w-4">
                                <path strokeLinecap="round" strokeLinejoin="round" d="M10 4v12m6-6H4" />
                              </svg>
                            </button>
                            <button
                              type="button"
                              onClick={() => addDailyTokenLimit(r)}
                              disabled={r.daily_limit === null}
                              title="Tambah Batas Harian"
                              aria-label="Tambah Batas Harian"
                              className="inline-flex h-8 w-8 items-center justify-center rounded-lg border border-blue-700 text-blue-300 hover:bg-blue-950 disabled:cursor-not-allowed disabled:opacity-40"
                            >
                              <svg viewBox="0 0 20 20" fill="none" stroke="currentColor" strokeWidth="2" className="h-4 w-4">
                                <path strokeLinecap="round" strokeLinejoin="round" d="M10 6v4l2.5 1.5M17 10a7 7 0 1 1-14 0 7 7 0 0 1 14 0Z" />
                              </svg>
                            </button>
                            <button
                              type="button"
                              onClick={() => resetTokenBalance(r)}
                              disabled={r.topup_balance < 0 || (r.topup_balance === 0 && r.total_tokens === 0 && r.requests === 0 && r.daily_used === 0 && (r.daily_limit ?? 0) === 0)}
                              title="Reset Semua Token User Ini ke 0"
                              aria-label="Reset Semua Token User Ini ke 0"
                              className="inline-flex h-8 w-8 items-center justify-center rounded-lg border border-red-700 text-red-300 hover:bg-red-950 disabled:cursor-not-allowed disabled:opacity-40"
                            >
                              <svg viewBox="0 0 20 20" fill="none" stroke="currentColor" strokeWidth="2" className="h-4 w-4">
                                <path strokeLinecap="round" strokeLinejoin="round" d="M4 4v5h5M16 16v-5h-5M5.6 13.4A6.5 6.5 0 0 0 16.5 10M14.4 6.6A6.5 6.5 0 0 0 3.5 10" />
                              </svg>
                            </button>
                          </div>
                        )}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
              <p className="px-4 py-3 text-xs text-gray-500">
                * Estimasi biaya ≈ total_token ÷ 1.000.000 × harga per juta token
                di dashboard Sumopod Anda.
              </p>
            </div>
          )}

          {tab === "tokens" && (
            <section className="mt-8 space-y-4 rounded-xl border border-gray-800 bg-gray-950/40 p-4">
              <div className="flex flex-wrap items-center justify-between gap-3">
                <div>
                  <h2 className="text-lg font-semibold">Riwayat Transaksi Token</h2>
                  <p className="mt-1 text-xs text-gray-400">
                    Catatan Top Up, reservasi, pemakaian aktual, refund, dan perubahan saldo.
                  </p>
                </div>
                <div className="flex flex-wrap items-center gap-2">
                  <button
                    type="button"
                    onClick={deleteSelectedTokenHistory}
                    disabled={selectedHistoryIds.length === 0 || historyLoading}
                    className="rounded-lg border border-red-700/70 bg-red-950/40 px-3 py-2 text-xs font-medium text-red-300 hover:bg-red-950 disabled:cursor-not-allowed disabled:opacity-40"
                  >
                    Hapus Terpilih ({selectedHistoryIds.length})
                  </button>
                  <button
                    type="button"
                    onClick={deleteAllTokenHistory}
                    disabled={transactionHistory.total === 0 || historyLoading}
                    className="rounded-lg border border-red-600/80 bg-red-900/50 px-3 py-2 text-xs font-semibold text-red-200 hover:bg-red-800/70 disabled:cursor-not-allowed disabled:opacity-40"
                  >
                    🗑️ Hapus Semua ({transactionHistory.total.toLocaleString("id-ID")})
                  </button>
                  <button
                    type="button"
                    onClick={loadTokenHistory}
                    disabled={historyLoading}
                    className="rounded-lg border border-gray-700 px-3 py-2 text-xs hover:bg-gray-800 disabled:opacity-50"
                  >
                    {historyLoading ? "Memuat..." : "↻ Muat Ulang"}
                  </button>
                </div>
              </div>

              <div className="grid gap-3 sm:grid-cols-2">
                <label className="text-xs text-gray-400">
                  Pengguna
                  <select
                    value={historyUserId}
                    onChange={(event) => {
                      setHistoryUserId(event.target.value);
                      setHistoryOffset(0);
                    }}
                    className="mt-1 w-full rounded-lg border border-gray-700 bg-gray-900 px-3 py-2 text-sm text-white"
                  >
                    <option value="">Semua pengguna</option>
                    {tokenRows.map((row) => (
                      <option key={row.user_id} value={row.user_id}>
                        {row.email}
                      </option>
                    ))}
                  </select>
                </label>

                <label className="text-xs text-gray-400">
                  Jenis transaksi
                  <select
                    value={historyType}
                    onChange={(event) => {
                      setHistoryType(event.target.value);
                      setHistoryOffset(0);
                    }}
                    className="mt-1 w-full rounded-lg border border-gray-700 bg-gray-900 px-3 py-2 text-sm text-white"
                  >
                    <option value="">Semua jenis</option>
                    <option value="topup">Top Up</option>
                    <option value="admin_topup">Penambahan Admin</option>
                    <option value="reserve">Reservasi</option>
                    <option value="usage">Pemakaian aktual</option>
                    <option value="refund">Refund</option>
                    <option value="admin_reset">Reset Admin</option>
                  </select>
                </label>
              </div>

              {historyError && (
                <p className="rounded-lg border border-red-800 bg-red-950/40 p-3 text-sm text-red-300">
                  {historyError}
                </p>
              )}

              <div className="overflow-x-auto rounded-lg border border-gray-800">
                <table className="w-full min-w-[950px] text-left text-xs">
                  <thead className="bg-gray-900 text-gray-400">
                    <tr>
                      <th className="w-10 px-3 py-3 text-center">
                        <input
                          type="checkbox"
                          aria-label="Pilih semua riwayat transaksi"
                          checked={
                            transactionHistory.items.length > 0 &&
                            transactionHistory.items.every((item) =>
                              selectedHistoryIds.includes(item.id)
                            )
                          }
                          onChange={toggleSelectAllHistory}
                          className="h-4 w-4 accent-blue-600"
                        />
                      </th>
                      <th className="px-3 py-3">Waktu</th>
                      <th className="px-3 py-3">Pengguna</th>
                      <th className="px-3 py-3">Jenis</th>
                      <th className="px-3 py-3 text-right">Nominal tercatat</th>
                      <th className="px-3 py-3 text-right">Saldo setelahnya</th>
                      <th className="px-3 py-3">Keterangan</th>
                    </tr>
                  </thead>
                  <tbody>
                    {transactionHistory.items.map((item) => (
                      <tr key={item.id} className="border-t border-gray-800 align-top">
                        <td className="px-3 py-3 text-center">
                          <input
                            type="checkbox"
                            aria-label={`Pilih transaksi ${item.id}`}
                            checked={selectedHistoryIds.includes(item.id)}
                            onChange={() => toggleSelectHistoryItem(item.id)}
                            className="h-4 w-4 accent-blue-600"
                          />
                        </td>
                        <td className="whitespace-nowrap px-3 py-3 text-gray-400">
                          {item.created_at
                            ? new Date(item.created_at).toLocaleString("id-ID")
                            : "—"}
                        </td>
                        <td className="px-3 py-3">
                          <p className="font-medium text-gray-200">{item.email}</p>
                          <p className="text-gray-500">{item.full_name || "—"}</p>
                        </td>
                        <td className="whitespace-nowrap px-3 py-3 text-gray-300">
                          {({
                            topup: "Top Up",
                            admin_topup: "Penambahan Admin",
                            reserve: "Reservasi",
                            usage: "Pemakaian aktual",
                            refund: "Refund",
                            admin_reset: "Reset Admin",
                          } as Record<string, string>)[item.transaction_type] ||
                            item.transaction_type}
                          {item.amount_semantics === "actual_usage" && (
                            <p className="mt-1 text-[10px] text-amber-300">
                              Pemakaian aktual, bukan delta saldo
                            </p>
                          )}
                        </td>
                        <td className={`whitespace-nowrap px-3 py-3 text-right font-semibold ${
                          item.amount < 0 ? "text-red-300" : "text-emerald-300"
                        }`}>
                          {item.amount > 0 ? "+" : ""}
                          {item.amount.toLocaleString("id-ID")}
                        </td>
                        <td className="whitespace-nowrap px-3 py-3 text-right text-gray-200">
                          {item.balance_after.toLocaleString("id-ID")}
                        </td>
                        <td className="max-w-sm break-words px-3 py-3 text-gray-400">
                          {item.description || "—"}
                          {item.reservation_id && (
                            <p className="mt-1 break-all text-[10px] text-gray-600">
                              Reservasi: {item.reservation_id}
                            </p>
                          )}
                        </td>
                      </tr>
                    ))}
                    {!historyLoading && transactionHistory.items.length === 0 && (
                      <tr>
                        <td colSpan={7} className="px-3 py-8 text-center text-gray-500">
                          Belum ada transaksi untuk filter ini.
                        </td>
                      </tr>
                    )}
                  </tbody>
                </table>
              </div>

              <div className="flex flex-wrap items-center justify-between gap-3 text-xs text-gray-400">
                <p>
                  Menampilkan {transactionHistory.total === 0
                    ? 0
                    : transactionHistory.offset + 1}
                  {"–"}
                  {Math.min(
                    transactionHistory.offset + transactionHistory.items.length,
                    transactionHistory.total
                  )}
                  {" dari "}
                  {transactionHistory.total.toLocaleString("id-ID")} transaksi
                </p>
                <div className="flex gap-2">
                  <button
                    type="button"
                    disabled={historyOffset <= 0 || historyLoading}
                    onClick={() => setHistoryOffset((value) => Math.max(0, value - 25))}
                    className="rounded-lg border border-gray-700 px-3 py-2 hover:bg-gray-800 disabled:opacity-40"
                  >
                    Sebelumnya
                  </button>
                  <button
                    type="button"
                    disabled={
                      historyOffset + transactionHistory.limit >= transactionHistory.total ||
                      historyLoading
                    }
                    onClick={() => setHistoryOffset((value) => value + 25)}
                    className="rounded-lg border border-gray-700 px-3 py-2 hover:bg-gray-800 disabled:opacity-40"
                  >
                    Berikutnya
                  </button>
                </div>
              </div>
            </section>
          )}

          {/* Monitoring Review Token */}
          {tab === "review" && (() => {
            const totalLockedTopup = reservationReviews.reduce((acc, item) => acc + (item.reserved_topup || 0), 0);
            const expiredPendingCount = reservationReviews.filter((item) => item.is_expired && !item.result_status).length;
            const needsReviewCount = reservationReviews.filter((item) => item.reservation_status === "needs_review").length;
            const filteredReviews = reservationReviews.filter((item) => {
              if (reviewFilter === "needs_review") return item.reservation_status === "needs_review";
              if (reviewFilter === "expired") return Boolean(item.is_expired);
              if (reviewFilter === "pending") return item.reservation_status === "pending" && !item.is_expired;
              return true;
            });
            return (
            <div className="mt-6 space-y-4">
              <div className="flex flex-wrap items-center justify-between gap-3 rounded-xl border border-gray-800 bg-gray-900 p-4">
                <div>
                  <h2 className="font-semibold">Monitoring Reservasi Token</h2>
                  <p className="mt-1 text-xs text-gray-400">
                    Periksa bukti hasil AI, setujui settlement, atau kembalikan saldo cadangan untuk transaksi yang gagal.
                  </p>
                </div>
                <div className="flex flex-wrap gap-2">
                  {expiredPendingCount > 0 && (
                    <button
                      onClick={releaseExpiredReservations}
                      className="rounded-lg bg-amber-600 px-3 py-2 text-xs font-semibold text-black hover:bg-amber-500"
                    >
                      🧹 Lepas {expiredPendingCount} Pending Kedaluwarsa
                    </button>
                  )}
                  <button
                    onClick={load}
                    className="rounded-lg bg-gray-700 px-3 py-2 text-xs hover:bg-gray-600"
                  >
                    ↻ Muat Ulang
                  </button>
                </div>
              </div>

              <div className="grid grid-cols-2 gap-3 md:grid-cols-4">
                <div className="rounded-xl border border-gray-800 bg-gray-900 p-4">
                  <p className="text-xs text-gray-400">Total Antrean Review</p>
                  <p className="mt-1 text-xl font-bold text-white">{reservationReviews.length}</p>
                </div>
                <div className="rounded-xl border border-gray-800 bg-gray-900 p-4">
                  <p className="text-xs text-gray-400">Cadangan Top Up Tertahan</p>
                  <p className="mt-1 text-xl font-bold text-amber-300">{totalLockedTopup.toLocaleString("id-ID")} tok</p>
                </div>
                <div className="rounded-xl border border-gray-800 bg-gray-900 p-4">
                  <p className="text-xs text-gray-400">Needs Review</p>
                  <p className="mt-1 text-xl font-bold text-red-300">{needsReviewCount}</p>
                </div>
                <div className="rounded-xl border border-gray-800 bg-gray-900 p-4">
                  <p className="text-xs text-gray-400">Pending Kedaluwarsa</p>
                  <p className="mt-1 text-xl font-bold text-blue-300">{expiredPendingCount}</p>
                </div>
              </div>

              <div className="flex flex-wrap gap-2">
                {([
                  ["all", `Semua (${reservationReviews.length})`],
                  ["needs_review", `Needs Review (${needsReviewCount})`],
                  ["expired", `Kedaluwarsa (${expiredPendingCount})`],
                  ["pending", `Pending Aktif (${reservationReviews.filter((i) => i.reservation_status === "pending" && !i.is_expired).length})`],
                ] as const).map(([key, label]) => (
                  <button
                    key={key}
                    onClick={() => setReviewFilter(key)}
                    className={`rounded-lg px-3 py-1.5 text-xs font-medium ${
                      reviewFilter === key ? "bg-blue-600 text-white" : "bg-gray-900 text-gray-400 hover:bg-gray-800"
                    }`}
                  >
                    {label}
                  </button>
                ))}
              </div>

              {filteredReviews.length === 0 ? (
                <div className="rounded-xl border border-gray-800 bg-gray-900 p-8 text-center text-gray-400">
                  ✅ Tidak ada reservasi pada kategori ini.
                </div>
              ) : (
                filteredReviews.map((r) => (
                  <div
                    key={r.reservation_id}
                    className="space-y-3 rounded-xl border border-amber-700/40 bg-gray-900 p-4"
                  >
                    <div className="flex flex-wrap items-start justify-between gap-2">
                      <div>
                        <p className="font-semibold text-white">
                          {r.full_name || "Pengguna"}
                        </p>
                        <p className="text-sm text-gray-400">{r.email}</p>
                      </div>
                      <div className="flex flex-wrap gap-2 text-xs">
                        <span className="rounded-lg bg-amber-900/50 px-2 py-1 text-amber-300">
                          Reservasi: {r.reservation_status}
                        </span>
                        {r.is_expired && (
                          <span className="rounded-lg bg-red-900/50 px-2 py-1 text-red-300">
                            Kedaluwarsa (lebih dari 10 mnt)
                          </span>
                        )}
                        {r.result_status && (
                          <span className="rounded-lg bg-blue-900/50 px-2 py-1 text-blue-300">
                            Hasil: {r.result_status}
                          </span>
                        )}
                      </div>
                    </div>

                    <div className="grid grid-cols-2 gap-3 text-sm md:grid-cols-3">
                      <div>
                        <p className="text-xs text-gray-500">Cadangan Top Up</p>
                        <p className="font-semibold">
                          {r.reserved_topup.toLocaleString("id-ID")}
                        </p>
                      </div>
                      <div>
                        <p className="text-xs text-gray-500">Token Aktual</p>
                        <p className="font-semibold">
                          {r.actual_tokens.toLocaleString("id-ID")}
                        </p>
                      </div>
                      <div>
                        <p className="text-xs text-gray-500">Total Hasil AI</p>
                        <p className="font-semibold text-amber-300">
                          {r.total_tokens == null
                            ? "Belum tersedia"
                            : r.total_tokens.toLocaleString("id-ID")}
                        </p>
                      </div>
                    </div>

                    <div className="grid gap-2 text-xs text-gray-400 md:grid-cols-2">
                      <p className="break-all">
                        ID reservasi: {r.reservation_id}
                      </p>
                      <p>Skill: {r.skill || "—"}</p>
                      <p>
                        Input: {r.prompt_tokens == null
                          ? "—"
                          : r.prompt_tokens.toLocaleString("id-ID")}
                        {" · "}
                        Output: {r.completion_tokens == null
                          ? "—"
                          : r.completion_tokens.toLocaleString("id-ID")}
                      </p>
                      <p>
                        Dibuat: {r.created_at
                          ? new Date(r.created_at).toLocaleString("id-ID")
                          : "—"}
                      </p>
                    </div>

                    {r.description && (
                      <p className="break-words rounded-lg bg-black p-3 text-xs text-gray-400">
                        Keterangan: {r.description}
                      </p>
                    )}

                    {r.result_preview && (
                      <details className="rounded-lg bg-black p-3">
                        <summary className="cursor-pointer text-sm text-blue-300">
                          Lihat ringkasan jawaban AI
                        </summary>
                        <p className="mt-3 whitespace-pre-wrap break-words text-sm text-gray-300">
                          {r.result_preview}
                        </p>
                      </details>
                    )}

                    {["pending", "needs_review"].includes(r.reservation_status) && (
                      <div className="border-t border-gray-800 pt-3">
                        <div className="flex flex-wrap gap-2">
                          {["received", "needs_review"].includes(r.result_status || "") &&
                            r.prompt_tokens !== null &&
                            r.completion_tokens !== null &&
                            r.total_tokens !== null &&
                            Number.isSafeInteger(r.prompt_tokens) &&
                            Number.isSafeInteger(r.completion_tokens) &&
                            Number.isSafeInteger(r.total_tokens) &&
                            r.prompt_tokens >= 0 &&
                            r.completion_tokens >= 0 &&
                            r.total_tokens > 0 &&
                            r.prompt_tokens <= 2147483647 &&
                            r.completion_tokens <= 2147483647 &&
                            r.total_tokens <= 2147483647 &&
                            r.prompt_tokens + r.completion_tokens === r.total_tokens &&
                            !!r.skill && (
                              <button
                                onClick={() => settleReservation(r)}
                                className="rounded-lg bg-emerald-700 px-4 py-2 text-sm font-semibold text-white hover:bg-emerald-600"
                              >
                                ✓ Setujui Settlement
                              </button>
                            )}

                          {["received", "needs_review"].includes(r.result_status || "") &&
                            (r.total_tokens === null || r.prompt_tokens === null || r.completion_tokens === null) && (
                              <button
                                onClick={() => settleReservationManual(r)}
                                className="rounded-lg bg-blue-700 px-4 py-2 text-sm font-semibold text-white hover:bg-blue-600"
                              >
                                ✏️ Input Token & Setujui Settlement
                              </button>
                            )}

                          {!r.result_status && (
                            <button
                              onClick={() => cancelReservationReview(r)}
                              className="rounded-lg border border-amber-600/60 bg-amber-950/40 px-4 py-2 text-sm font-semibold text-amber-200 hover:bg-amber-900/50"
                            >
                              ↩️ Kembalikan Saldo ({r.reserved_topup.toLocaleString("id-ID")} tok)
                            </button>
                          )}
                        </div>
                        <p className="mt-2 text-xs text-gray-500">
                          Memerlukan konfirmasi password Admin. Kembalikan saldo jika hasil AI belum tersedia.
                        </p>
                      </div>
                    )}

                    {r.reservation_status === "cancelled" && (
                      <div className="border-t border-gray-800 pt-3">
                        <div className="flex flex-wrap gap-2">
                          <button
                            type="button"
                            onClick={() => dismissCancelledReservationReview(r)}
                            className="rounded-lg border border-gray-600 bg-gray-800 px-4 py-2 text-sm font-semibold text-gray-100 hover:bg-gray-700"
                          >
                            🗂️ Tutup & Arsipkan (Tanpa Potong Saldo)
                          </button>
                          {["received", "needs_review"].includes(r.result_status || "") &&
                            r.prompt_tokens !== null &&
                            r.completion_tokens !== null &&
                            r.total_tokens !== null &&
                            r.total_tokens > 0 &&
                            r.prompt_tokens + r.completion_tokens === r.total_tokens && (
                              <button
                                type="button"
                                onClick={() => settleReservation(r)}
                                className="rounded-lg bg-emerald-700 px-4 py-2 text-sm font-semibold text-white hover:bg-emerald-600"
                              >
                                💳 Tagih Susulan & Selesaikan ({r.total_tokens.toLocaleString("id-ID")} tok)
                              </button>
                            )}
                        </div>
                        <p className="mt-2 text-xs text-gray-500">
                          Reservasi sudah berstatus cancelled (saldo cadangan sudah dikembalikan). Pilih Tutup & Arsipkan untuk membersihkan antrean, atau Tagih Susulan jika hasil AI tetap ditagihkan.
                        </p>
                      </div>
                    )}
                  </div>
                ))
              )}
            </div>
            );
          })()}

          {/* Daftar skill */}
          {tab === "skills" && (
            <div className="mt-6 grid gap-3 md:grid-cols-2">
              {skills.map((s) => (
                <div
                  key={s.name}
                  className="rounded-xl border border-gray-800 bg-gray-900 p-4"
                >
                  <p className="font-semibold">🧩 {s.name}</p>
                  <p className="mt-1 text-xs text-gray-400">
                    {s.instruction_file} · {s.chars} karakter
                  </p>
                </div>
              ))}
              <p className="text-xs text-gray-500 md:col-span-2">
                * Mengubah isi skill bisa dilakukan lewat file di
                backend/app/skills/ lalu rebuild.
              </p>
            </div>
          )}

          {tab === "automation" && token && (
            <AutomationPanel token={token} apiUrl={API_URL} users={users} />
          )}
        </div>
      )}
      {calcOpen && (() => {
        const activeModelObj = sumopodModels.find(
          (item) => item.model_name.toLowerCase() === calcModel.trim().toLowerCase()
        );
        const curRemTok = activeModelObj ? Number(activeModelObj.remaining_tokens || 0) : 0;
        const curRemUsd = activeModelObj ? Number(activeModelObj.remaining_credit_usd || 0) : 0;
        const curKeySpend = activeModelObj ? Number(activeModelObj.latest_key_spend_usd || 0) : 0;

        const rawAmt = Math.max(0, Number(calcAmount.replace(",", ".")) || 0);
        const fxRate = Math.max(1, Number(calcRateIdr.replace(/[.,\s]/g, "")) || 16500);
        const topupUsd = calcCurrency === "USD" ? rawAmt : rawAmt / fxRate;
        const topupIdr = calcCurrency === "IDR" ? rawAmt : rawAmt * fxRate;

        const rIn = Math.max(0.0001, Number(calcPriceInPer1M.replace(",", ".")) || 0.01);
        const rOut = Math.max(0.0001, Number(calcPriceOutPer1M.replace(",", ".")) || 0.01);
        const inRatio = Math.min(100, Math.max(0, calcInputSharePct)) / 100;
        const blendedPer1M = rIn * inRatio + rOut * (1 - inRatio);

        const addedTokensFromTopup = Math.floor((topupUsd / blendedPer1M) * 1_000_000);
        const autoTargetTokens =
          calcMode === "add"
            ? Math.max(0, curRemTok) + addedTokensFromTopup
            : addedTokensFromTopup;

        const finalTargetTokens =
          calcManualTokens.trim() !== ""
            ? Math.max(0, Math.floor(Number(calcManualTokens.replace(/[.,\s]/g, "")) || 0))
            : autoTargetTokens;

        const autoTargetCreditUsd =
          calcCreditMode === "reset_zero"
            ? Number(topupUsd.toFixed(4))
            : calcCreditMode === "add"
              ? Number((Math.max(0, curRemUsd) + topupUsd).toFixed(4))
              : Number(topupUsd.toFixed(4));

        const finalTargetCreditUsd =
          calcManualCreditUsd.trim() !== ""
            ? Math.max(0, Number(calcManualCreditUsd.replace(",", ".")) || 0)
            : autoTargetCreditUsd;

        // Simulasi Paket & Margin
        const simPrice = Math.max(0, Number(pkgSimPriceIdr.replace(/[.,\s]/g, "")) || 0);
        const simTok = Math.max(0, Number(pkgSimTokens.replace(/[.,\s]/g, "")) || 0);
        const t2Ratio = Math.min(100, Math.max(0, pkgSimTier2Pct)) / 100;
        const t1CostPer1M = 0.01;
        const t2CostPer1M = 0.526; // 70% input $0.28 + 30% output $1.10
        const simBlendedUsdPer1M = t1CostPer1M * (1 - t2Ratio) + t2CostPer1M * t2Ratio;
        const simCostUsd = (simTok / 1_000_000) * simBlendedUsdPer1M;
        const simCostIdr = simCostUsd * fxRate;
        const simProfitIdr = simPrice - simCostIdr;
        const simMarginPct = simPrice > 0 ? (simProfitIdr / simPrice) * 100 : 0;
        const maxSafeTokensFullTier2 = Math.floor(((simPrice / fxRate) / t2CostPer1M) * 1_000_000);

        return (
          <div className="fixed inset-0 z-40 flex items-center justify-center overflow-y-auto bg-black/80 p-3 sm:p-4">
            <div className="my-auto w-full max-w-2xl rounded-2xl border border-gray-800 bg-gray-900 p-5 shadow-2xl">
              <div className="flex flex-wrap items-center justify-between gap-2 border-b border-gray-800 pb-3">
                <div>
                  <h2 className="text-base font-bold text-white">🧮 Kalkulator Kalibrasi & Margin Sumopod</h2>
                  <p className="text-xs text-gray-400">
                    Konversi nominal top up USD/IDR ke kuota token, koreksi kredit negatif, dan simulasi margin paket.
                  </p>
                </div>
                <button
                  type="button"
                  onClick={() => setCalcOpen(false)}
                  className="rounded-lg border border-gray-700 px-2.5 py-1 text-xs text-gray-300 hover:bg-gray-800"
                >
                  ✕ Tutup
                </button>
              </div>

              <div className="mt-3 flex gap-2">
                <button
                  type="button"
                  onClick={() => setCalcTab("calibrate")}
                  className={`rounded-lg px-3 py-1.5 text-xs font-semibold ${
                    calcTab === "calibrate"
                      ? "bg-amber-600 text-black"
                      : "border border-gray-700 text-gray-300 hover:bg-gray-800"
                  }`}
                >
                  ⚖️ Konversi Top Up & Kalibrasi Model
                </button>
                <button
                  type="button"
                  onClick={() => setCalcTab("margin")}
                  className={`rounded-lg px-3 py-1.5 text-xs font-semibold ${
                    calcTab === "margin"
                      ? "bg-blue-600 text-white"
                      : "border border-gray-700 text-gray-300 hover:bg-gray-800"
                  }`}
                >
                  📊 Simulasi Margin Paket User
                </button>
              </div>

              {calcTab === "calibrate" ? (
                <div className="mt-4 space-y-3 text-xs">
                  <div className="grid gap-3 sm:grid-cols-2">
                    <div>
                      <label className="mb-1 block text-gray-400">Model Target Sumopod</label>
                      <div className="flex gap-1.5">
                        <input
                          type="text"
                          value={calcModel}
                          onChange={(e) => {
                            const val = e.target.value;
                            setCalcModel(val);
                            const rates = getPresetRatesForModel(val);
                            setCalcPriceInPer1M(rates.inRate);
                            setCalcPriceOutPer1M(rates.outRate);
                          }}
                          placeholder="deepseek-v4-pro"
                          className="w-full rounded-lg border border-gray-700 bg-black px-3 py-2 font-mono text-white outline-none focus:border-amber-500"
                        />
                        {sumopodModels.length > 0 && (
                          <select
                            value={activeModelObj ? activeModelObj.model_name : ""}
                            onChange={(e) => {
                              const picked = sumopodModels.find((x) => x.model_name === e.target.value);
                              if (picked) {
                                calibrateSumopodModel(
                                  picked.model_name,
                                  picked.display_name,
                                  picked.remaining_tokens,
                                  picked.remaining_credit_usd,
                                  "calibrate"
                                );
                              }
                            }}
                            className="rounded-lg border border-gray-700 bg-black px-2 py-2 text-gray-200"
                          >
                            <option value="">Pilih...</option>
                            {sumopodModels.map((item) => (
                              <option key={item.model_name} value={item.model_name}>
                                {item.model_name}
                              </option>
                            ))}
                          </select>
                        )}
                      </div>
                    </div>

                    <div className="rounded-lg border border-gray-800 bg-black/60 p-2.5">
                      <p className="text-[11px] text-gray-400">Status Meteran Saat Ini</p>
                      {activeModelObj ? (
                        <div className="mt-1 flex flex-wrap justify-between gap-2 text-[11px]">
                          <span>Sisa: <strong className="text-emerald-300">{curRemTok.toLocaleString("id-ID")} tok</strong></span>
                          <span>Key: <strong className="text-gray-200">${curKeySpend.toFixed(4)}</strong></span>
                          <span>
                            Kredit:{" "}
                            <strong className={curRemUsd < 0 ? "text-red-400" : "text-amber-300"}>
                              ${curRemUsd.toFixed(4)}
                            </strong>
                          </span>
                        </div>
                      ) : (
                        <p className="mt-1 text-[11px] text-blue-300">Model baru akan ditambahkan ke meteran.</p>
                      )}
                    </div>
                  </div>

                  <div className="grid gap-3 sm:grid-cols-3">
                    <div>
                      <label className="mb-1 block text-gray-400">Nominal Top Up Sumopod</label>
                      <div className="flex">
                        <select
                          value={calcCurrency}
                          onChange={(e) => {
                            const next = e.target.value as "USD" | "IDR";
                            setCalcCurrency(next);
                            setCalcAmount(next === "USD" ? "10" : "165000");
                          }}
                          className="rounded-l-lg border border-r-0 border-gray-700 bg-gray-800 px-2.5 py-2 font-semibold text-white"
                        >
                          <option value="USD">USD ($)</option>
                          <option value="IDR">IDR (Rp)</option>
                        </select>
                        <input
                          type="text"
                          value={calcAmount}
                          onChange={(e) => setCalcAmount(e.target.value)}
                          className="w-full rounded-r-lg border border-gray-700 bg-black px-3 py-2 text-white outline-none focus:border-amber-500"
                        />
                      </div>
                      <p className="mt-1 text-[11px] text-gray-500">
                        Setara {calcCurrency === "USD" ? `Rp ${Math.round(topupIdr).toLocaleString("id-ID")}` : `$${topupUsd.toFixed(4)}`}
                      </p>
                    </div>

                    <div>
                      <label className="mb-1 block text-gray-400">Kurs 1 USD (Rp)</label>
                      <input
                        type="text"
                        value={calcRateIdr}
                        onChange={(e) => setCalcRateIdr(e.target.value)}
                        className="w-full rounded-lg border border-gray-700 bg-black px-3 py-2 text-white outline-none focus:border-amber-500"
                      />
                      <p className="mt-1 text-[11px] text-gray-500">Dipakai untuk konversi IDR ↔ USD</p>
                    </div>

                    <div>
                      <label className="mb-1 block text-gray-400">Rasio Input : Output ({calcInputSharePct}% : {100 - calcInputSharePct}%)</label>
                      <input
                        type="range"
                        min={10}
                        max={95}
                        step={5}
                        value={calcInputSharePct}
                        onChange={(e) => setCalcInputSharePct(Number(e.target.value))}
                        className="mt-2 w-full accent-amber-500"
                      />
                      <p className="mt-1 text-[11px] text-gray-500">Tarif campuran: ${blendedPer1M.toFixed(4)} / 1M tok</p>
                    </div>
                  </div>

                  <div className="grid gap-3 sm:grid-cols-2">
                    <div>
                      <label className="mb-1 block text-gray-400">Tarif Input / 1M Token ($)</label>
                      <input
                        type="text"
                        value={calcPriceInPer1M}
                        onChange={(e) => setCalcPriceInPer1M(e.target.value)}
                        className="w-full rounded-lg border border-gray-700 bg-black px-3 py-2 text-white outline-none focus:border-amber-500"
                      />
                    </div>
                    <div>
                      <label className="mb-1 block text-gray-400">Tarif Output / 1M Token ($)</label>
                      <input
                        type="text"
                        value={calcPriceOutPer1M}
                        onChange={(e) => setCalcPriceOutPer1M(e.target.value)}
                        className="w-full rounded-lg border border-gray-700 bg-black px-3 py-2 text-white outline-none focus:border-amber-500"
                      />
                    </div>
                  </div>

                  <div className="grid gap-3 sm:grid-cols-2">
                    <div>
                      <label className="mb-1 block text-gray-400">Mode Kalibrasi Token</label>
                      <select
                        value={calcMode}
                        onChange={(e) => setCalcMode(e.target.value as "add" | "replace")}
                        className="w-full rounded-lg border border-gray-700 bg-black px-3 py-2 text-white"
                      >
                        <option value="add">Tambahkan ke Sisa Token Saat Ini (+{addedTokensFromTopup.toLocaleString("id-ID")})</option>
                        <option value="replace">Timpa Total Kuota Awal (= {addedTokensFromTopup.toLocaleString("id-ID")})</option>
                      </select>
                    </div>
                    <div>
                      <label className="mb-1 block text-gray-400">Penyesuaian Kredit ($) & Reset Baseline Key</label>
                      <select
                        value={calcCreditMode}
                        onChange={(e) => setCalcCreditMode(e.target.value as "add" | "replace" | "reset_zero")}
                        className="w-full rounded-lg border border-gray-700 bg-black px-3 py-2 text-white"
                      >
                        <option value="reset_zero">Reset Negatif & Set Kredit = ${topupUsd.toFixed(4)}</option>
                        <option value="add">Tambahkan ke Kredit Positif Saat Ini</option>
                        <option value="replace">Timpa Kredit = ${topupUsd.toFixed(4)}</option>
                      </select>
                    </div>
                  </div>

                  <div className="rounded-xl border border-amber-700/50 bg-amber-950/20 p-3">
                    <div className="grid gap-3 sm:grid-cols-2">
                      <div>
                        <p className="text-[11px] text-amber-300">Target Kuota Token Baru (Bisa Diedit Manual)</p>
                        <input
                          type="text"
                          value={calcManualTokens !== "" ? calcManualTokens : String(autoTargetTokens)}
                          onChange={(e) => setCalcManualTokens(e.target.value)}
                          className="mt-1 w-full rounded-lg border border-amber-700/60 bg-black px-3 py-2 text-sm font-bold text-emerald-300 outline-none"
                        />
                        <p className="mt-1 text-[11px] text-gray-400">
                          Tambahan dari top up: +{addedTokensFromTopup.toLocaleString("id-ID")} token
                        </p>
                      </div>
                      <div>
                        <p className="text-[11px] text-amber-300">Target Saldo Kredit USD Baru (Bisa Diedit Manual)</p>
                        <input
                          type="text"
                          value={calcManualCreditUsd !== "" ? calcManualCreditUsd : autoTargetCreditUsd.toFixed(4)}
                          onChange={(e) => setCalcManualCreditUsd(e.target.value)}
                          className="mt-1 w-full rounded-lg border border-amber-700/60 bg-black px-3 py-2 text-sm font-bold text-amber-200 outline-none"
                        />
                        <p className="mt-1 text-[11px] text-gray-400">
                          Baseline Key Spend akan otomatis diselaraskan ke nilai terbaru saat disimpan.
                        </p>
                      </div>
                    </div>
                  </div>

                  <div className="flex flex-wrap justify-end gap-2 pt-2">
                    <button
                      type="button"
                      onClick={() => setCalcOpen(false)}
                      className="rounded-lg border border-gray-700 px-4 py-2 text-gray-300 hover:bg-gray-800"
                    >
                      Batal
                    </button>
                    <button
                      type="button"
                      onClick={() => {
                        const mName = calcModel.trim();
                        if (!mName) {
                          setError("Nama model Sumopod wajib diisi.");
                          return;
                        }
                        setCalcOpen(false);
                        requestAdminPassword({
                          title: `Kalibrasi ${mName} → ${finalTargetTokens.toLocaleString("id-ID")} token ($${finalTargetCreditUsd.toFixed(4)})`,
                          url: `${API_URL}/api/v1/admin/sumopod-models`,
                          method: "POST",
                          body: {
                            model_name: mName,
                            display_name: calcDisplayName.trim() || mName,
                            current_tokens: finalTargetTokens,
                            current_credit_usd: finalTargetCreditUsd,
                          },
                          successMessage: `Kalibrasi ${mName} (${finalTargetTokens.toLocaleString("id-ID")} token / $${finalTargetCreditUsd.toFixed(4)}) berhasil disimpan.`,
                        });
                      }}
                      className="rounded-lg bg-amber-600 px-4 py-2 font-semibold text-black hover:bg-amber-500"
                    >
                      ⚖️ Terapkan ke Kalibrasi Model
                    </button>
                  </div>
                </div>
              ) : (
                <div className="mt-4 space-y-3 text-xs">
                  <div className="grid gap-3 sm:grid-cols-3">
                    <div>
                      <label className="mb-1 block text-gray-400">Harga Jual Paket / Top Up (Rp)</label>
                      <input
                        type="text"
                        value={pkgSimPriceIdr}
                        onChange={(e) => setPkgSimPriceIdr(e.target.value)}
                        className="w-full rounded-lg border border-gray-700 bg-black px-3 py-2 text-white outline-none focus:border-blue-500"
                      />
                    </div>
                    <div>
                      <label className="mb-1 block text-gray-400">Kuota Token Diberikan ke User</label>
                      <input
                        type="text"
                        value={pkgSimTokens}
                        onChange={(e) => setPkgSimTokens(e.target.value)}
                        className="w-full rounded-lg border border-gray-700 bg-black px-3 py-2 text-white outline-none focus:border-blue-500"
                      />
                    </div>
                    <div>
                      <label className="mb-1 block text-gray-400">Proporsi Pemakaian Tier 2 Pro ({pkgSimTier2Pct}%)</label>
                      <input
                        type="range"
                        min={0}
                        max={100}
                        step={5}
                        value={pkgSimTier2Pct}
                        onChange={(e) => setPkgSimTier2Pct(Number(e.target.value))}
                        className="mt-2 w-full accent-blue-500"
                      />
                      <p className="mt-1 text-[11px] text-gray-500">
                        Tier 1: {100 - pkgSimTier2Pct}% · Tier 2: {pkgSimTier2Pct}%
                      </p>
                    </div>
                  </div>

                  <div className="grid gap-3 rounded-xl border border-gray-800 bg-black/60 p-3 sm:grid-cols-4">
                    <div>
                      <p className="text-[11px] text-gray-400">Estimasi Modal API</p>
                      <p className="mt-1 text-sm font-bold text-gray-200">
                        Rp {Math.round(simCostIdr).toLocaleString("id-ID")}
                      </p>
                      <p className="text-[10px] text-gray-500">(${simCostUsd.toFixed(4)})</p>
                    </div>
                    <div>
                      <p className="text-[11px] text-gray-400">Laba Kotor</p>
                      <p className={`mt-1 text-sm font-bold ${simProfitIdr >= 0 ? "text-emerald-300" : "text-red-400"}`}>
                        Rp {Math.round(simProfitIdr).toLocaleString("id-ID")}
                      </p>
                    </div>
                    <div>
                      <p className="text-[11px] text-gray-400">Margin Bersih</p>
                      <p className={`mt-1 text-sm font-bold ${simMarginPct >= 40 ? "text-emerald-300" : simMarginPct >= 15 ? "text-amber-300" : "text-red-400"}`}>
                        {simMarginPct.toFixed(1)}%
                      </p>
                    </div>
                    <div>
                      <p className="text-[11px] text-gray-400">Batas Aman 100% Tier 2</p>
                      <p className="mt-1 text-sm font-bold text-purple-300">
                        {maxSafeTokensFullTier2.toLocaleString("id-ID")} tok
                      </p>
                      <p className="text-[10px] text-gray-500">Titik impas jika full /pro</p>
                    </div>
                  </div>
                </div>
              )}
            </div>
          </div>
        );
      })()}

      {pendingAdminAction && (
        <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/70 p-4">
          <div
            role="dialog"
            aria-modal="true"
            aria-labelledby="admin-password-title"
            className="w-full max-w-md rounded-2xl border border-gray-700 bg-gray-900 p-5 shadow-2xl"
          >
            <h2
              id="admin-password-title"
              className="text-lg font-semibold text-white"
            >
              Verifikasi Password Admin
            </h2>

            <p className="mt-2 text-sm text-gray-300">
              {pendingAdminAction.title}
            </p>

            <p className="mt-2 text-xs text-gray-400">
              Masukkan password akun admin yang sedang login untuk melanjutkan.
            </p>

            <form
              className="mt-4 space-y-4"
              onSubmit={(event) => {
                event.preventDefault();
                submitAdminPassword();
              }}
            >
              <input
                type="password"
                autoComplete="current-password"
                autoFocus
                value={adminPassword}
                onChange={(event) => setAdminPassword(event.target.value)}
                placeholder="Password login admin"
                disabled={adminActionBusy}
                className="w-full rounded-lg border border-gray-700 bg-black px-3 py-3 text-sm text-white outline-none focus:border-blue-500"
              />

              <div className="flex justify-end gap-2">
                <button
                  type="button"
                  disabled={adminActionBusy}
                  onClick={() => {
                    setPendingAdminAction(null);
                    setAdminPassword("");
                    setError(null);
                  }}
                  className="rounded-lg border border-gray-700 px-4 py-2 text-sm text-gray-300 hover:bg-gray-800 disabled:opacity-50"
                >
                  Batal
                </button>

                <button
                  type="submit"
                  disabled={adminActionBusy || !adminPassword.trim()}
                  className="rounded-lg bg-blue-600 px-4 py-2 text-sm font-semibold text-white hover:bg-blue-500 disabled:cursor-not-allowed disabled:opacity-50"
                >
                  {adminActionBusy ? "Memproses..." : "Konfirmasi"}
                </button>
              </div>
            </form>
          </div>
        </div>
      )}
    </main>
  );
}


function ErrorBoundary({ children, fallback }: { children: React.ReactNode; fallback?: React.ReactNode }) {
  const [hasError, setHasError] = useState<boolean>(false);

  if (hasError) {
    return fallback || (
      <div className="rounded-xl border border-red-700/50 bg-red-900/30 p-4 text-sm text-red-200">
        <p className="font-semibold">⚠ Bagian sistem tidak dapat dimuat.</p>
        <p className="mt-1 text-xs text-red-400">Silakan perbarui halaman atau coba lagi nanti.</p>
      </div>
    );
  }

  return <>{children}</>;
}

function SystemOverviewSection({ data, onRefresh }: { data: SystemOverview | null; onRefresh: () => void }) {
  try {
    return SystemOverviewSectionRender({ data, onRefresh });
  } catch {
    return (
      <div className="rounded-xl border border-red-700/50 bg-red-900/30 p-4 text-sm text-red-200">
        <p className="font-semibold">⚠ Bagian sistem tidak dapat dimuat.</p>
        <p className="mt-1 text-xs text-red-400">Silakan perbarui halaman atau coba lagi nanti.</p>
      </div>
    );
  }
}

function SystemOverviewSectionRender({ data, onRefresh }: { data: SystemOverview | null; onRefresh: () => void }) {
  const provider = (data?.provider || {}) as Record<string, { configured?: boolean; model?: string; daily_limit?: number; cooldown?: boolean } | undefined>;
  const safe = (v: unknown, suffix = "") => (v === null || v === undefined ? "—" : String(v));
  const riskRows = Array.isArray(data?.storage_risk_users) ? data.storage_risk_users : [];
  const risks = riskRows.length;
  const loadingEmpty = !data;
  const errors = Array.isArray(data?.errors) ? data.errors : [];
  const topLogin = Array.isArray(data?.top_login_attempts_24h) ? data.top_login_attempts_24h : [];
  return (
    <div className="mt-6 space-y-4">
      <div className="flex flex-wrap items-center justify-between gap-3 rounded-xl border border-gray-800 bg-gray-900 p-4">
        <div>
          <h2 className="font-semibold">🛡 Kesehatan Sistem</h2>
          <p className="mt-1 text-xs text-gray-400">
            Ringkasan read-only: provider AI, mesin embedding RAG, ruang semantic
            cache, sesi login, risiko storage, dan kebijakan anti-gagal (B9/B7/E19).
            Hanya membaca data; tidak ada aksi dari tab ini.
          </p>
        </div>
        <button
          type="button"
          onClick={onRefresh}
          className="rounded-lg border border-gray-700 px-4 py-2 text-sm text-gray-300 hover:bg-gray-800"
        >
          ⟳ Perbarui
        </button>
      </div>

      {errors.length > 0 && (
        <div className="rounded-xl border border-amber-700/50 bg-amber-950/30 p-4 text-xs text-amber-200">
          <p className="font-semibold">⚠ Bagian tidak dapat dibaca</p>
          <ul className="mt-1 list-inside list-disc">
            {errors.map((e: unknown, i: number) => <li key={i}>{String(e)}</li>)}
          </ul>
        </div>
      )}

      <div className="grid gap-3 md:grid-cols-2 xl:grid-cols-4">
        <StatCard icon="🧠" label="Engine Embedding RAG" value={typeof data?.embedding_engine === "string" && data.embedding_engine.length > 0 ? 1 : 0} className="col-span-2 xl:col-span-1" />
        <StatCard icon="📦" label="Chunk RAG terindeks" value={typeof data?.rag_chunks === "number" ? data.rag_chunks : 0} className="xl:col-span-1" />
        <StatCard icon="👥" label="Pengguna dengan chunk" value={typeof data?.rag_users === "number" ? data.rag_users : 0} className="xl:col-span-1" />
        <StatCard icon="🪙" label="Sesi refresh aktif" value={typeof data?.active_sessions === "number" ? data.active_sessions : 0} className="xl:col-span-1" />
        <StatCard icon="🔐" label="Percobaan login 1 jam" value={typeof data?.login_attempts_1h === "number" ? data.login_attempts_1h : 0} className="xl:col-span-1" />
        <StatCard icon="💾" label="Baris semantic cache" value={typeof data?.semantic_cache?.row_count === "number" ? data.semantic_cache.row_count : 0} className="xl:col-span-1" />
        <StatCard icon="⚠️" label="Pengguna risiko storage" value={typeof data?.storage_risk_count === "number" ? data.storage_risk_count : 0} className="xl:col-span-1" />
        <StatCard icon="🔁" label="Sesi refresh 30 hari" value={typeof data?.active_sessions_30d === "number" ? data.active_sessions_30d : 0} className="xl:col-span-1" />
        <div className="col-span-2 flex flex-col justify-between rounded-lg border border-gray-800 bg-gray-900 p-2.5 xl:col-span-2">
          <div className="flex items-center justify-between gap-1.5">
            <span className="text-sm leading-none">🧩</span>
            <span className="truncate text-[11px] text-gray-400">Mesin / TTL / Threshold</span>
          </div>
          <p className="mt-1.5 text-xs leading-relaxed text-gray-300">
            {safe(data?.embedding_engine)} · cache TTL {safe(data?.semantic_cache?.ttl_hours)} jam ·
            threshold {safe(data?.semantic_cache?.threshold)}
          </p>
        </div>
      </div>

      <div className="rounded-xl border border-gray-800 bg-gray-900 p-4">
        <h3 className="text-sm font-semibold">Provider AI (rute Groq → OpenRouter → Sumopod)</h3>
        <div className="mt-2 grid gap-2 md:grid-cols-3">
          {["groq", "openrouter", "sumopod_fallback"].map((key) => {
            const info = provider[key];
            const configured = info?.configured === true || (key === "sumopod_fallback" && !!info?.model);
            return (
              <div key={key} className="rounded-lg border border-gray-800 bg-black/40 p-3">
                <div className="flex items-center justify-between gap-2">
                  <span className="text-xs font-semibold uppercase tracking-wide text-gray-400">{key}</span>
                  <span className={`rounded-full px-2 py-0.5 text-[10px] font-bold ${configured ? "bg-emerald-700/40 text-emerald-200" : "bg-red-900/50 text-red-300"}`}>
                    {configured ? "SIAP" : "BELUM"}
                  </span>
                </div>
                <p className="mt-1 truncate text-xs text-gray-300" title={info?.model || ""}>{safe(info?.model, info?.model ? "" : "")}</p>
                {info?.daily_limit !== undefined && (
                  <p className="text-[11px] text-gray-400">Batas harian: {safe(info.daily_limit)}</p>
                )}
                {info?.cooldown && (
                  <p className="text-[11px] text-amber-300">⚠ Cooldown aktif</p>
                )}
              </div>
            );
          })}
        </div>
      </div>

      <div className="grid gap-3 md:grid-cols-2">
        <div className="rounded-xl border border-gray-800 bg-gray-900 p-4">
          <h3 className="text-sm font-semibold">Keamanan & sesi (B9/B7)</h3>
          <ul className="mt-2 space-y-1 text-xs text-gray-300">
            <li>Token akses 15 menit · refresh 30 hari, dapat dicabut per perangkat.</li>
            <li>Total sesi refresh aktif: {safe(data?.active_sessions)} (30 hari: {safe(data?.active_sessions_30d)}).</li>
            <li>Percobaan login 1 jam: {safe(data?.login_attempts_1h)} (batas per akun/IP: 5 per 60 dtk).</li>
          </ul>
          <p className="mt-2 text-[11px] text-gray-500">
            Bucket login 24 jam terakhir (hash kunci SHA-256):
          </p>
          <ul className="mt-1 font-mono text-[11px] text-gray-400">
            {topLogin.slice(0, 5).map((r: unknown, i: number) => {
              const row = r as { count?: number; key_hash?: string } | undefined;
              return (
                <li key={i}>{row?.count ?? 0} percobaan · {(row?.key_hash ?? "").slice(0, 16)}…</li>
              );
            })}
            {topLogin.length === 0 && <li>Tidak ada data</li>}
          </ul>
        </div>
        <div className="rounded-xl border border-gray-800 bg-gray-900 p-4">
          <h3 className="text-sm font-semibold">Risiko storage (upaya purge)</h3>
          {loadingEmpty && risks === 0 ? (
            <p className="mt-2 text-xs text-gray-400">Memuat…</p>
          ) : risks === 0 ? (
            <p className="mt-2 text-xs text-emerald-300">Tidak ada akun berisiko dalam cakupan (≤500 user).</p>
          ) : (
            <div className="mt-2 max-h-64 overflow-auto">
              <table className="w-full text-xs">
                <thead>
                  <tr className="text-left text-gray-400">
                    <th className="py-1">Status</th><th className="py-1">Email</th><th className="py-1 text-right">Upload</th>
                  </tr>
                </thead>
                <tbody>
                  {riskRows.map((r: unknown, i: number) => {
                    const row = r as { status?: string; email?: string; upload_allowed?: boolean } | undefined;
                    return (
                      <tr key={i} className="border-t border-gray-800">
                        <td className="py-1 text-amber-300">{row?.status ?? "—"}</td>
                        <td className="py-1 text-gray-300">{row?.email ?? "—"}</td>
                        <td className="py-1 text-right text-gray-400">{row?.upload_allowed === false ? "terkunci" : "—"}</td>
                      </tr>
                    );
                  })}
                </tbody>
              </table>
            </div>
          )}
          <p className="mt-2 text-[11px] text-gray-500">
            Status: grace / upload_locked / purge_due / akun signup berbayar kedaluwarsa.
          </p>
        </div>
      </div>

      {loadingEmpty && (
        <p className="text-xs text-gray-500">Memuat data sistem…</p>
      )}
    </div>
  );
}

function StatCard({ icon, label, value, className = "" }: { icon: string; label: string; value: number; className?: string }) { return (<div className={`flex flex-col justify-between rounded-lg border border-gray-800 bg-gray-900 p-2.5 ${className}`}><div className="flex items-center justify-between gap-1.5"><span className="text-sm leading-none">{icon}</span><span className="truncate text-[11px] text-gray-400">{label}</span></div><p className="mt-1.5 text-base font-bold leading-tight text-white sm:text-lg">{value.toLocaleString("id-ID")}</p></div>); }

function IconBtn({ children, onClick, title, variant = "neutral" }: {
  children: React.ReactNode; onClick: () => void; title: string;
  variant?: "neutral" | "amber" | "emerald" | "blue" | "red";
}) {
  const c = {
    neutral: "border-gray-700 text-gray-300 hover:bg-gray-800",
    amber: "border-amber-700/70 text-amber-300 hover:bg-amber-950/50",
    emerald: "border-emerald-700/70 text-emerald-300 hover:bg-emerald-950/50",
    blue: "border-blue-700/70 text-blue-300 hover:bg-blue-950/50",
    red: "border-red-700/70 text-red-300 hover:bg-red-950/50",
  }[variant];
  return <button type="button" onClick={onClick} title={title} aria-label={title} className={`inline-flex h-8 w-8 items-center justify-center rounded-lg border transition-colors ${c}`}>{children}</button>;
}
