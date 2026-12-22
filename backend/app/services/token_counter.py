"""Estimasi jumlah token teks menggunakan tiktoken.

Digunakan untuk reservasi token agar cadangan saldo lebih dekat dengan
pemakaian aktual, bukan estimasi karakter mentah (len // 3) yang cenderung
berlebihan.
"""

import tiktoken

# Perkiraan token per gambar/frame untuk model vision (satu gambar maks 1280px
# ~ beberapa tile + overhead instruksi visual).
IMAGE_TOKEN_ESTIMATE = 1024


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


def estimate_image_tokens(
    image_data_url: str | None = None,
    image_data_urls: list[str] | None = None,
) -> int:
    """Estimasi token visual untuk gambar/frame unik yang dilampirkan."""
    urls: list[str] = []
    if image_data_url:
        urls.append(image_data_url)
    for url in image_data_urls or []:
        if url and url not in urls:
            urls.append(url)
    return len(urls) * IMAGE_TOKEN_ESTIMATE
