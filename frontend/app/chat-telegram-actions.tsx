"use client";
import { useState } from "react";

export type FileItemAction = {
  type: "file_item";
  file_id: string;
  filename: string;
  size_label: string;
  folder: string;
  is_pinned?: boolean;
};

export type ChatAction =
  | { type: "command"; label: string; value: string }
  | { type: "download_file"; label: string; file_id: string; filename?: string }
  | { type: "run_automation"; label: string; workflow_id: string; workflow_name: string; fields: Array<{ name: string; label: string; required?: boolean }> }
  | FileItemAction;

export const TEMPLATE_PRESETS: Array<{ id: string; label: string }> = [
  { id: "", label: "🎨 Template: Otomatis" },
  { id: "executive_navy", label: "🎨 Executive Navy" },
  { id: "academic_classic", label: "🎨 Academic Classic" },
  { id: "emerald_modern", label: "🎨 Emerald Modern" },
  { id: "crimson_editorial", label: "🎨 Crimson Editorial" },
  { id: "tech_cyan", label: "🎨 Tech Cyan" },
  { id: "royal_plum", label: "🎨 Royal Plum" },
];

export const SLASH_SUGGESTIONS: Array<{ cmd: string; desc: string; adminOnly?: boolean }> = [
  { cmd: "/prompt", desc: "Katalog 10 template prompt siap pakai sesuai profesi" },
  { cmd: "/blueprint", desc: "Katalog 6 blueprint otomatisasi n8n (1-klik pasang)" },
  { cmd: "/install_blueprint ", desc: "Pasang blueprint otomatisasi berdasarkan slug" },
  { cmd: "/automation", desc: "Daftar otomatisasi aktif & tombol jalankan" },
  { cmd: "/automation_history", desc: "Riwayat 10 eksekusi otomatisasi terakhir" },
  { cmd: "/persona", desc: "Lihat atau atur gaya bahasa & persona asisten tetap" },
  { cmd: "/ingat ", desc: "Simpan fakta atau preferensi kerja lintas sesi" },
  { cmd: "/memori", desc: "Lihat daftar memori tersimpan Anda" },
  { cmd: "/rag", desc: "Kelola dokumen referensi aktif (Knowledge RAG)" },
  { cmd: "/template", desc: "Lihat & terapkan 6 variasi template dokumen (rata kiri-kanan)" },
  { cmd: "/ekspor_ulang ", desc: "Ekspor ulang jawaban terakhir ke PDF/DOCX/XLSX/PPTX/MD/PNG" },
  { cmd: "/daftar_file", desc: "Daftar file di penyimpanan akun" },
  { cmd: "/cari_file ", desc: "Cari file berdasarkan kata kunci" },
  { cmd: "/folder", desc: "Lihat daftar folder penyimpanan" },
  { cmd: "/buat_folder ", desc: "Buat folder baru" },
  { cmd: "/baca ", desc: "Baca isi file (masukkan ID file)" },
  { cmd: "/unduh ", desc: "Unduh file (masukkan ID file)" },
  { cmd: "/storage", desc: "Cek kapasitas penyimpanan terpakai" },
  { cmd: "/status", desc: "Cek status akun, paket & sisa kuota" },
  { cmd: "/help", desc: "Tampilkan semua perintah cepat" },
];

function fileBadgeIcon(filename: string): string {
  const ext = filename.toLowerCase().split(".").pop() || "";
  if (ext === "pdf") return "📕";
  if (ext === "docx" || ext === "doc") return "📄";
  if (ext === "xlsx" || ext === "xls" || ext === "csv") return "📊";
  if (ext === "pptx" || ext === "ppt") return "📽️";
  if (ext === "png" || ext === "jpg" || ext === "jpeg") return "🖼️";
  if (ext === "md" || ext === "txt") return "📝";
  return "📁";
}

