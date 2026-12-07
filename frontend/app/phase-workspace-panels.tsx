"use client";

import { useCallback, useEffect, useRef, useState } from "react";

const API_URL = process.env.NEXT_PUBLIC_API_URL || "";

type WorkspaceFileItem = {
  id: string;
  filename: string;
  chars?: number;
};

type PersonaPayload = {
  persona_name?: string;
  system_prompt?: string;
  memories?: string[];
};

type SyncStatusPayload = {
  telegram_linked: boolean;
  telegram_username?: string | null;
  auto_sync_enabled: boolean;
  active_telegram_conversation_id?: string | null;
  active_telegram_conversation?: { id: string; title: string } | null;
};

type AutomationLimitsPayload = {
  package_code?: string;
  package_name?: string;
  max_active_automations?: number | null;
  active_automations_count?: number;
  max_daily_executions?: number | null;
  today_executions_count?: number;
  daily_token_limit?: number | null;
  topup_balance?: number;
};

type AdminMonitoringPayload = {
  total_users?: number;
  active_users?: number;
  total_executions_24h?: number;
  failed_executions_24h?: number;
  total_tokens_24h?: number;
  pending_topups?: number;
};

export function RagPersonaSidebarPanel({ token }: { token: string }) {
  const [openSection, setOpenSection] = useState<"rag" | "persona" | null>(null);
  const [files, setFiles] = useState<WorkspaceFileItem[]>([]);
  const [pinnedIds, setPinnedIds] = useState<string[]>([]);
  const [ragQuery, setRagQuery] = useState("");
  const [personaName, setPersonaName] = useState("");
  const [systemPrompt, setSystemPrompt] = useState("");
  const [memories, setMemories] = useState<string[]>([]);
  const [newMemory, setNewMemory] = useState("");
  const [busy, setBusy] = useState(false);
  const [notice, setNotice] = useState<string | null>(null);

  const authHeaders = useCallback(
    () => ({
      "Content-Type": "application/json",
      Authorization: `Bearer ${token}`,
    }),
    [token]
  );

  const loadRag = useCallback(async () => {
    try {
      const [fRes, rRes] = await Promise.all([
        fetch(`${API_URL}/api/v1/files/workspace`, {
          headers: { Authorization: `Bearer ${token}` },
          cache: "no-store",
        }),
        fetch(`${API_URL}/api/v1/files/workspace/rag`, {
          headers: { Authorization: `Bearer ${token}` },
          cache: "no-store",
        }),
      ]);
      if (fRes.ok) {
        const fData = await fRes.json();
        const rawList = Array.isArray(fData)
          ? fData
          : fData.files || fData.items || fData.data || [];
        const normalized: WorkspaceFileItem[] = rawList
          .map((item: Record<string, unknown>) => ({
            id: String(item.id || item.file_id || ""),
            filename: String(item.filename || item.name || item.title || item.id || "File"),
            chars: typeof item.chars === "number" ? item.chars : undefined,
          }))
          .filter((x: WorkspaceFileItem) => Boolean(x.id));
        setFiles(normalized);
      }
      if (rRes.ok) {
        const rData = await rRes.json();
        const rawPinned =
          rData.pinned_file_ids ||
          rData.file_ids ||
          (Array.isArray(rData.pinned_files)
            ? rData.pinned_files.map((x: Record<string, unknown>) => x.id || x.file_id)
            : Array.isArray(rData.files)
            ? rData.files.map((x: Record<string, unknown>) => x.id || x.file_id)
            : []);
        const ids = (Array.isArray(rawPinned) ? rawPinned : [])
          .map((v: unknown) => String(v || ""))
          .filter(Boolean);
        setPinnedIds(ids);
      }
    } catch {
      // Abaikan jika endpoint belum tersedia pada sesi awal
    }
  }, [token]);

  const loadPersona = useCallback(async () => {
    try {
      const res = await fetch(`${API_URL}/api/v1/files/workspace/persona`, {
        headers: { Authorization: `Bearer ${token}` },
        cache: "no-store",
      });
      if (res.ok) {
        const data: PersonaPayload = await res.json();
        setPersonaName(data.persona_name || "");
        setSystemPrompt(data.system_prompt || "");
        setMemories(Array.isArray(data.memories) ? data.memories : []);
      }
    } catch {
      // Abaikan error jaringan sesaat
    }
  }, [token]);

  useEffect(() => {
    void loadRag();
    void loadPersona();
    const onRefresh = () => {
      void loadRag();
      void loadPersona();
    };
    window.addEventListener("oma-storage-updated", onRefresh);
    window.addEventListener("focus", onRefresh);
    const timer = window.setInterval(() => void loadRag(), 6000);
    return () => {
      window.removeEventListener("oma-storage-updated", onRefresh);
      window.removeEventListener("focus", onRefresh);
      window.clearInterval(timer);
    };
  }, [loadRag, loadPersona]);

  async function togglePinFile(fileId: string) {
    const isPinned = pinnedIds.includes(fileId);
    if (!isPinned && pinnedIds.length >= 5) {
      setNotice("Batas maksimal 5 file RAG tercapai. Lepas salah satu pin dulu.");
      return;
    }
    setBusy(true);
    setNotice(null);
    try {
      const res = await fetch(
        isPinned
          ? `${API_URL}/api/v1/files/workspace/rag/${encodeURIComponent(fileId)}`
          : `${API_URL}/api/v1/files/workspace/rag`,
        isPinned
          ? { method: "DELETE", headers: { Authorization: `Bearer ${token}` } }
          : {
              method: "POST",
              headers: authHeaders(),
              body: JSON.stringify({ file_id: fileId }),
            }
      );
      const data = await res.json().catch(() => ({}));
      if (!res.ok) {
        setNotice(data.detail || "Gagal memperbarui Pin RAG.");
        return;
      }
      await loadRag();
      window.dispatchEvent(new Event("oma-storage-updated"));
      setNotice(isPinned ? "File dilepas dari RAG." : "File di-pin ke RAG.");
    } finally {
      setBusy(false);
    }
  }

  async function savePersona(
    nextName = personaName,
    nextPrompt = systemPrompt,
    nextMemories = memories
  ) {
    setBusy(true);
    setNotice(null);
    try {
      const res = await fetch(`${API_URL}/api/v1/files/workspace/persona`, {
        method: "PUT",
        headers: authHeaders(),
        body: JSON.stringify({
          persona_name: nextName.trim() || undefined,
          system_prompt: nextPrompt.trim() || undefined,
          memories: nextMemories,
        }),
      });
      const data = await res.json().catch(() => ({}));
      if (!res.ok) {
        setNotice(data.detail || "Gagal menyimpan persona.");
        return;
      }
      setNotice("Persona & memori tersimpan.");
    } finally {
      setBusy(false);
    }
  }

  async function resetPersona() {
    setPersonaName("");
    setSystemPrompt("");
    setMemories([]);
    await savePersona("", "", []);
    setNotice("Persona direset ke pengaturan standar.");
  }

  async function handleAddMemory() {
    const clean = newMemory.trim();
    if (!clean) return;
    const updated = [...memories, clean];
    setMemories(updated);
    setNewMemory("");
    await savePersona(personaName, systemPrompt, updated);
  }

  async function handleDeleteMemory(index: number) {
    const updated = memories.filter((_, idx) => idx !== index);
    setMemories(updated);
    await savePersona(personaName, systemPrompt, updated);
  }

  const filteredFiles = files.filter((f) =>
    !ragQuery.trim()
      ? true
      : (f.filename || f.id).toLowerCase().includes(ragQuery.trim().toLowerCase())
  );

  return (
    <div className="w-full">
      <div className="grid grid-cols-2 gap-1.5">
        <button
          type="button"
          onClick={() => {
            setOpenSection((prev) => (prev === "rag" ? null : "rag"));
            void loadRag();
          }}
          className={`flex h-8 w-full items-center justify-center gap-1 whitespace-nowrap rounded-lg border px-1.5 text-[11px] font-medium transition ${
            openSection === "rag"
              ? "border-blue-600 bg-blue-950/50 text-blue-200"
              : "border-gray-800 bg-neutral-950 text-gray-300 hover:bg-gray-900"
          }`}
        >
          <span>📌</span>
          <span>RAG ({pinnedIds.length}/5)</span>
        </button>
        <button
          type="button"
          onClick={() => {
            setOpenSection((prev) => (prev === "persona" ? null : "persona"));
            void loadPersona();
          }}
          className={`flex h-8 w-full items-center justify-center gap-1 whitespace-nowrap rounded-lg border px-1.5 text-[11px] font-medium transition ${
            openSection === "persona"
              ? "border-blue-600 bg-blue-950/50 text-blue-200"
              : "border-gray-800 bg-neutral-950 text-gray-300 hover:bg-gray-900"
          }`}
        >
          <span>🧠</span>
          <span>Persona ({memories.length})</span>
        </button>
      </div>

      {personaName.trim() && openSection !== "persona" && (
        <p className="mt-1.5 truncate text-[11px] text-gray-400">
          Aktif: <span className="text-gray-200">{personaName.trim()}</span>
        </p>
      )}

      {notice && <p className="mt-1.5 text-[11px] text-emerald-400">{notice}</p>}

      {openSection === "rag" && (
        <div className="mt-2 space-y-2 border-t border-gray-800/80 pt-2">
          <div className="flex items-center gap-1.5">
            <input
              type="text"
              value={ragQuery}
              onChange={(e) => setRagQuery(e.target.value)}
              placeholder="Cari file workspace..."
              className="min-w-0 flex-1 rounded-lg border border-gray-800 bg-neutral-950 px-2 py-1 text-xs text-gray-200 outline-none focus:border-gray-600"
            />
            <button
              type="button"
              disabled={busy}
              onClick={() => void loadRag()}
              title="Muat ulang daftar file RAG"
              className="shrink-0 rounded-lg border border-gray-800 bg-neutral-950 px-2 py-1 text-[11px] text-gray-300 hover:bg-gray-900 disabled:opacity-40"
            >
              ↻
            </button>
          </div>
          {pinnedIds.length >= 5 && (
            <p className="text-[10px] text-amber-300">
              Pin penuh (5/5). Lepas pin file lain untuk menambah baru.
            </p>
          )}
          {filteredFiles.length === 0 ? (
            <p className="text-[11px] text-gray-500">
              Belum ada file di Workspace. Lampirkan file di chat untuk di-pin ke RAG.
            </p>
          ) : (
            <div className="max-h-48 space-y-1 overflow-y-auto pr-0.5">
              {filteredFiles.slice(0, 20).map((f) => {
                const pinned = pinnedIds.includes(f.id);
                return (
                  <div
                    key={f.id}
                    className="flex items-center justify-between gap-1.5 rounded-lg border border-gray-800/80 bg-neutral-950 px-2 py-1.5"
                  >
                    <div className="min-w-0 flex-1">
                      <p className="truncate text-[11px] text-gray-200" title={f.filename}>
                        {f.filename}
                      </p>
                      <p className="truncate text-[10px] text-gray-500">{f.id}</p>
                    </div>
                    <button
                      type="button"
                      disabled={busy || (!pinned && pinnedIds.length >= 5)}
                      onClick={() => void togglePinFile(f.id)}
                      className={`shrink-0 rounded px-2 py-0.5 text-[10px] font-medium transition disabled:opacity-40 ${
                        pinned
                          ? "bg-emerald-900/60 text-emerald-300 hover:bg-emerald-900"
                          : "bg-gray-800 text-gray-300 hover:bg-gray-700"
                      }`}
                    >
                      {pinned ? "Lepas" : "Pin"}
                    </button>
                  </div>
                );
              })}
            </div>
          )}
        </div>
      )}

      {openSection === "persona" && (
        <div className="mt-2 space-y-2 border-t border-gray-800/80 pt-2">
          <input
            type="text"
            value={personaName}
            onChange={(e) => setPersonaName(e.target.value)}
            placeholder="Nama persona (mis. Dosen Teknik)"
            className="w-full rounded-lg border border-gray-800 bg-neutral-950 px-2 py-1 text-xs text-gray-200 outline-none focus:border-gray-600"
          />
          <textarea
            rows={2}
            value={systemPrompt}
            onChange={(e) => setSystemPrompt(e.target.value)}
            placeholder="Gaya bahasa / instruksi tetap..."
            className="w-full rounded-lg border border-gray-800 bg-neutral-950 px-2 py-1 text-xs text-gray-200 outline-none focus:border-gray-600"
          />
          <div className="flex items-center gap-1.5">
            <button
              type="button"
              disabled={busy}
              onClick={() => void savePersona()}
              className="flex-1 rounded-lg border border-gray-700 bg-gray-900 py-1 text-[11px] font-medium text-gray-200 hover:bg-gray-800 disabled:opacity-40"
            >
              Simpan Persona
            </button>
            <button
              type="button"
              disabled={busy}
              onClick={() => void resetPersona()}
              className="rounded-lg border border-gray-800 bg-neutral-950 px-2 py-1 text-[11px] text-gray-400 hover:bg-gray-900 hover:text-gray-200 disabled:opacity-40"
            >
              Reset
            </button>
          </div>
          <div className="space-y-1 pt-1">
            <div className="flex gap-1">
              <input
                type="text"
                value={newMemory}
                onChange={(e) => setNewMemory(e.target.value)}
                placeholder="Tambah fakta / memori..."
                className="min-w-0 flex-1 rounded-lg border border-gray-800 bg-neutral-950 px-2 py-1 text-xs text-gray-200 outline-none focus:border-gray-600"
              />
              <button
                type="button"
                disabled={busy || !newMemory.trim()}
                onClick={() => void handleAddMemory()}
                className="rounded-lg border border-gray-700 bg-gray-900 px-2 py-1 text-xs text-gray-200 hover:bg-gray-800 disabled:opacity-40"
              >
                +
              </button>
            </div>
            {memories.map((mem, idx) => (
              <div
                key={`${idx}-${mem.slice(0, 12)}`}
                className="flex items-center justify-between gap-1.5 rounded bg-neutral-950 px-2 py-1 text-[11px] text-gray-300"
              >
                <span className="truncate">{mem}</span>
                <button
                  type="button"
                  disabled={busy}
                  onClick={() => void handleDeleteMemory(idx)}
                  className="text-gray-500 hover:text-red-400"
                  title="Hapus memori"
                >
                  ×
                </button>
              </div>
            ))}
          </div>
        </div>
      )}
    </div>
  );
}

