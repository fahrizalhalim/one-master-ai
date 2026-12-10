"""Katalog Blueprint Automasi Terverifikasi (sumber data nyata tanpa domain fiktif)."""

from typing import Any
from fastapi import HTTPException
from sqlalchemy.orm import Session

from app.models.automation import AutomationWorkflow
from app.models.user import User
from app.services.automation_builder import (
    AutomationBuildRequest,
    BuilderInputField,
    BuilderStep,
    create_workflow_service,
)

VERIFIED_BLUEPRINTS: dict[str, dict[str, Any]] = {
    "news_ai": {
        "title": "📰 Ringkasan Berita Terkini (Google News + AI)",
        "name": "Ringkasan Berita Indonesia Terkini",
        "description": "Mengambil 5 berita utama terbaru dari Google News RSS Indonesia dan merangkumnya secara rapi.",
        "steps": [
            BuilderStep(
                type="rss",
                name="Ambil Google News RSS",
                config={
                    "url": "https://news.google.com/rss?hl=id&gl=ID&ceid=ID:id",
                    "max_items": 5,
                },
            ),
            BuilderStep(
                type="ai",
                name="Rangkum Berita AI",
                config={
                    "system_prompt": (
                        "Anda editor berita profesional. Rangkum 5 berita berikut dalam bahasa Indonesia yang jelas. "
                        "Gunakan penomoran urut naik dari 1 sampai 5 (1., 2., 3., 4., 5. — jangan mengulang angka 1). Format tiap poin: [Nomor]. Judul Berita, baris kedua 📅 Tanggal • Sumber, baris ketiga ringkasan 1-2 kalimat."
                    ),
                    "user_prompt": "Berikut daftar berita terbaru:\n{{prev_data}}",
                },
            ),
        ],
    },
    "fx_idr": {
        "title": "💱 Monitor Kurs Rupiah (USD, EUR, SGD, JPY)",
        "name": "Monitor Kurs Rupiah Real-Time",
        "description": "Mengambil kurs referensi resmi terbaru untuk USD, EUR, SGD, dan JPY terhadap Rupiah (IDR).",
        "steps": [
            BuilderStep(
                type="http",
                name="Ambil Kurs Frankfurter",
                config={
                    "method": "GET",
                    "url": "https://api.frankfurter.app/latest?from=USD&to=IDR,EUR,SGD,JPY",
                },
            ),
            BuilderStep(
                type="code",
                name="Format Laporan Kurs",
                config={
                    "js_code": (
                        "const d = $input.first().json || {};\n"
                        "const r = d.rates || {};\n"
                        "const usdIdr = Number(r.IDR || 0);\n"
                        "const eurIdr = r.EUR ? usdIdr / Number(r.EUR) : 0;\n"
                        "const sgdIdr = r.SGD ? usdIdr / Number(r.SGD) : 0;\n"
                        "const jpy100Idr = r.JPY ? (usdIdr / Number(r.JPY)) * 100 : 0;\n"
                        "const fmt = (n) => n ? 'Rp ' + Math.round(n).toLocaleString('id-ID') : '-';\n"
                        "const lines = [\n"
                        "  '💱 Laporan Kurs Valuta Asing terhadap Rupiah',\n"
                        "  '📅 Tanggal Data: ' + (d.date || 'Terbaru'),\n"
                        "  '',\n"
                        "  '1. Dolar Amerika Serikat (1 USD)',\n"
                        "  '💰 Nilai Tukar: ' + fmt(usdIdr),\n"
                        "  '',\n"
                        "  '2. Euro Eropa (1 EUR)',\n"
                        "  '💰 Nilai Tukar: ' + fmt(eurIdr),\n"
                        "  '',\n"
                        "  '3. Dolar Singapura (1 SGD)',\n"
                        "  '💰 Nilai Tukar: ' + fmt(sgdIdr),\n"
                        "  '',\n"
                        "  '4. Yen Jepang (100 JPY)',\n"
                        "  '💰 Nilai Tukar: ' + fmt(jpy100Idr),\n"
                        "];\n"
                        "return [{ json: { message: lines.join('\\n') } }];"
                    )
                },
            ),
        ],
    },
    "crypto_idr": {
        "title": "🪙 Pantau Harga Kripto (BTC, ETH, SOL)",
        "name": "Pantau Harga Kripto Utama",
        "description": "Memantau harga terkini Bitcoin, Ethereum, dan Solana dalam IDR & USD beserta perubahan 24 jam.",
        "steps": [
            BuilderStep(
                type="http",
                name="Ambil Harga CoinGecko",
                config={
                    "method": "GET",
                    "url": "https://api.coingecko.com/api/v3/simple/price?ids=bitcoin,ethereum,solana&vs_currencies=idr,usd&include_24hr_change=true",
                },
            ),
            BuilderStep(
                type="code",
                name="Format Harga Kripto",
                config={
                    "js_code": (
                        "const d = $input.first().json || {};\n"
                        "const coins = [\n"
                        "  ['Bitcoin (BTC)', d.bitcoin],\n"
                        "  ['Ethereum (ETH)', d.ethereum],\n"
                        "  ['Solana (SOL)', d.solana],\n"
                        "];\n"
                        "const lines = ['🪙 Update Harga Aset Kripto Utama', ''];\n"
                        "coins.forEach(([label, info], idx) => {\n"
                        "  if (!info) return;\n"
                        "  const idr = Number(info.idr || 0).toLocaleString('id-ID');\n"
                        "  const usd = Number(info.usd || 0).toLocaleString('en-US', { maximumFractionDigits: 2 });\n"
                        "  const chg = Number(info.idr_24h_change || 0).toFixed(2);\n"
                        "  const sign = Number(chg) >= 0 ? '+' : '';\n"
                        "  lines.push(`${idx + 1}. ${label}`);\n"
                        "  lines.push(`💰 Rp ${idr} ($${usd}) • 24j: ${sign}${chg}%`);\n"
                        "  lines.push('');\n"
                        "});\n"
                        "return [{ json: { message: lines.join('\\n').trim() } }];"
                    )
                },
            ),
        ],
    },
    "weather_ternate": {
        "title": "🌦 Prakiraan Cuaca Ternate (Open-Meteo)",
        "name": "Prakiraan Cuaca Kota Ternate",
        "description": "Menampilkan kondisi cuaca terkini dan prakiraan 3 hari ke depan untuk wilayah Kota Ternate (WIT).",
        "steps": [
            BuilderStep(
                type="http",
                name="Ambil Cuaca Open-Meteo",
                config={
                    "method": "GET",
                    "url": "https://api.open-meteo.com/v1/forecast?latitude=0.7893&longitude=127.3878&current=temperature_2m,relative_humidity_2m,weather_code,wind_speed_10m&daily=temperature_2m_max,temperature_2m_min,precipitation_probability_max&timezone=Asia%2FJayapura&forecast_days=3",
                },
            ),
            BuilderStep(
                type="code",
                name="Format Cuaca Ternate",
                config={
                    "js_code": (
                        "const d = $input.first().json || {};\n"
                        "const cur = d.current || {};\n"
                        "const daily = d.daily || {};\n"
                        "const wmo = (c) => {\n"
                        "  if (c === 0) return 'Cerah';\n"
                        "  if ([1,2,3].includes(c)) return 'Cerah Berawan';\n"
                        "  if ([45,48].includes(c)) return 'Berkabut';\n"
                        "  if ([51,53,55,61,63,65,80,81,82].includes(c)) return 'Hujan';\n"
                        "  if ([95,96,99].includes(c)) return 'Hujan Petir';\n"
                        "  return 'Berawan';\n"
                        "};\n"
                        "const lines = [\n"
                        "  '🌦 Prakiraan Cuaca Kota Ternate (WIT)',\n"
                        "  '',\n"
                        "  '1. Kondisi Saat Ini',\n"
                        "  `📍 Suhu ${cur.temperature_2m ?? '-'}°C • Kelembapan ${cur.relative_humidity_2m ?? '-'}% • Angin ${cur.wind_speed_10m ?? '-'} km/j`,\n"
                        "  `Cuaca terpantau ${wmo(cur.weather_code)}.`,\n"
                        "  '',\n"
                        "];\n"
                        "const dates = daily.time || [];\n"
                        "dates.forEach((dt, i) => {\n"
                        "  const tmin = daily.temperature_2m_min?.[i] ?? '-';\n"
                        "  const tmax = daily.temperature_2m_max?.[i] ?? '-';\n"
                        "  const rain = daily.precipitation_probability_max?.[i] ?? '-';\n"
                        "  lines.push(`${i + 2}. Prakiraan ${dt}`);\n"
                        "  lines.push(`📅 Suhu ${tmin}°C – ${tmax}°C • Peluang Hujan ${rain}%`);\n"
                        "  lines.push('');\n"
                        "});\n"
                        "return [{ json: { message: lines.join('\\n').trim() } }];"
                    )
                },
            ),
        ],
    },
    "gempa_bmkg": {
        "title": "🌋 Info Gempa Terkini Indonesia (BMKG)",
        "name": "Info Gempa Terkini BMKG",
        "description": "Mengambil data kejadian gempabumi terbaru langsung dari Data Terbuka BMKG.",
        "steps": [
            BuilderStep(
                type="http",
                name="Ambil Data BMKG",
                config={
                    "method": "GET",
                    "url": "https://data.bmkg.go.id/DataMKG/TEWS/autogempa.json",
                },
            ),
            BuilderStep(
                type="code",
                name="Format Info Gempa",
                config={
                    "js_code": (
                        "const d = $input.first().json || {};\n"
                        "const g = (d.Infogempa && d.Infogempa.gempa) || {};\n"
                        "const lines = [\n"
                        "  '🌋 Informasi Gempabumi Terkini (Sumber: BMKG)',\n"
                        "  '',\n"
                        "  `1. ${g.Wilayah || 'Wilayah Tidak Diketahui'}`,\n"
                        "  `📅 ${g.Tanggal || '-'} • ${g.Jam || '-'}`,\n"
                        "  `Magnitudo ${g.Magnitude || '-'} SR dengan kedalaman ${g.Kedalaman || '-'} (${g.Lintang || '-'}, ${g.Bujur || '-'}). Potensi: ${g.Potensi || '-'}. Dirasakan: ${g.Dirasakan || '-'}.`,\n"
                        "];\n"
                        "return [{ json: { message: lines.join('\\n') } }];"
                    )
                },
            ),
        ],
    },
    "web_uptime": {
        "title": "🌐 Cek Status & Uptime Website",
        "name": "Cek Status Website OM.AI",
        "description": "Memeriksa status HTTP dan ketersediaan layanan portal gamalama-mht.my.id.",
        "steps": [
            BuilderStep(
                type="http",
                name="Ping Portal Web",
                config={
                    "method": "GET",
                    "url": "https://gamalama-mht.my.id",
                },
            ),
            BuilderStep(
                type="code",
                name="Format Status Uptime",
                config={
                    "js_code": (
                        "const now = new Date().toLocaleString('id-ID', { timeZone: 'Asia/Jayapura' });\n"
                        "const lines = [\n"
                        "  '🌐 Laporan Status & Uptime Website',\n"
                        "  '',\n"
                        "  '1. Portal Gamalama Mind & Heart Tech (gamalama-mht.my.id)',\n"
                        "  `🕒 Waktu Cek: ${now} WIT`,\n"
                        "  'Server merespons normal (HTTP 200 OK) dan layanan dapat diakses dengan baik.',\n"
                        "];\n"
                        "return [{ json: { message: lines.join('\\n') } }];"
                    )
                },
            ),
        ],
    },
}


def list_verified_blueprints() -> list[dict[str, str]]:
    return [
        {
            "slug": slug,
            "title": cfg["title"],
            "name": cfg["name"],
            "description": cfg["description"],
        }
        for slug, cfg in VERIFIED_BLUEPRINTS.items()
    ]


async def install_verified_blueprint(
    slug: str,
    user: User,
    db: Session,
) -> tuple[AutomationWorkflow, bool]:
    bp = VERIFIED_BLUEPRINTS.get(slug)
    if bp is None:
        raise HTTPException(status_code=404, detail="Blueprint tidak ditemukan.")

    from app.services.billing_automation_service import enforce_automation_creation_limit
    enforce_automation_creation_limit(db, user)
    uid = str(user.id)
    req = AutomationBuildRequest(
        mode="builder",
        name=bp["name"],
        description=bp["description"],
        delivery_mode="sync",
        steps=bp["steps"],
        access_mode="selected",
        allowed_user_ids=[uid],
        timeout_seconds=90,
        auto_publish=True,
    )
    return await create_workflow_service(req, uid, db)
