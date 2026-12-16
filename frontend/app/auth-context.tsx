"use client";

import { createContext, useCallback, useContext, useEffect, useRef, useState } from "react";

const API_URL = process.env.NEXT_PUBLIC_API_URL || "";
const IDLE_TIMEOUT_MS = 30 * 60 * 1000; // 30 menit tanpa aktivitas
const ACTIVITY_STORAGE_KEY = "oma_last_activity";

// Baca klaim exp JWT tanpa verifikasi (hanya untuk menjadwalkan rotasi
// token akses 15 menit di klien; keputusan keamanan tetap di backend).
function tokenExpiresAt(token: string): number | null {
  try {
    const payload = token.split(".")[1];
    if (!payload) return null;
    const json = atob(payload.replace(/-/g, "+").replace(/_/g, "/"));
    const data = JSON.parse(json) as { exp?: unknown };
    return typeof data.exp === "number" ? data.exp * 1000 : null;
  } catch {
    return null;
  }
}

export type User = {
  id: string;
  email: string;
  full_name: string;
  profession: string;
  organization: string;
  phone?: string | null;
  role?: string;
  status?: string;
  package_code?: string | null;
  package_name?: string | null;
  has_topup?: boolean;
  package_expires_at?: string | null;
  package_days_remaining?: number | null;
  package_is_default?: boolean;
};

type AuthState = {
  token: string | null;
  user: User | null;
  loading: boolean;
  login: (identifier: string, password: string) => Promise<string | null>;
  register: (data: {
    email: string;
    password: string;
    full_name: string;
    profession: string;
    organization: string;
    phone?: string;
  }) => Promise<string | null>;
  logout: () => Promise<void>;
  updateToken: (newToken: string) => void;
};

const AuthContext = createContext<AuthState | null>(null);

