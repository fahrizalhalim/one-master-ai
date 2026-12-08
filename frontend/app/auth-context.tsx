"use client";

import { createContext, useCallback, useContext, useEffect, useRef, useState } from "react";

const API_URL = process.env.NEXT_PUBLIC_API_URL || "";
const IDLE_TIMEOUT_MS = 30 * 60 * 1000; // 30 menit tanpa aktivitas
const ACTIVITY_STORAGE_KEY = "oma_last_activity";

export type User = {
  id: string;
  email: string;
  full_name: string;
  profession: string;
  organization: string;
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
  login: (email: string, password: string) => Promise<string | null>;
  register: (data: {
    email: string;
    password: string;
    full_name: string;
    profession: string;
    organization: string;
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

  // Pulihkan token dan profil yang tersimpan saat aplikasi dibuka.
  useEffect(() => {
    const storedToken = localStorage.getItem("oma_token");
    const storedUser = localStorage.getItem("oma_user");

    if (!storedToken) {
      setLoading(false);
      return;
    }

    const rawLast = localStorage.getItem(ACTIVITY_STORAGE_KEY);
    const lastAct = rawLast ? Number(rawLast) : NaN;
    const now = Date.now();

    if (Number.isFinite(lastAct) && lastAct > 0 && now - lastAct >= IDLE_TIMEOUT_MS) {
      localStorage.removeItem("oma_token");
      localStorage.removeItem("oma_user");
      localStorage.removeItem(ACTIVITY_STORAGE_KEY);
      setLoading(false);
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

    setToken(storedToken);

    if (storedUser) {
      try {
        setUser(JSON.parse(storedUser));
      } catch {
        localStorage.removeItem("oma_user");
      }
    }
  }, []);

  // Periksa sesi aktif dan deteksi pencabutan dari perangkat lain.
  useEffect(() => {
    if (!token) {
      setLoading(false);
      return;
    }

    let cancelled = false;

    async function refreshProfile() {
      try {
        const res = await fetch(`${API_URL}/api/v1/auth/me`, {
          headers: { Authorization: `Bearer ${token}` },
        });

        if (cancelled) return;

        if (res.ok) {
          const freshUser = await res.json();

          if (!cancelled && localStorage.getItem("oma_token") === token) {
            setUser(freshUser);
            localStorage.setItem("oma_user", JSON.stringify(freshUser));
          }
        } else if (
          res.status === 401 &&
          localStorage.getItem("oma_token") === token
        ) {
          setToken(null);
          setUser(null);
          localStorage.removeItem("oma_token");
          localStorage.removeItem("oma_user");
          localStorage.removeItem(ACTIVITY_STORAGE_KEY);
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
  }, [token]);

  // Auto-logout jika tidak ada aktivitas selama 30 menit (berlaku untuk User & Admin).
  useEffect(() => {
    if (!token) return;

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

      const currentToken = localStorage.getItem("oma_token") || token;
      localStorage.removeItem("oma_token");
      localStorage.removeItem("oma_user");
      localStorage.removeItem(ACTIVITY_STORAGE_KEY);
      setToken(null);
      setUser(null);

      if (currentToken) {
        fetch(`${API_URL}/api/v1/auth/logout-all`, {
          method: "POST",
          headers: { Authorization: `Bearer ${currentToken}` },
          keepalive: true,
        }).catch(() => {
          // Abaikan kegagalan jaringan saat auto-logout idle.
        });
      }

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
  }, [token]);

  // Sinkronkan perubahan login/logout dan aktivitas dari tab browser lain.
  useEffect(() => {
    function syncSession(event: StorageEvent) {
      if (event.key === ACTIVITY_STORAGE_KEY && event.newValue) {
        const ts = Number(event.newValue);
        if (Number.isFinite(ts) && ts > lastActivityRef.current) {
          lastActivityRef.current = ts;
        }
        return;
      }

      if (
        event.key !== "oma_token" &&
        event.key !== "oma_user" &&
        event.key !== null
      ) return;

      const storedToken = localStorage.getItem("oma_token");
      const storedUser = localStorage.getItem("oma_user");

      setToken(storedToken);

      if (!storedToken || !storedUser) {
        setUser(null);
        return;
      }

      try {
        setUser(JSON.parse(storedUser));
      } catch {
        setUser(null);
      }
    }

    window.addEventListener("storage", syncSession);
    return () => window.removeEventListener("storage", syncSession);
  }, []);

  const persist = useCallback((newToken: string, newUser: User) => {
    const now = Date.now();
    lastActivityRef.current = now;
    lastStorageWriteRef.current = now;
    idleLogoutTriggeredRef.current = false;
    setToken(newToken);
    setUser(newUser);
    localStorage.setItem("oma_token", newToken);
    localStorage.setItem("oma_user", JSON.stringify(newUser));
    localStorage.setItem(ACTIVITY_STORAGE_KEY, String(now));
  }, []);

  const updateToken = useCallback((newToken: string) => {
    setToken(newToken);
    localStorage.setItem("oma_token", newToken);
  }, []);

  const login = useCallback(
    async (email: string, password: string) => {
      const res = await fetch(`${API_URL}/api/v1/auth/login`, {
        method: "POST",
        headers: { "Content-Type": "application/x-www-form-urlencoded" },
        body: new URLSearchParams({ username: email, password }),
      });
      const data = await res.json();
      if (!res.ok) throw new Error(data.detail || "Login gagal");
      persist(data.access_token, data.user);
      if (data.user.status === "pending") {
        return "PENDING: Akun Anda berhasil dibuat dan sedang MENUNGGU PERSETUJUAN admin. Anda akan bisa chat setelah disetujui.";
      }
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
    }) => {
      const res = await fetch(`${API_URL}/api/v1/auth/register`, {
        method: "POST",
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
      if (data.user.status === "pending") {
        return "PENDING: Pendaftaran Anda berhasil dan sedang MENUNGGU PERSETUJUAN admin. Anda akan bisa chat setelah disetujui.";
      }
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

    const currentToken = localStorage.getItem("oma_token") || token;

    if (currentToken) {
      try {
        const res = await fetch(`${API_URL}/api/v1/auth/logout-all`, {
          method: "POST",
          headers: { Authorization: `Bearer ${currentToken}` },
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