export function TelegramSyncBadge({
  token,
  activeConversationId,
}: {
  token: string;
  activeConversationId: string | null;
}) {
  const [status, setStatus] = useState<SyncStatusPayload | null>(null);
  const [busy, setBusy] = useState(false);

  const loadStatus = useCallback(async () => {
    try {
      const res = await fetch(`${API_URL}/api/v1/conversations/sync/status`, {
        headers: { Authorization: `Bearer ${token}` },
        cache: "no-store",
      });
      if (res.ok) {
        setStatus(await res.json());
      }
    } catch {
      // Abaikan jika belum tersedia
    }
  }, [token]);

  useEffect(() => {
    void loadStatus();
  }, [loadStatus, activeConversationId]);

  if (!status || !status.telegram_linked) return null;

  async function toggleAutoSync() {
    if (!status) return;
    setBusy(true);
    try {
      const res = await fetch(`${API_URL}/api/v1/conversations/sync/settings`, {
        method: "PUT",
        headers: {
          "Content-Type": "application/json",
          Authorization: `Bearer ${token}`,
        },
        body: JSON.stringify({ auto_sync_enabled: !status.auto_sync_enabled }),
      });
      if (res.ok) {
        setStatus(await res.json());
      }
    } finally {
      setBusy(false);
    }
  }

  async function pushCurrentThread() {
    if (!activeConversationId) return;
    setBusy(true);
    try {
      const res = await fetch(
        `${API_URL}/api/v1/conversations/${encodeURIComponent(activeConversationId)}/sync-telegram`,
        {
          method: "POST",
          headers: { Authorization: `Bearer ${token}` },
        }
      );
      if (res.ok) {
        await loadStatus();
      }
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="flex w-full items-center gap-1.5">
      <button
        type="button"
        disabled={busy}
        onClick={() => void toggleAutoSync()}
        title="Klik untuk mengubah status Auto-Sync thread Web & Telegram"
        className={`flex h-8 flex-1 items-center justify-center whitespace-nowrap rounded-lg border px-2.5 text-[11px] font-medium transition ${
          status.auto_sync_enabled
            ? "border-emerald-800/70 bg-emerald-950/40 text-emerald-300"
            : "border-gray-800 bg-neutral-950 text-gray-300 hover:bg-gray-900"
        }`}
      >
        Sync Web - Telegram : {status.auto_sync_enabled ? "On" : "Off"}
      </button>
      {activeConversationId && (
        <button
          type="button"
          disabled={busy}
          onClick={() => void pushCurrentThread()}
          title="Jadikan sesi chat ini sebagai thread aktif di Telegram"
          className="h-8 shrink-0 rounded-lg border border-gray-800 bg-neutral-950 px-2 text-[11px] text-gray-300 hover:bg-gray-900 disabled:opacity-40"
        >
          Kirim ke TG
        </button>
      )}
    </div>
  );
}

export function VoiceToTextButton({
  token,
  onTranscript,
  disabled = false,
}: {
  token: string;
  onTranscript: (text: string) => void;
  disabled?: boolean;
}) {
  const recRef = useRef<MediaRecorder | null>(null);
  const chunksRef = useRef<BlobPart[]>([]);
  const [recording, setRecording] = useState(false);
  const [transcribing, setTranscribing] = useState(false);

  async function handleToggle() {
    if (recording) {
      recRef.current?.stop();
      setRecording(false);
      return;
    }
    try {
      const stream = await navigator.mediaDevices.getUserMedia({ audio: true });
      const mime = MediaRecorder.isTypeSupported("audio/webm;codecs=opus")
        ? "audio/webm;codecs=opus"
        : "audio/webm";
      const rec = new MediaRecorder(stream, { mimeType: mime });
      chunksRef.current = [];
      rec.ondataavailable = (ev) => {
        if (ev.data && ev.data.size > 0) chunksRef.current.push(ev.data);
      };
      rec.onstop = async () => {
        stream.getTracks().forEach((t) => t.stop());
        const blob = new Blob(chunksRef.current, { type: mime });
        const file = new File([blob], "voice_prompt.webm", { type: mime });
        setTranscribing(true);
        try {
          const fd = new FormData();
          fd.append("file", file);
          const res = await fetch(`${API_URL}/api/v1/files/transcribe`, {
            method: "POST",
            headers: { Authorization: `Bearer ${token}` },
            body: fd,
          });
          const data = await res.json().catch(() => ({}));
          if (res.ok && data.transcript) {
            onTranscript(String(data.transcript));
          }
        } finally {
          setTranscribing(false);
        }
      };
      recRef.current = rec;
      rec.start();
      setRecording(true);
    } catch {
      // Izin mikrofon ditolak atau tidak tersedia
    }
  }

  return (
    <button
      type="button"
      disabled={disabled || transcribing}
      onClick={() => void handleToggle()}
      title={recording ? "Hentikan & ubah suara menjadi teks" : "Dikte suara langsung ke kotak teks"}
      aria-label={recording ? "Hentikan dikte suara" : "Dikte suara ke teks"}
      className={`h-[42px] shrink-0 rounded-xl border px-2.5 text-xs font-medium transition disabled:opacity-40 ${
        recording
          ? "animate-pulse border-red-500 bg-red-600/30 text-red-200"
          : "border-neutral-700 bg-transparent text-gray-300 hover:bg-neutral-800"
      }`}
    >
      {transcribing ? "..." : recording ? "⏹ Teks" : "📝 Suara"}
    </button>
  );
}

export function AutomationLimitsBanner({ token }: { token: string }) {
  const [limits, setLimits] = useState<AutomationLimitsPayload | null>(null);

  useEffect(() => {
    let active = true;
    (async () => {
      try {
        const res = await fetch(`${API_URL}/api/v1/automation/limits`, {
          headers: { Authorization: `Bearer ${token}` },
          cache: "no-store",
        });
        if (active && res.ok) {
          setLimits(await res.json());
        }
      } catch {
        // Abaikan jika belum tersedia
      }
    })();
    return () => {
      active = false;
    };
  }, [token]);

  if (!limits) return null;

  return (
    <div className="mb-6 rounded-xl border border-gray-800 bg-neutral-950 p-4">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <p className="text-sm font-semibold text-white">
          ⚙️ Kuota & Paket Automasi ({limits.package_name || limits.package_code || "Standar"})
        </p>
        <span className="text-xs text-gray-400">
          Blueprint 1-Klik: 0 token · Eksekusi: metering aktual / flat 50 token
        </span>
      </div>
      <div className="mt-3 grid grid-cols-1 gap-3 text-xs sm:grid-cols-3">
        <div className="rounded-lg border border-gray-800/80 bg-black p-2.5">
          <p className="text-gray-400">Automasi Aktif</p>
          <p className="mt-1 font-semibold text-gray-100">
            {limits.active_automations_count ?? 0} / {limits.max_active_automations ?? "∞"}
          </p>
        </div>
        <div className="rounded-lg border border-gray-800/80 bg-black p-2.5">
          <p className="text-gray-400">Eksekusi Hari Ini</p>
          <p className="mt-1 font-semibold text-gray-100">
            {limits.today_executions_count ?? 0} / {limits.max_daily_executions ?? "∞"}
          </p>
        </div>
        <div className="rounded-lg border border-gray-800/80 bg-black p-2.5">
          <p className="text-gray-400">Saldo Top Up</p>
          <p className="mt-1 font-semibold text-emerald-300">
            {(limits.topup_balance ?? 0).toLocaleString("id-ID")} token
          </p>
        </div>
      </div>
    </div>
  );
}

export function AdminMonitoringOverviewCard({ token }: { token: string }) {
  const [data, setData] = useState<AdminMonitoringPayload | null>(null);

  useEffect(() => {
    let active = true;
    (async () => {
      try {
        const res = await fetch(`${API_URL}/api/v1/admin/monitoring/overview`, {
          headers: { Authorization: `Bearer ${token}` },
          cache: "no-store",
        });
        if (active && res.ok) {
          setData(await res.json());
        }
      } catch {
        // Abaikan jika endpoint tidak mengembalikan data
      }
    })();
    return () => {
      active = false;
    };
  }, [token]);

  if (!data) return null;

  return (
    <div className="mb-6 rounded-xl border border-gray-800 bg-neutral-950 p-4">
      <div className="mb-3 flex items-center justify-between">
        <h2 className="text-sm font-semibold text-white">📊 Ringkasan Monitoring Sistem (24 Jam)</h2>
        <span className="text-xs text-gray-400">Live Telemetry</span>
      </div>
      <div className="grid grid-cols-2 gap-3 text-xs sm:grid-cols-4">
        <div className="rounded-lg border border-gray-800 bg-black p-3">
          <p className="text-gray-400">User Aktif</p>
          <p className="mt-1 text-base font-semibold text-white">
            {data.active_users ?? 0} / {data.total_users ?? 0}
          </p>
        </div>
        <div className="rounded-lg border border-gray-800 bg-black p-3">
          <p className="text-gray-400">Eksekusi Automasi</p>
          <p className="mt-1 text-base font-semibold text-emerald-300">
            {data.total_executions_24h ?? 0}
          </p>
        </div>
        <div className="rounded-lg border border-gray-800 bg-black p-3">
          <p className="text-gray-400">Eksekusi Gagal</p>
          <p className="mt-1 text-base font-semibold text-red-400">
            {data.failed_executions_24h ?? 0}
          </p>
        </div>
        <div className="rounded-lg border border-gray-800 bg-black p-3">
          <p className="text-gray-400">Top Up Menunggu</p>
          <p className="mt-1 text-base font-semibold text-amber-300">
            {data.pending_topups ?? 0}
          </p>
        </div>
      </div>
    </div>
  );
}
