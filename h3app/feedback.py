"""İzleme geçmişi: her izlenen video adayı için ne beklendi, ne duyuldu, hangi kelimeler farklıydı, karar ne oldu.

- `geri_bildirim.jsonl`      : makine okur, satır başına bir video adayı
- `geri_bildirim_raporu.md`  : insan okur, tüm oturumların özeti (en çok sorun çıkaran kelimeler, kusur türleri...)

Colab her oturumda diski sıfırlar; bu yüzden yazmadan önce Drive'daki geçmiş okunup birleştirilir, üstüne yazılmaz.
"""

import json
import os
from collections import Counter

from . import review

LOG_NAME = "geri_bildirim.jsonl"
REPORT_NAME = "geri_bildirim_raporu.md"
REGENERATED, ACCEPTED, GAVE_UP, UNWATCHED = "yeniden üretildi", "kabul edildi", "kusurlu kaldı", "izlenemedi"


def _read(path):
    """{video: kayıt}; bozuk satırlar atlanır."""
    out = {}
    if path and os.path.isfile(path):
        with open(path, encoding="utf-8") as f:
            for line in f:
                try:
                    e = json.loads(line)
                    out[e["video"]] = e
                except (ValueError, KeyError, TypeError):
                    continue
    return out


def load(out_dir, drive_dir=None):
    """Drive ve yerel geçmişin birleşimi, zaman sırasıyla. Aynı video iki yerde varsa bu oturumunki geçerlidir."""
    merged = _read(os.path.join(drive_dir, LOG_NAME)) if drive_dir else {}
    merged.update(_read(os.path.join(out_dir, LOG_NAME)))
    return sorted(merged.values(), key=lambda e: (str(e.get("zaman", "")), e["video"]))


def entry(video, when, method, seed, attempt, prompt, result, decision, chosen=False):
    """Bir adayın kaydı. result: review.review_video çıktısı ya da None (izlenemedi)."""
    res = result or {}
    return {"zaman": when, "video": video, "yontem": method, "seed": seed, "deneme": attempt, "karar": decision,
            "secildi": bool(chosen), "izleyici": res.get("model", ""), "beklenen": review.dialogue_lines(prompt),
            "duyulan": res.get("transcript") or [],
            "yanlis_kelimeler": [w for d in res.get("defects") or [] for w in d.get("words") or []],
            "kusurlar": [{k: d[k] for k in ("start_s", "end_s", "severity", "category", "description")}
                         for d in res.get("defects") or []]}


def _write(path, text):
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        f.write(text)
    os.replace(tmp, path)


def save(new, out_dir, drive_dir=None):
    """Kayıtları ekler (aynı video varsa yeniler), raporu yeniden yazar; iki dosyanın yolunu döner."""
    os.makedirs(out_dir, exist_ok=True)
    merged = {e["video"]: e for e in load(out_dir, drive_dir)}
    merged.update({e["video"]: e for e in new})
    rows = sorted(merged.values(), key=lambda e: (str(e.get("zaman", "")), e["video"]))
    paths = [os.path.join(out_dir, LOG_NAME), os.path.join(out_dir, REPORT_NAME)]
    _write(paths[0], "".join(json.dumps(e, ensure_ascii=False) + "\n" for e in rows))
    _write(paths[1], report(rows))
    return paths


def _cell(text):
    return str(text).replace("|", "/").replace("\n", " ").strip()


def word_stats(rows):
    """[(kelime, yanlış, toplam, Counter(duyulanlar))], en çok yanlış çıkan önce. toplam: transkripti olan adaylarda
    kelimenin kaç kez söylenmesi beklendiği. Yazım farkı (İ/i, kesme işareti) aynı kelime sayılır."""
    total, wrong, heard, shown = Counter(), Counter(), {}, {}
    for e in rows:
        if e.get("duyulan"):
            for line in e.get("beklenen") or []:
                total.update(key for _, key in review.words(line))
        for w in e.get("yanlis_kelimeler") or []:
            for text, key in review.words(w.get("beklenen")):
                wrong[key] += 1
                shown.setdefault(key, text)
                heard.setdefault(key, Counter())[w.get("duyulan") or "(söylenmedi)"] += 1
    return [(shown[k], n, max(n, total[k]), heard[k])
            for k, n in sorted(wrong.items(), key=lambda x: (-x[1], shown[x[0]]))]


def report(rows, limit=20):
    """Markdown özet."""
    if not rows:
        return "Henüz izleme kaydı yok. Otomatik izleme açıkken bir video üretin."
    watched = [e for e in rows if e.get("karar") != UNWATCHED]
    clean = sum(1 for e in watched if not e.get("kusurlar"))
    again = sum(1 for e in rows if e.get("karar") == REGENERATED)
    out = ["# İzleme geri bildirimi", "",
           f"{len(watched)} video izlendi · {clean} kusursuz · {again} kez yeniden üretildi"
           + (f" · {len(rows) - len(watched)} video izlenemedi" if len(rows) > len(watched) else ""), "",
           "“Duyulan”, Gemini'nin duyduğudur; emin olmak için videoyu kendiniz de dinleyin.", ""]
    stats = word_stats(rows)
    if stats:
        out += ["## En çok yanlış çıkan kelimeler", "", "| Kelime | Yanlış / toplam | Duyulan |", "|---|---|---|"]
        out += [f"| {_cell(w)} | {n} / {t} | " + _cell(", ".join(f"{h} ({c})" if c > 1 else h for h, c in hs.most_common(4))) + " |"
                for w, n, t, hs in stats[:limit]] + [""]
    kinds = Counter((d.get("category") or "diğer", d.get("severity")) for e in rows for d in e.get("kusurlar") or [])
    if kinds:
        names = sorted({k for k, _ in kinds}, key=lambda k: (-sum(kinds[k, s] for s in review.SEVERITIES), k))
        out += ["## Kusur türleri", "", "| Tür | Yüksek | Orta | Düşük |", "|---|---|---|---|"]
        out += [f"| {_cell(k)} | " + " | ".join(str(kinds[k, s]) for s in review.SEVERITIES) + " |" for k in names[:limit]] + [""]
    out += [f"## Son videolar (en yeni {min(limit, len(rows))})", "", "| Video | Karar | Yanlış kelimeler | Diğer kusurlar |", "|---|---|---|---|"]
    for e in list(reversed(rows))[:limit]:
        other = [d["description"] for d in e.get("kusurlar") or [] if not d["description"].startswith("Replik ")]
        silent = any(d["description"].startswith("Replik duyulmadı") for d in e.get("kusurlar") or [])
        words = review.diff_text(e.get("yanlis_kelimeler") or []) or ("replik duyulmadı" if silent else "–")
        out.append(f"| {_cell(e['video'])}{' ⭐' if e.get('secildi') else ''} | {e.get('karar', '')} | {_cell(words)} | "
                   f"{_cell(' · '.join(other)) or '–'} |")
    return "\n".join(out) + "\n"
