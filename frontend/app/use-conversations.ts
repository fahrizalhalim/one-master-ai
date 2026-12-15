"use client";

import { useCallback, useEffect, useRef, useState } from "react";

const API_URL = process.env.NEXT_PUBLIC_API_URL || "";

export type ConvItem = {
  id: string;
  title: string;
  updated_at: string;
};

export type ConvMessage = {
  id?: string;
  role: string;
  skill: string;
  content: string;
  created_at: string;
};

function tokenAccountKey(token: string | null): string | null {
  if (!token) return null;
  try {
    const payloadPart = token.split(".")[1];
    if (!payloadPart) return token;
    const normalized = payloadPart.replace(/-/g, "+").replace(/_/g, "/");
    const padded = normalized.padEnd(Math.ceil(normalized.length / 4) * 4, "=");
    const data = JSON.parse(atob(padded)) as {
      sub?: unknown;
      id?: unknown;
      user_id?: unknown;
    };
    const sub = data?.sub ?? data?.id ?? data?.user_id;
    return sub ? String(sub) : token;
  } catch {
    return token;
  }
}

export function useConversations(token: string | null) {
  const [conversations, setConversations] = useState<ConvItem[]>([]);
  const [activeId, setActiveId] = useState<string | null>(null);
  const [loadedForAccount, setLoadedForAccount] = useState<string | null>(null);

  // Reset hanya saat akun berganti, bukan setiap token berganti.
  const accountKey = tokenAccountKey(token);
  const accountKeyRef = useRef(accountKey);
  accountKeyRef.current = accountKey;

  const tokenRef = useRef(token);
  tokenRef.current = token;

  const headers = useCallback(
    () => ({ Authorization: `Bearer ${token}` }),
    [token]
  );

  // Reset histori setiap kali akun berubah.
  useEffect(() => {
    setConversations([]);
    setActiveId(null);
    setLoadedForAccount(null);

    if (!token) return;

    let active = true;

    async function load() {
      try {
        const res = await fetch(`${API_URL}/api/v1/conversations`, {
          headers: { Authorization: `Bearer ${token}` },
          cache: "no-store",
        });

        if (!active || tokenRef.current !== token) return;

        if (res.ok) {
          setConversations(await res.json());
          setLoadedForAccount(accountKey);
        }
      } catch {
        if (active && tokenRef.current === token) {
          setConversations([]);
        }
      }
    }

    load();

    return () => {
      active = false;
    };
    // Sengaja hanya bergantung pada identitas akun: rotasi token dalam akun
    // yang sama tidak boleh mengosongkan histori/chat aktif.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [accountKey]);

  const refresh = useCallback(async () => {
    if (!token) return;

    try {
      const res = await fetch(`${API_URL}/api/v1/conversations`, {
        headers: headers(),
        cache: "no-store",
      });

      if (res.ok && tokenRef.current === token) {
        setConversations(await res.json());
        setLoadedForAccount(accountKeyRef.current);
      }
    } catch {
      // Histori akan dimuat ulang pada kesempatan berikutnya.
    }
  }, [token, headers]);

  const loadConversation = useCallback(
    async (id: string): Promise<ConvMessage[] | null> => {
      if (!token) return null;

      try {
        const res = await fetch(`${API_URL}/api/v1/conversations/${id}`, {
          headers: headers(),
          cache: "no-store",
        });

        if (!res.ok || tokenRef.current !== token) return null;

        const detail = await res.json();

        if (tokenRef.current !== token) return null;

        setActiveId(id);
        return detail.messages;
      } catch {
        return null;
      }
    },
    [token, headers]
  );

  const newConversation = useCallback(() => {
    setActiveId(null);
  }, []);

  const deleteConversation = useCallback(
    async (id: string) => {
      if (!token) return;

      const res = await fetch(`${API_URL}/api/v1/conversations/${id}`, {
        method: "DELETE",
        headers: headers(),
      });

      if (!res.ok || tokenRef.current !== token) return;

      setConversations((c) => c.filter((x) => x.id !== id));

      if (activeId === id) setActiveId(null);
    },
    [token, activeId, headers]
  );

  const deleteAllConversations = useCallback(async () => {
    if (!token || conversations.length === 0) return;

    const ids = conversations.map((x) => x.id);
    await Promise.all(
      ids.map((id) =>
        fetch(`${API_URL}/api/v1/conversations/${id}`, {
          method: "DELETE",
          headers: headers(),
        }).catch(() => null)
      )
    );

    if (tokenRef.current !== token) return;

    setConversations([]);
    setActiveId(null);
  }, [token, conversations, headers]);

  const fetchMessagesAfter = useCallback(
    async (id: string, afterIso?: string): Promise<ConvMessage[] | null> => {
      if (!token) return null;
      try {
        const qs = afterIso ? `?after=${encodeURIComponent(afterIso)}` : "";
        const res = await fetch(`${API_URL}/api/v1/conversations/${id}${qs}`, {
          headers: headers(),
          cache: "no-store",
        });
        if (!res.ok || tokenRef.current !== token) return null;
        const detail = await res.json();
        if (tokenRef.current !== token) return null;
        return Array.isArray(detail.messages) ? detail.messages : [];
      } catch {
        return null;
      }
    },
    [token, headers]
  );

  return {
    conversations: loadedForAccount === accountKey ? conversations : [],
    conversationsLoaded: Boolean(token) && loadedForAccount === accountKey,
    activeId: loadedForAccount === accountKey ? activeId : null,
    setActiveId,
    refresh,
    loadConversation,
    fetchMessagesAfter,
    newConversation,
    deleteConversation,
    deleteAllConversations,
  };
}
