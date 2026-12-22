"use client";

import { useCallback, useEffect, useRef, useState } from "react";

const API_URL = process.env.NEXT_PUBLIC_API_URL || "";

export type AttachedFile = {
  id: string;
  filename: string;
  chars: number;
  followupOptions?: string[];
  followupActions?: { type: string; label: string; value: string }[];
};

type StorageInfo = {
  status: string;
  eligible: boolean;
  package_code: string | null;
  used_bytes: number;
  used_mb: number;
  quota_bytes: number | null;
  quota_mb: number | null;
  remaining_bytes: number | null;
  remaining_mb: number | null;
  upload_allowed: boolean;
  purge_due: boolean;
};

function useWorkspaceUpload(token: string, onAttached: (f: AttachedFile) => void) {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [storage, setStorage] = useState<StorageInfo | null>(null);

  const refreshStorage = useCallback(async () => {
    try {
      const res = await fetch(`${API_URL}/api/v1/files/storage`, {
        headers: { Authorization: `Bearer ${token}` },
        cache: "no-store",
      });
      if (!res.ok) throw new Error("Informasi storage belum dapat dimuat.");
      setStorage(await res.json());
    } catch {
      setStorage(null);
    }
  }, [token]);

  useEffect(() => {
    refreshStorage();
    const handler = () => refreshStorage();
    window.addEventListener("oma-storage-updated", handler);
    return () => window.removeEventListener("oma-storage-updated", handler);
  }, [refreshStorage]);

  const upload = useCallback(
    async (file: File) => {
      setBusy(true);
      setError(null);
      try {
        const fd = new FormData();
        fd.append("file", file);
        const res = await fetch(`${API_URL}/api/v1/files/upload`, {
          method: "POST",
          headers: { Authorization: `Bearer ${token}` },
          body: fd,
        });
        const data = await res.json();
        if (!res.ok) throw new Error(data.detail || "Upload gagal");
        onAttached({
          id: data.id,
          filename: data.filename,
          chars: data.chars,
          followupOptions: Array.isArray(data.followup_options) ? data.followup_options : [],
          followupActions: Array.isArray(data.followup_actions) ? data.followup_actions : [],
        });
        await refreshStorage();
        window.dispatchEvent(new Event("oma-storage-updated"));
      } catch (err) {
        setError(err instanceof Error ? err.message : "Upload gagal");
      } finally {
        setBusy(false);
      }
    },
    [token, onAttached, refreshStorage]
  );

  return { busy, error, setError, storage, upload };
}

export default function UploadButton({
  token,
  onAttached,
  attached,
  onClear,
}: {
  token: string;
  attached: AttachedFile | null;
  onAttached: (f: AttachedFile) => void;
  onClear: () => void;
}) {
  const inputRef = useRef<HTMLInputElement>(null);
  const { busy, error, storage, upload } = useWorkspaceUpload(token, onAttached);

  async function handleFile(file: File) {
    await upload(file);
    if (inputRef.current) inputRef.current.value = "";
  }

  return (
    <div className="flex flex-col gap-1">
      <div className="flex items-center gap-1.5">
        <input
          ref={inputRef}
          type="file"
          accept=".pdf,.docx,.doc,.txt,.md,.csv,.json,.xlsx,.xls,.pptx,.ppt,.odt,.ods,.odp,.rtf,.zip,.html,.htm,.epub,.eml,.jpg,.jpeg,.png,.webp,.gif,.bmp,.tiff,.tif,.heic,.mp3,.wav,.m4a,.ogg,.webm,.flac,.opus,.aac,.wma,.aif,.aiff,.oga,.mp4,.mov,.mkv,.avi,.3gp,.tex,.bib,.py,.js,.ts,.jsx,.tsx,.sql,.yaml,.yml,.xml,.log,.css,.sh,.toml,.7z,.rar,.parquet,.gz,.dwg,.psd"
          className="hidden"
          onChange={(e) => e.target.files?.[0] && void handleFile(e.target.files[0])}
        />
        <button
          type="button"
          onClick={() => inputRef.current?.click()}
          disabled={busy || attached !== null || storage?.upload_allowed === false}
          className="inline-flex h-[42px] w-[42px] shrink-0 items-center justify-center rounded-xl border border-neutral-700 bg-transparent text-gray-200 transition hover:border-neutral-500 hover:bg-neutral-800 hover:text-white disabled:opacity-40"
          title="Lampirkan dokumen/gambar (maks 5–20MB sesuai paket), audio (maks 25MB), atau video (maks 26MB)"
          aria-label="Lampirkan file"
        >
          {busy ? (
            <svg className="h-5 w-5 animate-spin text-blue-400" viewBox="0 0 24 24" fill="none">
              <circle className="opacity-25" cx="12" cy="12" r="10" stroke="currentColor" strokeWidth="2.5" />
              <path className="opacity-90" fill="currentColor" d="M4 12a8 8 0 018-8v3a5 5 0 00-5 5H4z" />
            </svg>
          ) : (
            <svg className="h-5 w-5" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.9" strokeLinecap="round" strokeLinejoin="round">
              <path d="M12 5v14M5 12h14" />
            </svg>
          )}
        </button>
        {attached && (
          <div className="flex max-w-[220px] items-center gap-1.5 truncate rounded-full bg-emerald-600/20 px-2.5 py-1 text-xs text-emerald-300">
            <span className="inline-flex items-center gap-1.5 truncate">
              <svg className="h-3.5 w-3.5 shrink-0" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round">
                <path d="M21.44 11.05l-8.49 8.49a5.5 5.5 0 01-7.78-7.78l8.49-8.49a3.5 3.5 0 014.95 4.95l-8.49 8.49a1.5 1.5 0 01-2.12-2.12l7.78-7.78" />
              </svg>
              <span className="truncate">{attached.filename} ({attached.chars > 0 ? `${attached.chars} kar` : "Media"})</span>
            </span>
            <button
              type="button"
              onClick={onClear}
              className="shrink-0 text-emerald-400 hover:text-emerald-200"
              title="Lepas lampiran"
            >
              ✕
            </button>
          </div>
        )}
      </div>
      {error && <span className="text-xs text-red-400">{error}</span>}
    </div>
  );
}

