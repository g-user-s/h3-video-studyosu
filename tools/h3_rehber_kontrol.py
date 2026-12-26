#!/usr/bin/env python3
"""Hazır H3 prompt'larını üretimden önce denetler (Gemini ve GPU gerekmez).

    python tools/h3_rehber_kontrol.py prompt.txt [blok2.txt ...] [--saniye 15]

Bir dosyada birden çok blok olabilir: '=== BLOK 1 (15 sn) ===' ya da 'BLOK 1 PROMPTU' başlıklarıyla ayrılır.
Kural hatası varsa çıkış kodu 1, yoksa 0. Uyarılar çıkış kodunu değiştirmez."""

import argparse
import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from h3app import prompt_audit  # noqa: E402

HEAD_RE = re.compile(r"^[=\s]*BLOK\s*(\d+)(?:\s*\((\d+)\s*sn\)|\s+PROMPTU)?[ \t=]*$", re.I | re.M)
START_RE = re.compile(r"^[ \t]*(?:subject_definitions|integrated_multimodal_description):", re.M)


def load(path, seconds):
    text = open(path, encoding="utf-8").read()
    heads = list(HEAD_RE.finditer(text))
    if not heads:
        return [{"name": os.path.basename(path), "seconds": seconds, "prompt": text.strip()}]
    out = []
    for i, h in enumerate(heads):
        body = text[h.end():heads[i + 1].start() if i + 1 < len(heads) else len(text)]
        m = START_RE.search(body)
        body = body[m.start():] if m else body
        out.append({"name": f"Blok {h[1]}", "seconds": float(h[2] or seconds), "prompt": re.sub(r"\n=+\s*$", "", body).strip()})
    return out


def main(argv=None):
    ap = argparse.ArgumentParser(description="H3 prompt rehber kontrolü")
    ap.add_argument("dosyalar", nargs="+")
    ap.add_argument("--saniye", type=float, default=15)
    a = ap.parse_args(argv)
    blocks = [b for p in a.dosyalar for b in load(p, a.saniye)]
    bad = False
    for i, b in enumerate(blocks, 1):
        b["block"] = i          # sıra; mesajlarda dosyadaki başlık (name) yazılır
        r = prompt_audit.audit(b["prompt"], b["seconds"])
        bad |= bool(r["errors"])
        print(f"{b['name']}: {'GEÇEMEDİ' if r['errors'] else 'GEÇTİ'}")
        for e in r["errors"]:
            print("  ❌", e)
        for w in r["warnings"]:
            print("  ⚠️", w)
    cross = prompt_audit.audit_blocks(blocks)
    for e in cross:
        print("❌ Bloklar arası:", e)
    return 1 if bad or cross else 0


if __name__ == "__main__":
    sys.exit(main())
