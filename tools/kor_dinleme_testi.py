#!/usr/bin/env python3
"""Bitmiş videolarda kör dinlemeyi dener: hangi model telaffuz hatasını yakalıyor? GPU gerekmez.

    GEMINI=... python tools/kor_dinleme_testi.py iyi.mp4 hatali.mp4 --beklenen "Dede, koltuk boş mu?" "Boş kızım."

Anahtar GEMINI ya da GEMINI_API_KEY ortam değişkeninden okunur, yazdırılmaz. Modele yalnızca ses gider; beklenen
replikler sadece bu bilgisayarda karşılaştırılır."""

import argparse
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from h3app import config, review  # noqa: E402


def main(argv=None):
    ap = argparse.ArgumentParser(description="Kör dinleme testi")
    ap.add_argument("videolar", nargs="+")
    ap.add_argument("--beklenen", nargs="+", required=True, help="videoda söylenmesi gereken replikler, sırayla")
    ap.add_argument("--dil", default="Turkish")
    ap.add_argument("--modeller", nargs="+", default=list(dict.fromkeys([*config.REVIEW_MODELS, config.GEMINI_MODEL])))
    ap.add_argument("--tekrar", type=int, default=3)
    a = ap.parse_args(argv)
    key = os.environ.get("GEMINI") or os.environ.get("GEMINI_API_KEY")
    if not key:
        print("GEMINI ortam değişkeni yok.")
        return 2
    for video in a.videolar:
        print(f"\n{os.path.basename(video)}")
        for model in a.modeller:
            for n in range(1, a.tekrar + 1):
                r = review.transcribe(video, key, a.dil, (model,), log=print)
                if r is None:
                    print(f"  {model} #{n}: yanıt yok")
                    continue
                diff = review.word_diff(a.beklenen, r["transcript"])
                print(f"  {model} #{n}: {review.diff_text(diff) or 'fark yok'} | " + " / ".join(t["text"] for t in r["transcript"]))
    return 0


if __name__ == "__main__":
    sys.exit(main())
