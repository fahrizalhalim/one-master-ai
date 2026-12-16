"""Guard pembuatan dokumen: bila model berhenti bertanya meminta data,
sistem wajib mencoba ulang SATU kali dengan prompt draft-langsung
(placeholder kurung siku), bukan mengirim teks pertanyaan sebagai file.

Mencakup:
- detektor _looks_like_clarification (true/false untuk sampel representatif)
- master_agent: klarifikasi -> retry -> draft bermpenanda diterima
- master_agent: klarifikasi terus -> document_content None, tanpa klaim sukses
- routes_chat: jawaban klarifikasi tidak pernah menjadi tombol unduh file
"""

import uuid
from datetime import timedelta

from fastapi.testclient import TestClient

from app.main import app
from app.models.database import Base, SessionLocal, engine
from app.models.subscription import SubscriptionPlan, TokenWallet, UserSubscription
from app.models.user import User
from app.services import master_agent as ma
from app.services.auth_service import hash_password
from app.services.master_agent import _looks_like_clarification, master_agent
from app.services.token_service import wit_now

client = TestClient(app)
PW = "password1234"

CLARIFICATION = (
    "Untuk menyusun dokumen tersebut, mohon berikan nama lengkap, NIM, "
    "dan judul penelitiannya agar saya dapat membuatkannya. "
    "Silakan sebutkan datanya terlebih dahulu."
)

MARKED_DOC = (
    "<<<TELEGRAM_REPLY>>>\n"
    "Berikut draft dokumennya, silakan lengkapi bagian [kurung siku].\n"
    "<<<DOCUMENT_CONTENT>>>\n"
    "# Laporan Penelitian\n\n"
    "## Bab 1 Pendahuluan\n\n"
    "Paragraf pembuka yang substantif tentang topik penelitian. "
    "Peneliti: [Nama Lengkap] (NIM: [NIM]).\n\n"
    "## Bab 2 Pembahasan\n\n"
    "Uraian pembahasan lengkap dengan analisis dan contoh konkret "
    "hingga kesimpulan serta daftar pustaka.\n"
    "<<<END_DOCUMENT>>>"
)


def _fake_result(text):
    return {
        "text": text,
        "prompt_tokens": 10,
        "completion_tokens": 20,
        "provider": "groq",
        "model": "test-model",
        "provider_route": "primary",
    }


# --- Detektor ---------------------------------------------------------------

def test_detector_clarification_samples():
    assert _looks_like_clarification(CLARIFICATION) is True
    assert _looks_like_clarification(
        "Siapa nama lengkap Anda? Jurusan apa? Berapa semester saat ini?"
    ) is True
    assert _looks_like_clarification(
        "Sebelum kami menyusun surat tersebut, kami membutuhkan beberapa data berikut: nama, jabatan, dan tanggal kegiatan."
    ) is True


def test_detector_real_documents_are_not_clarification():
    letter = (
        "[UNIVERSITAS CONTOH]\nFakultas Teknik\n\n"
        "Nomor: [Nomor Surat]\nLampiran: -\nHal: Keterangan Aktif Kuliah\n\n"
        "Yang bertanda tangan di bawah ini menerangkan bahwa [Nama Lengkap] "
        "NIM [NIM] adalah mahasiswa aktif pada [Nama Instansi]."
    )
    assert _looks_like_clarification(letter) is False
    assert _looks_like_clarification(MARKED_DOC) is False
    rumusan = (
        "# Bab 1 Pendahuluan\n\n## 1.2 Rumusan Masalah\n\n"
        "1. Bagaimana pengaruh X terhadap Y pada mahasiswa?\n"
        "2. Seberapa besar pengaruh tersebut terhadap hasil belajar?\n\n"
        "## 1.3 Tujuan\n\nTujuan penelitian ini adalah menganalisis pengaruh X terhadap Y secara mendalam."
    )
    assert _looks_like_clarification(rumusan) is False
    assert _looks_like_clarification("") is False


# --- master_agent retry -----------------------------------------------------

def test_master_agent_retries_clarification_into_draft(monkeypatch):
    calls = {"n": 0}

    def fake_ask_ai(prompt, **kwargs):
        calls["n"] += 1
        return _fake_result(CLARIFICATION if calls["n"] == 1 else MARKED_DOC)

    monkeypatch.setattr(ma, "ask_ai", fake_ask_ai)
    res = master_agent(
        "buatkan laporan penelitian tentang motivasi belajar format docx",
        profession="Mahasiswa",
        document_mode=True,
        max_output_tokens=12000,
    )
    assert calls["n"] == 2
    assert res["document_content"]
    assert "# Laporan Penelitian" in res["document_content"]
    assert "[Nama Lengkap]" in res["document_content"]