export function VoiceRecordButton({
  token,
  attached,
  onAttached,
  disabled = false,
}: {
  token: string;
  attached: AttachedFile | null;
  onAttached: (f: AttachedFile) => void;
  disabled?: boolean;
}) {
  const mediaRecRef = useRef<MediaRecorder | null>(null);
  const chunksRef = useRef<BlobPart[]>([]);
  const [recording, setRecording] = useState(false);
  const { busy, error, setError, storage, upload } = useWorkspaceUpload(token, onAttached);

  async function toggleRecord() {
    if (recording) {
      mediaRecRef.current?.stop();
      setRecording(false);
      return;
    }
    setError(null);
    try {
      const stream = await navigator.mediaDevices.getUserMedia({ audio: true });
      const mime = MediaRecorder.isTypeSupported("audio/webm;codecs=opus")
        ? "audio/webm;codecs=opus"
        : MediaRecorder.isTypeSupported("audio/ogg;codecs=opus")
        ? "audio/ogg;codecs=opus"
        : "audio/webm";
      const rec = new MediaRecorder(stream, { mimeType: mime });
      chunksRef.current = [];
      rec.ondataavailable = (ev) => {
        if (ev.data && ev.data.size > 0) chunksRef.current.push(ev.data);
      };
      rec.onstop = () => {
        stream.getTracks().forEach((t) => t.stop());
        const ext = mime.includes("ogg") ? "ogg" : "webm";
        const blob = new Blob(chunksRef.current, { type: mime });
        const stamp = new Date().toISOString().replace(/[-:T]/g, "").slice(0, 12);
        const audioFile = new File([blob], `voice_note_${stamp}.${ext}`, { type: mime });
        void upload(audioFile);
      };
      mediaRecRef.current = rec;
      rec.start();
      setRecording(true);
    } catch {
      setError("Izin mikrofon ditolak atau perangkat audio tidak tersedia.");
    }
  }

  return (
    <div className="relative shrink-0">
      {error && (
        <div className="absolute bottom-full right-0 z-20 mb-1.5 w-60 rounded-lg border border-red-800 bg-red-950/95 px-2.5 py-1.5 text-xs text-red-200 shadow-lg">
          {error}
        </div>
      )}
      <button
        type="button"
        onClick={() => void toggleRecord()}
        disabled={disabled || busy || attached !== null || storage?.upload_allowed === false}
        className={`h-[42px] shrink-0 rounded-xl border px-3 text-base transition disabled:opacity-40 ${
          recording
            ? "animate-pulse border-red-500 bg-red-600/30 text-red-200"
            : "border-neutral-700 bg-transparent text-gray-200 hover:bg-neutral-800"
        }`}
        title={recording ? "Hentikan & transkrip rekaman suara" : "Rekam suara langsung (Voice Note Groq Whisper)"}
        aria-label={recording ? "Hentikan rekaman suara" : "Rekam suara langsung"}
      >
        {busy ? "⏳" : recording ? "⏹️" : "🎙️"}
      </button>
    </div>
  );
}
