"""Estimasi jumlah token teks menggunakan tiktoken.

Digunakan untuk reservasi token agar cadangan saldo lebih dekat dengan
pemakaian aktual, bukan estimasi karakter mentah (len // 3) yang cenderung
berlebihan.
"""

import tiktoken


def estimate_tokens(text: str, model: str | None = None) -> int:
    """Estimasi jumlah token untuk teks.

    Menggunakan encoding cl100k_base (digunakan GPT-4, GPT-3.5, dan
    kebanyakan model OpenAI-kompatibel termasuk Groq) sebagai default
    bila model tidak dikenal atau encoding tidak tersedia.
    """
    if not text:
        return 0
    encoding = None
    if model:
        try:
            encoding = tiktoken.encoding_for_model(model)
        except KeyError:
            encoding = None
    if encoding is None:
        encoding = tiktoken.get_encoding("cl100k_base")
    return len(encoding.encode(text))
