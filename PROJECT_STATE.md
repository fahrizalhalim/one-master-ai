# ONE MASTER AI — Checkpoint Terakhir (2026-12-08)
- **Direktori Proyek:** `/home/ubuntu/one-master-ai`
- **Baseline Standar (Immutable):** `/home/ubuntu/baselines/baseline_20261208_092321` (`CURRENT_STANDARD` & Git tag `baseline-20261208_092321`)
- **File UI Utama:**
  - `frontend/app/page.tsx`: Header kanan hanya `Saldo Token = [saldo]`, hero sapaan kontekstual + quick prompt file, email `[nama] ([email])` di atas kartu Paket & Saldo Token, tombol bawah sidebar 2 kolom berikon (Telegram, Top-up, Otomasi, Sandi, Keluar).
  - `frontend/app/phase-workspace-panels.tsx`: Baris 1 `Sync Web - Telegram : On/Off`, baris 2 `RAG (0/5)` & `Persona (0)` sejajar (`h-8`).
- **Pembaruan Backend & Bot Admin pada Baseline Ini:**
  - `backend/app/main.py` & `backend/app/api/routes_workspace.py`: Urutan `workspace_router` sebelum `files_router` dan alias `GET /api/v1/files/workspace` (`200 OK`).
  - `backend/app/services/telegram_monitor_service.py`: Alert sistem & monitoring terpusat ke `@OMAI_Notif_Bot` (`NOTIF_TELEGRAM_BOT_TOKEN`).
  - `backend/app/services/topup_notification.py` & `backend/app/api/routes_topup.py`: Persetujuan Top Up inline langsung via webhook **OMAI Pay** (`@OmAIpay_Bot`) di `/api/v1/topup/telegram-webhook`.
- **Perintah Deploy Wajib:** `/home/ubuntu/baselines/verify_no_downgrade.sh && cd /home/ubuntu/one-master-ai && docker compose up -d --build`

## Pembaruan Inkremental di Atas Baseline
- **Standardisasi Compiler & Dry-Run Automasi n8n** (`backend/app/services/automation_builder.py`, `backend/app/api/routes_telegram_central.py`): perbaikan sintaks node `Format Telegram`, toleransi SSL/timeout & `onError: continueRegularOutput` pada node `httpRequest`/`rssFeedRead`/`code`, konversi parameter URL dinamis (`_render_n8n_url`), penyaringan portal tertutup (`lpse.*.go.id`, dll.), serta fungsi standar `run_workflow_dry_run` (terverifikasi `ok=True, live=True` pada pola tiket `AUTO-51543C`).
- **Aktivasi Webhook Persetujuan Akun Baru `@OMAI_Notif_Bot`** (`backend/app/api/routes_admin.py`, `backend/app/services/registration_notification.py`): endpoint `POST /api/v1/admin/notif-telegram-webhook` aktif dengan secret token untuk tombol inline `✅ Terima` / `❌ Tolak` akun baru, perintah `/pending`, serta pembersihan `NOTIF_TELEGRAM_ADMIN_CHAT_ID=9206637444`.
- **Auto-Failover Model LLM Sumopod & Alert `@OMAI_Notif_Bot`** (`backend/app/services/llm_router.py`, `backend/app/services/master_agent.py`): otomatis beralih ke OpenRouter (`google/gemma-4-26b-a4b-it:free`) atau Groq (`openai/gpt-oss-120b`) saat Sumopod gagal/kehabisan saldo/timeout, mengaktifkan cooldown terukur + alert rate-limited ke `@OMAI_Notif_Bot` (`provider_route="failover_from_sumopod"`).
- **Pencarian Semantik RAG dengan `pgvector`** (`backend/app/services/knowledge_rag_service.py`, PostgreSQL 17): mengaktifkan ekstensi `vector` v0.8.7, tabel `rag_document_chunks` (`vector(384)` + indeks HNSW `vector_cosine_ops`), sinkronisasi berbasis hash konten, serta pencarian kemiripan kosinus (`<=>`) pada `retrieve_rag_context`.
- **Perintah Rekap Keuangan Harian `/rekap` pada `@OmAIpay_Bot`** (`backend/app/api/routes_topup.py`): menarik transaksi Top Up harian yang disetujui (zona waktu WIT), total pendapatan (`amount_idr`), token terdistribusi, jumlah antrean `pending`, dan jumlah pengguna aktif langsung dari PostgreSQL.
- **Tautan Bot Telegram User di Header Kanan Atas** (`frontend/app/page.tsx`): mengubah tombol header kanan atas menjadi link `Bot` + logo Telegram (`https://t.me/OMAI_user_Bot`, buka di tab baru), sementara tombol `/telegram` di sidebar tetap berfungsi untuk integrasi/memutuskan koneksi bot Telegram.
- **Baris Ringkas Pintasan Perintah (`/`)** (`frontend/app/page.tsx`): merapikan deretan tombol perintah di bawah kotak prompt menjadi 1 baris utama (`/template`, `/daftar_file`, `/cari_file`, `/folder`, `/status`) dengan tombol toggle `+6 lainnya` / `Ringkas`.
- **Badge Pill Saldo Token di Header Kanan Atas** (`frontend/app/page.tsx`): memperbarui teks polos `Saldo Token = ...` menjadi pill badge gelap dengan aksen emerald, ikon token, angka `tabular-nums`, dan tautan cepat ke `/topup` untuk pengguna reguler.