def test_master_agent_persistent_clarification_yields_no_document(monkeypatch):
    def fake_ask_ai(prompt, **kwargs):
        return _fake_result(CLARIFICATION)

    monkeypatch.setattr(ma, "ask_ai", fake_ask_ai)
    res = master_agent(
        "buatkan laporan penelitian tentang motivasi belajar format docx",
        profession="Mahasiswa",
        document_mode=True,
        max_output_tokens=12000,
    )
    assert res["document_content"] is None
    assert "mohon berikan" in res["answer"].lower()
    assert "berhasil dibuat" not in res["answer"].lower()


# --- routes_chat: teks pertanyaan tidak menjadi file ------------------------

def _make_user_with_wallet(balance=500000):
    Base.metadata.create_all(bind=engine)
    email = f"docguard-{uuid.uuid4().hex}@test.ac.id"
    db = SessionLocal()
    try:
        user = User(
            email=email,
            password_hash=hash_password(PW),
            role="user",
            status="active",
            is_active=True,
        )
        db.add(user)
        db.flush()
        plan = db.query(SubscriptionPlan).filter(SubscriptionPlan.code == "starter").first()
        if plan is None:
            plan = SubscriptionPlan(
                id=str(uuid.uuid4()), code="starter", name="Starter",
                token_amount=100000, daily_token_limit=75000,
                duration_days=30, sort_order=1, is_active=True,
            )
            db.add(plan)
            db.flush()
        now = wit_now()
        db.add(UserSubscription(
            id=str(uuid.uuid4()), user_id=user.id, plan_id=plan.id,
            status="active", daily_token_limit=75000,
            current_period_start=now - timedelta(days=1),
            current_period_end=now + timedelta(days=29),
        ))
        db.add(TokenWallet(user_id=user.id, topup_balance=balance))
        db.commit()
    finally:
        db.close()
    r = client.post("/api/v1/auth/login", data={"username": email, "password": PW})
    assert r.status_code == 200, r.text
    return {"Authorization": f"Bearer {r.json()['access_token']}"}


def test_formal_letter_docx_builder_with_lists(tmp_path):
    """Regresi: build_formal_letter_docx melempar NameError WD_TAB_ALIGNMENT
    (import hanya ada di fungsi lain) sehingga SEMUA surat .docx gagal dibuat."""
    from app.services.print_layout_service import build_formal_letter_docx

    body = (
        "[UNIVERSITAS CONTOH]\nFakultas Teknik\nJalan Merdeka No. 1\n\n"
        "Nomor: [Nomor Surat]\nPerihal: Keterangan Aktif Kuliah\n\n"
        "Kepada Yth.\n[Nama Mahasiswa]\ndi Tempat\n\n"
        "Dengan hormat, yang bertanda tangan di bawah ini menerangkan bahwa:\n\n"
        "- Nama: [Nama Lengkap]\n- NIM: [NIM]\n\n"
        "Dasar hukum:\n1. Peraturan Menteri Pendidikan Tinggi Nomor 1 Tahun 2025.\n"
        "2. Statuta kampus tahun 2024.\n\n"
        "Demikian surat keterangan ini dibuat untuk dipergunakan sebagaimana mestinya.\n\n"
        "[Kota], [Tanggal]\n\nDekan,\n\n[Nama Pejabat]\nNIP. [NIP]\n"
    )
    out = tmp_path / "surat.docx"
    build_formal_letter_docx("Surat Keterangan Aktif Kuliah", body, out)
    assert out.exists() and out.stat().st_size > 0


def test_chat_clarification_never_becomes_download(monkeypatch):
    headers = _make_user_with_wallet()

    def fake_master_agent(**kwargs):
        return {
            "skill": "general",
            "answer": CLARIFICATION,
            "document_content": None,
            "prompt_tokens": 10,
            "completion_tokens": 20,
            "total_tokens": 30,
            "provider": "groq",
            "model": "test-model",
            "provider_route": "primary",
        }

    monkeypatch.setattr("app.api.routes_chat.master_agent", fake_master_agent)
    r = client.post(
        "/api/v1/chat",
        json={"message": "buatkan surat keterangan aktif kuliah format docx"},
        headers=headers,
    )
    assert r.status_code == 200, r.text
    data = r.json()
    actions = data.get("actions") or []
    assert not any(a.get("type") == "download_file" for a in actions)
    assert "berhasil dibuat dalam format" not in data["answer"].lower()