export function ChatActionButtons({
  token, apiUrl, actions, onRunCommand, onAppendMessage,
}: {
  token: string; apiUrl: string; actions: ChatAction[];
  onRunCommand: (cmd: string) => void;
  onAppendMessage: (text: string, skill?: string) => void;
}) {
  const [activeWf, setActiveWf] = useState<Extract<ChatAction, { type: "run_automation" }> | null>(null);
  const [formVals, setFormVals] = useState<Record<string, string>>({});
  const [runningId, setRunningId] = useState<string | null>(null);
  const [confirmDelId, setConfirmDelId] = useState<string | null>(null);
  const [busyFileId, setBusyFileId] = useState<string | null>(null);

  async function execWorkflow(wf: Extract<ChatAction, { type: "run_automation" }>, params: Record<string, string>) {
    setRunningId(wf.workflow_id);
    try {
      const res = await fetch(`${apiUrl}/api/v1/automation/workflows/${wf.workflow_id}/execute`, {
        method: "POST",
        headers: { "Content-Type": "application/json", Authorization: `Bearer ${token}` },
        body: JSON.stringify({ input_data: params }),
      });
      const data = await res.json().catch(() => ({}));
      if (!res.ok) throw new Error(typeof data.detail === "string" ? data.detail : "Eksekusi gagal.");
      const out = data.execution?.result_data;
      const msg = (out && (out.message || out.text)) || data.message || "Workflow berhasil dijalankan.";
      onAppendMessage(`✅ [${wf.workflow_name}]\n${typeof msg === "string" ? msg : JSON.stringify(msg, null, 2)}`, "automation");
      setActiveWf(null); setFormVals({});
    } catch (e) {
      onAppendMessage(`❌ [${wf.workflow_name}] Gagal: ${e instanceof Error ? e.message : "Error"}`, "automation");
    } finally { setRunningId(null); }
  }

  async function downloadFile(fileId: string, preferredName?: string) {
    setBusyFileId(fileId);
    try {
      const res = await fetch(`${apiUrl}/api/v1/files/${encodeURIComponent(fileId)}/download`, {
        headers: { Authorization: `Bearer ${token}` },
      });
      if (!res.ok) throw new Error("File tidak ditemukan atau gagal diunduh.");
      const disp = res.headers.get("content-disposition") || "";
      const match = disp.match(/filename\*?=(?:UTF-8\x27\x27)?\"?([^\";]+)\"?/i);
      let rawName = (preferredName || (match ? decodeURIComponent(match[1]) : "") || `Dokumen_${fileId}.docx`).trim();
      if (!/\.(docx|doc|pdf|xlsx|xls|pptx|ppt|txt|csv|md|png|jpg|jpeg)$/i.test(rawName)) {
        rawName = `${rawName}.docx`;
      }
      const rawBlob = await res.blob();
      const ext = rawName.toLowerCase().split(".").pop() || "";
      const mimes: Record<string, string> = {
        pdf: "application/pdf",
        docx: "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        doc: "application/msword",
        xlsx: "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        xls: "application/vnd.ms-excel",
        pptx: "application/vnd.openxmlformats-officedocument.presentationml.presentation",
        ppt: "application/vnd.ms-powerpoint",
        md: "text/markdown;charset=utf-8",
        txt: "text/plain;charset=utf-8",
        png: "image/png",
        jpg: "image/jpeg",
        jpeg: "image/jpeg",
      };
      const mime = mimes[ext] || rawBlob.type || "application/octet-stream";
      const blob = new Blob([await rawBlob.arrayBuffer()], { type: mime });
      const url = URL.createObjectURL(blob);
      const a = document.createElement("a");
      a.href = url;
      a.download = rawName;
      document.body.appendChild(a);
      a.click();
      a.remove();
      URL.revokeObjectURL(url);
    } catch (e) {
      onAppendMessage(`❌ Unduh gagal: ${e instanceof Error ? e.message : "Error"}`, "workspace");
    } finally {
      setBusyFileId(null);
    }
  }

  const fileItems = actions.filter((a): a is FileItemAction => a.type === "file_item");
  const regularActions = actions.filter((a): a is Exclude<ChatAction, FileItemAction> & { label?: string } => a.type !== "file_item" && !/buat dalam docx|buat dalam pdf|variasi template|cek storage/i.test(String(a.label || "")));

  return (
    <div className="mt-3 space-y-2.5 border-t border-gray-800 pt-2.5">
      {fileItems.length > 0 && (
        <div className="space-y-2">
          {fileItems.map((item, idx) => {
            const isConfirming = confirmDelId === item.file_id;
            const isDownloading = busyFileId === item.file_id;
            return (
              <div
                key={`${item.file_id}-${idx}`}
                className="rounded-xl border border-gray-800 bg-black/70 p-2.5 transition hover:border-gray-700"
              >
                <div className="flex flex-wrap items-center justify-between gap-1.5">
                  <div className="min-w-0 flex-1">
                    <p className="truncate text-xs font-semibold text-gray-100">
                      {idx + 1}. {fileBadgeIcon(item.filename)} {item.filename}
                    </p>
                    <p className="mt-0.5 text-[11px] text-gray-400">
                      ID: <span className="font-mono text-gray-300">{item.file_id}</span> • {item.size_label} • Folder: {item.folder}
                      {item.is_pinned && (
                        <span className="ml-1.5 rounded bg-emerald-950/80 px-1.5 py-0.5 text-[10px] font-semibold text-emerald-300 border border-emerald-700/50">
                          📌 RAG Aktif
                        </span>
                      )}
                    </p>
                  </div>
                </div>

                <div className="mt-2 flex flex-wrap items-center gap-1.5">
                  <button
                    type="button"
                    onClick={() => onRunCommand(`/baca ${item.file_id}`)}
                    className="rounded-md border border-sky-500/40 bg-sky-950/40 px-2.5 py-1 text-[11px] font-medium text-sky-200 transition hover:bg-sky-800/50"
                  >
                    📖 Buka
                  </button>
                  <button
                    type="button"
                    disabled={isDownloading}
                    onClick={() => void downloadFile(item.file_id, item.filename)}
                    className="rounded-md border border-blue-500/40 bg-blue-950/40 px-2.5 py-1 text-[11px] font-medium text-blue-200 transition hover:bg-blue-800/50 disabled:opacity-40"
                  >
                    {isDownloading ? "⏳ Mengunduh..." : "⬇️ Unduh"}
                  </button>
                  <button
                    type="button"
                    onClick={() => onRunCommand(`/rag_toggle ${item.file_id}`)}
                    className={`rounded-md border px-2.5 py-1 text-[11px] font-medium transition ${
                      item.is_pinned
                        ? "border-amber-500/40 bg-amber-950/40 text-amber-200 hover:bg-amber-800/50"
                        : "border-emerald-500/40 bg-emerald-950/40 text-emerald-200 hover:bg-emerald-800/50"
                    }`}
                  >
                    {item.is_pinned ? "📌 Lepas RAG" : "📌 Pin RAG"}
                  </button>

                  {!isConfirming ? (
                    <button
                      type="button"
                      onClick={() => setConfirmDelId(item.file_id)}
                      className="rounded-md border border-red-500/40 bg-red-950/40 px-2.5 py-1 text-[11px] font-medium text-red-200 transition hover:bg-red-800/50"
                    >
                      🗑️ Hapus
                    </button>
                  ) : (
                    <div className="flex items-center gap-1">
                      <button
                        type="button"
                        onClick={() => {
                          setConfirmDelId(null);
                          onRunCommand(`/hapus_file ${item.file_id}`);
                        }}
                        className="rounded-md bg-red-600 px-2.5 py-1 text-[11px] font-semibold text-white transition hover:bg-red-500"
                      >
                        ⚠️ Ya, Hapus
                      </button>
                      <button
                        type="button"
                        onClick={() => setConfirmDelId(null)}
                        className="rounded-md border border-gray-700 bg-gray-900 px-2 py-1 text-[11px] text-gray-300 hover:bg-gray-800"
                      >
                        Batal
                      </button>
                    </div>
                  )}
                </div>
              </div>
            );
          })}
        </div>
      )}

      {regularActions.length > 0 && (
        <div className="flex flex-wrap gap-1.5">
          {regularActions.map((act, idx) => {
            return (
              <button key={idx} type="button" disabled={runningId !== null}
                onClick={() => {
                  if (act.type === "command") onRunCommand(act.value);
                  else if (act.type === "download_file") void downloadFile(act.file_id, act.filename);
                  else if (act.type === "run_automation") {
                    if (!act.fields || act.fields.length === 0) void execWorkflow(act, {});
                    else { setActiveWf(act); setFormVals({}); }
                  }
                }}
                className="rounded-lg border border-blue-500/40 bg-blue-950/40 px-3 py-1.5 text-xs font-medium text-blue-200 transition hover:bg-blue-800/50 disabled:opacity-40">
                {act.type === "run_automation" && runningId === act.workflow_id ? "⏳ Menjalankan..." : act.label}
              </button>
            );
          })}
        </div>
      )}

      {activeWf && (
        <div className="space-y-2 rounded-xl border border-gray-700 bg-gray-900 p-3">
          <div className="flex items-center justify-between">
            <span className="text-xs font-semibold text-blue-300">Parameter: {activeWf.workflow_name}</span>
            <button type="button" onClick={() => setActiveWf(null)} className="text-xs text-gray-400">✕</button>
          </div>
          {activeWf.fields.map((f) => (
            <input key={f.name} value={formVals[f.name] || ""} onChange={(e) => setFormVals({ ...formVals, [f.name]: e.target.value })}
              placeholder={`${f.label}${f.required ? " *" : ""}`} className="w-full rounded-lg border border-gray-700 bg-gray-950 px-2.5 py-1.5 text-xs text-white" />
          ))}
          <button type="button" disabled={runningId !== null} onClick={() => void execWorkflow(activeWf, formVals)}
            className="rounded-lg bg-blue-600 px-3 py-1.5 text-xs font-semibold text-white hover:bg-blue-500 disabled:opacity-40">
            {runningId ? "Menjalankan..." : "▶️ Jalankan Sekarang"}
          </button>
        </div>
      )}
    </div>
  );
}
