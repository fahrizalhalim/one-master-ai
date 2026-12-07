"""Render blok diagram (Mermaid / ERD) menjadi gambar PNG untuk DOCX & PDF."""

import base64
import math
import re
from pathlib import Path

import httpx
from PIL import Image, ImageDraw, ImageFont

_MERMAID_STARTERS = (
    "erdiagram", "flowchart", "graph ", "graph\n",
    "sequencediagram", "classdiagram", "statediagram", "gantt", "pie",
)


def is_diagram_code(lang: str, code: str) -> bool:
    l = (lang or "").strip().lower()
    if l in {"mermaid", "erd", "erdiagram", "flowchart", "diagram", "plantuml"}:
        return True
    first = next((ln.strip().lower() for ln in str(code or "").splitlines() if ln.strip()), "")
    return first.startswith(_MERMAID_STARTERS) or first.startswith("@startuml")


def _is_valid_png(data: bytes) -> bool:
    return bool(data) and len(data) > 200 and data[:8] == b"\x89PNG\r\n\x1a\n"


def _render_local_er_diagram(code: str, out_path: Path) -> Path | None:
    """Renderer lokal offline untuk blok Mermaid erDiagram menggunakan Pillow."""
    entities: dict[str, list[str]] = {}
    relations: list[tuple[str, str, str, str, str]] = []
    cur_ent: str | None = None

    rel_re = re.compile(
        r"^([A-Za-z0-9_]+)\s+([|o}{]{1,2}--[|o}{]{1,2})\s+([A-Za-z0-9_]+)(?:\s*:\s*\"?([^\"]+)\"?)?$"
    )
    ent_start_re = re.compile(r"^([A-Za-z0-9_]+)\s*\{\s*$")

    for raw in str(code or "").splitlines():
        s = raw.strip()
        if not s or s.lower().startswith("erdiagram") or s.startswith("%%"):
            continue
        if cur_ent:
            if s == "}":
                cur_ent = None
            else:
                entities[cur_ent].append(s)
            continue
        m_ent = ent_start_re.match(s)
        if m_ent:
            cur_ent = m_ent.group(1)
            entities.setdefault(cur_ent, [])
            continue
        m_rel = rel_re.match(s)
        if m_rel:
            e1, card, e2, lbl = m_rel.groups()
            entities.setdefault(e1, [])
            entities.setdefault(e2, [])
            left_c, right_c = card.split("--", 1)
            relations.append((e1, left_c, right_c, e2, (lbl or "").strip()))

    if not entities:
        return None

    try:
        f_title = ImageFont.truetype("/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf", 22)
        f_body = ImageFont.truetype("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf", 18)
        f_lbl = ImageFont.truetype("/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf", 16)
    except OSError:
        f_title = f_body = f_lbl = ImageFont.load_default()

    names = list(entities.keys())
    cols = 2 if len(names) <= 4 else 3
    rows = math.ceil(len(names) / cols)
    box_w, hdr_h, row_h = 440, 46, 30
    gap_x, gap_y, margin = 170, 120, 70

    row_heights = []
    for r in range(rows):
        chunk = names[r * cols : (r + 1) * cols]
        max_attrs = max((max(1, len(entities[nm])) for nm in chunk), default=1)
        row_heights.append(hdr_h + max_attrs * row_h + 18)

    width = margin * 2 + cols * box_w + (cols - 1) * gap_x
    height = margin * 2 + sum(row_heights) + max(0, rows - 1) * gap_y
    img = Image.new("RGB", (width, height), "#FFFFFF")
    draw = ImageDraw.Draw(img)

    boxes: dict[str, tuple[int, int, int, int]] = {}
    y_cursor = margin
    for r in range(rows):
        chunk = names[r * cols : (r + 1) * cols]
        bh = row_heights[r]
        for c, nm in enumerate(chunk):
            x0 = margin + c * (box_w + gap_x)
            y0 = y_cursor
            x1, y1 = x0 + box_w, y0 + bh
            boxes[nm] = (x0, y0, x1, y1)
            draw.rounded_rectangle([x0, y0, x1, y1], radius=10, fill="#F8FAFC", outline="#1E3A8A", width=3)
            draw.rounded_rectangle([x0, y0, x1, y0 + hdr_h], radius=10, fill="#172554")
            draw.rectangle([x0, y0 + hdr_h - 10, x1, y0 + hdr_h], fill="#172554")
            draw.text((x0 + 16, y0 + 11), nm, font=f_title, fill="#FFFFFF")
            attrs = entities[nm] or ["(entitas)"]
            for idx, attr in enumerate(attrs):
                ay = y0 + hdr_h + 10 + idx * row_h
                color = "#B45309" if "PK" in attr else ("#1D4ED8" if "FK" in attr else "#1E293B")
                draw.text((x0 + 16, ay), attr[:42], font=f_body, fill=color)
        y_cursor += bh + gap_y

    def _card_txt(tok: str) -> str:
        return "0..*" if "{" in tok or "}" in tok else "1"

    for e1, lc, rc, e2, lbl in relations:
        if e1 not in boxes or e2 not in boxes:
            continue
        ax0, ay0, ax1, ay1 = boxes[e1]
        bx0, by0, bx1, by1 = boxes[e2]
        acx, acy = (ax0 + ax1) // 2, (ay0 + ay1) // 2
        bcx, bcy = (bx0 + bx1) // 2, (by0 + by1) // 2
        if abs(acx - bcx) >= abs(acy - bcy):
            p1 = (ax1, acy) if acx < bcx else (ax0, acy)
            p2 = (bx0, bcy) if acx < bcx else (bx1, bcy)
        else:
            p1 = (acx, ay1) if acy < bcy else (acx, ay0)
            p2 = (bcx, by0) if acy < bcy else (bcx, by1)
        draw.line([p1, p2], fill="#334155", width=3)
        draw.text((p1[0] + (10 if p2[0] >= p1[0] else -36), p1[1] - 22), _card_txt(lc), font=f_lbl, fill="#DC2626")
        draw.text((p2[0] + (-36 if p2[0] >= p1[0] else 10), p2[1] - 22), _card_txt(rc), font=f_lbl, fill="#DC2626")
        if lbl:
            mx, my = (p1[0] + p2[0]) // 2, (p1[1] + p2[1]) // 2
            bbox = draw.textbbox((0, 0), lbl, font=f_lbl)
            tw, th = bbox[2] - bbox[0], bbox[3] - bbox[1]
            draw.rectangle([mx - tw // 2 - 6, my - th // 2 - 4, mx + tw // 2 + 6, my + th // 2 + 4], fill="#EFF6FF", outline="#93C5FD")
            draw.text((mx - tw // 2, my - th // 2), lbl, font=f_lbl, fill="#1E3A8A")

    img.save(out_path, format="PNG", optimize=True)
    return out_path if out_path.is_file() and out_path.stat().st_size > 0 else None


def render_diagram_to_png(code: str, out_path: Path, lang: str = "mermaid") -> Path | None:
    src = str(code or "").strip()
    if not src:
        return None
    engine = "plantuml" if ((lang or "").lower() == "plantuml" or "@startuml" in src.lower()) else "mermaid"

    try:
        resp = httpx.post(
            f"https://kroki.io/{engine}/png",
            content=src.encode("utf-8"),
            headers={"Content-Type": "text/plain; charset=utf-8"},
            timeout=15.0,
        )
        if resp.status_code == 200 and _is_valid_png(resp.content):
            out_path.write_bytes(resp.content)
            return out_path
    except Exception:
        pass

    if engine == "mermaid":
        try:
            encoded = base64.urlsafe_b64encode(src.encode("utf-8")).decode("ascii")
            resp = httpx.get(f"https://mermaid.ink/img/{encoded}", timeout=12.0)
            if resp.status_code == 200 and _is_valid_png(resp.content):
                out_path.write_bytes(resp.content)
                return out_path
        except Exception:
            pass

    return _render_local_er_diagram(src, out_path)