export function AuthProvider({ children }: { children: React.ReactNode }) {
  const [token, setToken] = useState<string | null>(null);
  const [user, setUser] = useState<User | null>(null);
  const [loading, setLoading] = useState(true);
  const lastActivityRef = useRef<number>(0);
  const lastStorageWriteRef = useRef<number>(0);
  const idleLogoutTriggeredRef = useRef<boolean>(false);
  const tokenRef = useRef<string | null>(null);
  const refreshInFlightRef = useRef<Promise<boolean> | null>(null);

  // Adopsi sesi hasil refresh tanpa menyentuh timer idle: rotasi senyap
  // bukan aktivitas pengguna.
  const adoptSession = useCallback((newToken: string, newUser: User) => {
    tokenRef.current = newToken;
    setToken(newToken);
    setUser(newUser);
    localStorage.removeItem("oma_token");
    localStorage.removeItem("oma_user");
  }, []);

  // Tukar refresh cookie HttpOnly menjadi token akses baru (B9). Panggilan
  // serentak dari banyak polling/tab digabung menjadi satu request.
  const refreshSession = useCallback((): Promise<boolean> => {
    if (!refreshInFlightRef.current) {
      refreshInFlightRef.current = (async () => {
        try {
          const res = await fetch(`${API_URL}/api/v1/auth/refresh`, {
            method: "POST",
            credentials: "include",
          });
          if (!res.ok) return false;
          const data = await res.json();
          if (!data.access_token || !data.user) return false;
          adoptSession(data.access_token, data.user);
          return true;
        } catch {
          return false;
        } finally {
          refreshInFlightRef.current = null;
        }
      })();
    }
    return refreshInFlightRef.current;
  }, [adoptSession]);

  // Pulihkan sesi dari cookie HttpOnly (token tidak lagi disimpan di
  // localStorage). Token lama di localStorage dipakai sekali untuk
  // migrasi: /auth/me menerbitkan cookie, lalu kunci lama dihapus.
  useEffect(() => {
    const rawLast = localStorage.getItem(ACTIVITY_STORAGE_KEY);
    const lastAct = rawLast ? Number(rawLast) : NaN;
    const now = Date.now();

    if (Number.isFinite(lastAct) && lastAct > 0 && now - lastAct >= IDLE_TIMEOUT_MS) {
      localStorage.removeItem(ACTIVITY_STORAGE_KEY);
      localStorage.removeItem("oma_token");
      localStorage.removeItem("oma_user");
      fetch(`${API_URL}/api/v1/auth/logout-all`, {
        method: "POST",
        credentials: "include",
      }).catch(() => {});
      if (window.location.pathname !== "/login") {
        window.location.replace("/login");
      }
      return;
    }

    if (!Number.isFinite(lastAct) || lastAct <= 0) {
      localStorage.setItem(ACTIVITY_STORAGE_KEY, String(now));
      lastActivityRef.current = now;
    } else {
      lastActivityRef.current = lastAct;
    }

    let cancelled = false;
    (async () => {
      const legacyToken = localStorage.getItem("oma_token");
      try {
        const res = await fetch(`${API_URL}/api/v1/auth/me`, {
          credentials: "include",
          headers: legacyToken ? { Authorization: `Bearer ${legacyToken}` } : {},
        });
        if (cancelled) return;
        if (res.ok) {
          const data = await res.json();
          const { access_token: freshToken, ...freshUser } = data;
          if (freshToken) {
            tokenRef.current = freshToken;
            setToken(freshToken);
          }
          setUser(freshUser);
        } else if (res.status === 401) {
          // Token akses cookie kedaluwarsa; refresh cookie HttpOnly
          // (30 hari) masih bisa memulihkan sesi senyap.
          await refreshSession();
        }
      } catch {
        // Backend sementara tidak terjangkau; cookie dapat dicoba lagi
        // pada pemuatan berikutnya.
      } finally {
        localStorage.removeItem("oma_token");
        localStorage.removeItem("oma_user");
        if (!cancelled) setLoading(false);
      }
    })();

    return () => {
      cancelled = true;
    };
  }, [refreshSession]);

  // Periksa sesi aktif dan deteksi pencabutan dari perangkat lain.
  useEffect(() => {
    let cancelled = false;

    async function refreshProfile() {
      try {
        const res = await fetch(`${API_URL}/api/v1/auth/me`, {
          credentials: "include",
          headers: tokenRef.current
            ? { Authorization: `Bearer ${tokenRef.current}` }
            : {},
        });

        if (cancelled) return;

        if (res.ok) {
          const data = await res.json();
          const { access_token: freshToken, ...freshUser } = data;
          setUser(freshUser);
          // Token akses kini berumur 15 menit: adopsi token segar dari
          // /auth/me hanya bila token berjalan sudah kedaluwarsa atau
          // kurang dari 60 detik lagi, agar rotasi tidak memicu reset
          // state komponen lebih dari sekali per masa berlaku token.
          const currentExp = tokenRef.current
            ? tokenExpiresAt(tokenRef.current)
            : null;
          const nearExpiry =
            !tokenRef.current ||
            currentExp === null ||
            currentExp - Date.now() <= 60_000;
          if (freshToken && nearExpiry) {
            tokenRef.current = freshToken;
            setToken(freshToken);
          }
        } else if (res.status === 401 && tokenRef.current) {
          const refreshed = await refreshSession();
          if (cancelled) return;
          if (!refreshed) {
            tokenRef.current = null;
            setToken(null);
            setUser(null);
            localStorage.removeItem(ACTIVITY_STORAGE_KEY);
          }
        }
      } catch {
        // Pertahankan sesi jika backend sementara tidak terjangkau.
      } finally {
        if (!cancelled) setLoading(false);
      }
    }

    refreshProfile();
    const sessionCheck = window.setInterval(refreshProfile, 30000);

    return () => {
      cancelled = true;
      window.clearInterval(sessionCheck);
    };
  }, [refreshSession]);

  // Auto-logout jika tidak ada aktivitas selama 30 menit (berlaku untuk User & Admin).
  useEffect(() => {
    if (!user) return;

    idleLogoutTriggeredRef.current = false;
    const initNow = Date.now();
    const storedLast = Number(localStorage.getItem(ACTIVITY_STORAGE_KEY) || 0);
    const effectiveStart = storedLast > 0 ? Math.max(lastActivityRef.current, storedLast) : initNow;
    lastActivityRef.current = effectiveStart;
    if (!storedLast) {
      localStorage.setItem(ACTIVITY_STORAGE_KEY, String(initNow));
      lastStorageWriteRef.current = initNow;
    }

    const performIdleExit = () => {
      if (idleLogoutTriggeredRef.current) return;
      idleLogoutTriggeredRef.current = true;

      const currentToken = tokenRef.current;
      tokenRef.current = null;
      localStorage.removeItem("oma_token");
      localStorage.removeItem("oma_user");
      localStorage.removeItem(ACTIVITY_STORAGE_KEY);
      setToken(null);
      setUser(null);

      fetch(`${API_URL}/api/v1/auth/logout-all`, {
        method: "POST",
        credentials: "include",
        headers: currentToken ? { Authorization: `Bearer ${currentToken}` } : {},
        keepalive: true,
      }).catch(() => {
        // Abaikan kegagalan jaringan saat auto-logout idle.
      });

      if (window.location.pathname !== "/login") {
        window.location.replace("/login");
      }
    };

    const checkIdleTimeout = () => {
      const stored = Number(localStorage.getItem(ACTIVITY_STORAGE_KEY) || 0);
      const latestActivity = Math.max(lastActivityRef.current, stored);
      if (latestActivity > 0 && Date.now() - latestActivity >= IDLE_TIMEOUT_MS) {
        performIdleExit();
      }
    };

    const recordActivity = () => {
      if (idleLogoutTriggeredRef.current) return;
      const now = Date.now();
      const stored = Number(localStorage.getItem(ACTIVITY_STORAGE_KEY) || 0);
      const latestActivity = Math.max(lastActivityRef.current, stored);

      // Jika sudah melewati 30 menit sebelum event baru masuk, langsung logout.
      if (latestActivity > 0 && now - latestActivity >= IDLE_TIMEOUT_MS) {
        performIdleExit();
        return;
      }

      lastActivityRef.current = now;
      if (now - lastStorageWriteRef.current >= 10000) {
        lastStorageWriteRef.current = now;
        localStorage.setItem(ACTIVITY_STORAGE_KEY, String(now));
      }
    };

    const handleVisibilityChange = () => {
      if (document.visibilityState === "visible") {
        checkIdleTimeout();
      }
    };

    const activityEvents: Array<keyof WindowEventMap> = [
      "mousemove",
      "mousedown",
      "keydown",
      "scroll",
      "wheel",
      "touchstart",
      "touchmove",
      "pointerdown",
      "click",
    ];

    for (const evt of activityEvents) {
      window.addEventListener(evt, recordActivity, { passive: true });
    }
    document.addEventListener("visibilitychange", handleVisibilityChange);
    window.addEventListener("focus", checkIdleTimeout);

    const idleTimer = window.setInterval(checkIdleTimeout, 10000);

    return () => {
      for (const evt of activityEvents) {
        window.removeEventListener(evt, recordActivity);
      }
      document.removeEventListener("visibilitychange", handleVisibilityChange);
      window.removeEventListener("focus", checkIdleTimeout);
      window.clearInterval(idleTimer);
    };
  }, [user]);

  // Sinkronkan waktu aktivitas antar-tab browser.
  useEffect(() => {
    function syncSession(event: StorageEvent) {
      if (event.key === ACTIVITY_STORAGE_KEY && event.newValue) {
        const ts = Number(event.newValue);
        if (Number.isFinite(ts) && ts > lastActivityRef.current) {
          lastActivityRef.current = ts;
        }
      }
    }

    window.addEventListener("storage", syncSession);
    return () => window.removeEventListener("storage", syncSession);
  }, []);

  // Token hanya di memori; kredensial persisten adalah cookie HttpOnly
  // yang diterbitkan backend. Kunci lama dibersihkan saat migrasi.
  const persist = useCallback((newToken: string, newUser: User) => {
    const now = Date.now();
    lastActivityRef.current = now;
    lastStorageWriteRef.current = now;
    idleLogoutTriggeredRef.current = false;
    tokenRef.current = newToken;
    setToken(newToken);
    setUser(newUser);
    localStorage.removeItem("oma_token");
    localStorage.removeItem("oma_user");
    localStorage.setItem(ACTIVITY_STORAGE_KEY, String(now));
  }, []);

  const updateToken = useCallback((newToken: string) => {
    tokenRef.current = newToken;
    setToken(newToken);
    localStorage.removeItem("oma_token");
  }, []);

  const login = useCallback(
    async (identifier: string, password: string) => {
      const res = await fetch(`${API_URL}/api/v1/auth/login`, {
        method: "POST",
        credentials: "include",
        headers: { "Content-Type": "application/x-www-form-urlencoded" },
        body: new URLSearchParams({ username: identifier.trim(), password }),
      });
      const data = await res.json();
      if (!res.ok) throw new Error(data.detail || "Login gagal");
      persist(data.access_token, data.user);
      return null;
    },
    [persist]
  );

  const register = useCallback(
    async (payload: {
      email: string;
      password: string;
      full_name: string;
      profession: string;
      organization: string;
      phone?: string;
    }) => {
      const res = await fetch(`${API_URL}/api/v1/auth/register`, {
        method: "POST",
        credentials: "include",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload),
      });
      const data = await res.json();
      if (!res.ok) {
        if (Array.isArray(data.detail)) {
          return data.detail.map((d: { msg: string }) => d.msg).join("; ");
        }
        return data.detail || "Registrasi gagal";
      }
      persist(data.access_token, data.user);
      return null;
    },
    [persist]
  );

  const logout = useCallback(async () => {
    const confirmed = window.confirm(
      "Apakah Anda yakin ingin keluar?\n\n" +
      "Tindakan ini akan mengeluarkan akun Anda dari semua perangkat dan sesi web yang sedang aktif."
    );
    if (!confirmed) return;

    const currentToken = tokenRef.current;

    if (currentToken) {
      try {
        const res = await fetch(`${API_URL}/api/v1/auth/logout-all`, {
          method: "POST",
          credentials: "include",
          headers: currentToken ? { Authorization: `Bearer ${currentToken}` } : {},
        });

        if (!res.ok) {
          let detail = "Tidak dapat mengeluarkan semua sesi. Silakan coba lagi.";
          try {
            const data = await res.json();
            if (typeof data.detail === "string") detail = data.detail;
          } catch {
            // Gunakan pesan default.
          }
          window.alert(detail);
          return;
        }
      } catch {
        window.alert(
          "Koneksi ke server gagal. Sesi belum dipastikan dicabut. Periksa koneksi lalu coba lagi."
        );
        return;
      }
    }

    tokenRef.current = null;
    setToken(null);
    setUser(null);
    localStorage.removeItem("oma_token");
    localStorage.removeItem("oma_user");
    localStorage.removeItem(ACTIVITY_STORAGE_KEY);
    window.location.replace("/login");
  }, [token]);

  return (
    <AuthContext.Provider value={{ token, user, loading, login, register, logout, updateToken }}>
      {children}
    </AuthContext.Provider>
  );
}

export function useAuth() {
  const ctx = useContext(AuthContext);
  if (!ctx) throw new Error("useAuth harus dipakai di dalam AuthProvider");
  return ctx;
}

/** Admin panel route helper: jika user.role admin, tampilkan link ke /admin */
export function isAdmin(user: { role?: string } | null): boolean {
  return user?.role === "admin";
}
