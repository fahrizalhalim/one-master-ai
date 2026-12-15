"use client";

import { useState } from "react";
import { useAuth } from "@/app/auth-context";

const API_URL = process.env.NEXT_PUBLIC_API_URL || "";

export function ChangePasswordModal({ open, onClose }: { open: boolean; onClose: () => void }) {
  const { token, updateToken } = useAuth();
  const [currentPassword, setCurrentPassword] = useState("");
  const [newPassword, setNewPassword] = useState("");
  const [confirmPassword, setConfirmPassword] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [success, setSuccess] = useState<string | null>(null);

  if (!open) return null;

  function handleClose() {
    if (busy) return;
    setCurrentPassword("");
    setNewPassword("");
    setConfirmPassword("");
    setError(null);
    setSuccess(null);
    onClose();
  }

  async function handleSubmit(e: React.FormEvent) {
    e.preventDefault();
    setError(null);
    setSuccess(null);
    if (!currentPassword || !newPassword || !confirmPassword) return setError("Semua kolom wajib diisi.");
    if (newPassword.length < 12) return setError("Password baru minimal 12 karakter.");
    if (newPassword !== confirmPassword) return setError("Password baru dan ulangi password baru tidak cocok.");
    if (newPassword === currentPassword) return setError("Password baru harus berbeda dengan password lama.");

    setBusy(true);
    try {
      const res = await fetch(`${API_URL}/api/v1/auth/change-password`, {
        method: "POST",
        headers: { "Content-Type": "application/json", Authorization: `Bearer ${token}` },
        body: JSON.stringify({
          current_password: currentPassword,
          new_password: newPassword,
          confirm_password: confirmPassword,
        }),
      });
      const data = await res.json();
      if (!res.ok) {
        setError(Array.isArray(data.detail) ? data.detail.map((d: { msg: string }) => d.msg).join("; ") : (data.detail || "Gagal mengubah password."));
        return;
      }
      if (data.access_token) updateToken(data.access_token);
      setSuccess(data.message || "Password berhasil diubah.");
      setCurrentPassword("");
      setNewPassword("");
      setConfirmPassword("");
    } catch {
      setError("Tidak dapat terhubung ke server.");
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/80 px-4">
      <div className="w-full max-w-md rounded-2xl border border-neutral-800 bg-black p-6 text-white shadow-2xl">
        <div className="mb-4 flex items-center justify-between">
          <h2 className="text-lg font-semibold">Ubah Password</h2>
          <button type="button" onClick={handleClose} className="rounded-lg px-2 py-1 text-sm text-neutral-400 hover:bg-neutral-900 hover:text-white">✕</button>
        </div>
        <form onSubmit={handleSubmit} className="space-y-4">
          <div>
            <label className="mb-1 block text-xs text-neutral-400">Password Lama</label>
            <input type="password" value={currentPassword} onChange={(e) => setCurrentPassword(e.target.value)} autoComplete="current-password" className="w-full rounded-lg border border-neutral-800 bg-black px-3 py-2 text-sm text-white outline-none focus:border-neutral-600" required />
          </div>
          <div>
            <label className="mb-1 block text-xs text-neutral-400">Password Baru (min. 12 karakter)</label>
            <input type="password" value={newPassword} onChange={(e) => setNewPassword(e.target.value)} autoComplete="new-password" minLength={12} className="w-full rounded-lg border border-neutral-800 bg-black px-3 py-2 text-sm text-white outline-none focus:border-neutral-600" required />
          </div>
          <div>
            <label className="mb-1 block text-xs text-neutral-400">Ulangi Password Baru</label>
            <input type="password" value={confirmPassword} onChange={(e) => setConfirmPassword(e.target.value)} autoComplete="new-password" minLength={12} className="w-full rounded-lg border border-neutral-800 bg-black px-3 py-2 text-sm text-white outline-none focus:border-neutral-600" required />
          </div>
          {error && <div className="rounded-lg border border-red-900/70 bg-red-950/40 px-3 py-2 text-xs text-red-300">{error}</div>}
          {success && <div className="rounded-lg border border-emerald-900/70 bg-emerald-950/40 px-3 py-2 text-xs text-emerald-300">{success}</div>}
          <div className="flex justify-end gap-2 pt-2">
            <button type="button" onClick={handleClose} disabled={busy} className="rounded-lg border border-neutral-800 px-4 py-2 text-sm text-neutral-300 hover:bg-neutral-900">Tutup</button>
            <button type="submit" disabled={busy} className="rounded-lg bg-white px-4 py-2 text-sm font-medium text-black hover:bg-neutral-200 disabled:opacity-50">{busy ? "Menyimpan..." : "Simpan Password"}</button>
          </div>
        </form>
      </div>
    </div>
  );
}
