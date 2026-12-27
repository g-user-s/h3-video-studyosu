"""İzleme geçmişi: her izlenen video adayı için ne beklendi, ne duyuldu, hangi kelimeler farklıydı, karar ne oldu.

- `geri_bildirim.jsonl`      : makine okur, satır başına bir video adayı
- `geri_bildirim_raporu.md`  : insan okur, tüm oturumların özeti (en çok sorun çıkaran kelimeler, kusur türleri...)

Gemini de yanlış duyabilir: kullanıcı her yanlış kelimeyi 'yanlış alarm' ya da 'gerçek hata' diye işaretleyebilir (`mark`).

Colab her oturumda diski sıfırlar; bu yüzden yazmadan önce Drive'daki geçmiş okunup birleştirilir, üstüne yazılmaz.
"""

import json
import os
import threading
from collections import Counter

from . import review

LOG_NAME = "geri_bildirim.jsonl"
REPORT_NAME = "geri_bildirim_raporu.md"
REGENERATED, ACCEPTED, GAVE_UP, UNWATCHED = "yeniden üretildi", "kabul edildi", "kusurlu kaldı", "izlenemedi"

FALSE_ALARM, REAL = "yanlis_alarm", "gercek"
MARK_TR = {FALSE_ALARM: "Gemini yanlış duymuş", REAL: "gerçekten yanlış"}
USER = "kullanici"               # kullanıcının eklediği, Gemini'nin kaçırdığı fark (kaynak alanı)
SILENT = "sessiz"                # 'replik duyulmadı' kusurunun işaret anahtarı (kelimesi yoktur)
_write_lock = threading.RLock()  # üretim iş parçacığı kayıt yazarken arayüzden işaret gelebilir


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
            "secildi": bool(chosen), "izleyici": res.get("model", ""), "kor_dinleme": res.get("kor_dinleme"),
            "beklenen": review.dialogue_lines(prompt),
            "duyulan": res.get("transcript") or [],
            "yanlis_kelimeler": [w for d in res.get("defects") or [] for w in d.get("words") or []],
            "kusurlar": [{k: d[k] for k in ("start_s", "end_s", "severity", "category", "description")}
                         for d in res.get("defects") or []]}


def _write(path, text):
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        f.write(text)
    os.replace(tmp, path)


def _keep_marks(new, old):
    """Video yeniden kaydedilirken (ör. 'seçildi' bilgisi) kullanıcının koyduğu işaretler kaybolmasın."""
    words, before = new.get("yanlis_kelimeler") or [], (old or {}).get("yanlis_kelimeler") or []
    added = [b for b in before if b.get("kaynak") == USER]
    if added and not new.get("_isaret") and not any(w.get("kaynak") == USER for w in words):
        words = words + added
    if len(words) == len(before):
        words = [{**w, "isaret": b["isaret"]} if b.get("isaret") and "isaret" not in w else w for w, b in zip(words, before)]
    out = {k: v for k, v in {**new, "yanlis_kelimeler": words}.items() if k != "_isaret"}
    if (old or {}).get("sessiz_isaret") and "sessiz_isaret" not in new:
        out["sessiz_isaret"] = old["sessiz_isaret"]
    return out


def save(new, out_dir, drive_dir=None):
    """Kayıtları ekler (aynı video varsa yeniler), raporu yeniden yazar; iki dosyanın yolunu döner."""
    with _write_lock:
        os.makedirs(out_dir, exist_ok=True)
        merged = {e["video"]: e for e in load(out_dir, drive_dir)}
        merged.update({e["video"]: _keep_marks(e, merged.get(e["video"])) for e in new})
        rows = sorted(merged.values(), key=lambda e: (str(e.get("zaman", "")), e["video"]))
        paths = [os.path.join(out_dir, LOG_NAME), os.path.join(out_dir, REPORT_NAME)]
        _write(paths[0], "".join(json.dumps(e, ensure_ascii=False) + "\n" for e in rows))
        _write(paths[1], report(rows))
        return paths


def _silent(e):
    return any(d["description"].startswith("Replik duyulmadı") for d in e.get("kusurlar") or [])


def items(e):
    """Videonun işaretlenebilir farkları: [(etiket, anahtar)]."""
    def tag(m):
        return f"  [{MARK_TR[m]}]" if m in MARK_TR else ""
    def sec(w):
        return f"{w.get('saniye') or 0:.4g}".replace(".", ",")
    out = [(f"{review.diff_text([w])}  [Gemini kaçırdı]" if w.get("kaynak") == USER else
            f"{review.diff_text([w])} ({sec(w)} sn){tag(w.get('isaret'))}", str(i))
           for i, w in enumerate(e.get("yanlis_kelimeler") or [])]
    if _silent(e):
        out.append(("replik duyulmadı" + tag(e.get("sessiz_isaret")), SILENT))
    return out


def markable(rows):
    """İzlenen videolar, en yeni önce: [(etiket, video)]; ✔ bütün farkları işaretlenmiş demektir. Farkı olmayanlar da
    listededir: Gemini'nin kaçırdığı hata onlara eklenebilir."""
    out = []
    for e in reversed(rows):
        if e.get("karar") != UNWATCHED:
            marks = [w.get("isaret") for w in e.get("yanlis_kelimeler") or []] + ([e.get("sessiz_isaret")] if _silent(e) else [])
            out.append((("✔ " if marks and all(marks) else "") + e["video"], e["video"]))
    return out


def mark(video, keys, value, out_dir, drive_dir=None):
    """Seçilen farkları işaretler (value: FALSE_ALARM, REAL ya da işareti kaldırmak için None)."""
    with _write_lock:
        e = next((x for x in load(out_dir, drive_dir) if x["video"] == video), None)
        if e is None:
            raise ValueError("kayıt bulunamadı: " + str(video))
        words = []
        for i, w in enumerate(e.get("yanlis_kelimeler") or []):
            if str(i) not in keys:
                words.append(w)
            elif w.get("kaynak") != USER:
                words.append({**w, "isaret": value})
            elif value == REAL:
                words.append(w)         # kullanıcının eklediği fark: gerçek hatadır; başka işaret onu siler
        e = {**e, "yanlis_kelimeler": words, "_isaret": True}
        if SILENT in keys:
            e["sessiz_isaret"] = value
        return save([e], out_dir, drive_dir)


def add_missed(video, expected, heard, out_dir, drive_dir=None):
    """Kullanıcının duyduğu ama Gemini'nin kaçırdığı hatayı kaydeder (heard boş: kelime söylenmemiş)."""
    expected, heard = (expected or "").strip(), (heard or "").strip()
    if not expected and not heard:
        raise ValueError("beklenen ya da duyulan kelimeyi yazın")
    with _write_lock:
        e = next((x for x in load(out_dir, drive_dir) if x["video"] == video), None)
        if e is None:
            raise ValueError("kayıt bulunamadı: " + str(video))
        word = {"beklenen": expected, "duyulan": heard, "saniye": 0, "konusan": "", "isaret": REAL, "kaynak": USER}
        return save([{**e, "yanlis_kelimeler": (e.get("yanlis_kelimeler") or []) + [word], "_isaret": True}], out_dir, drive_dir)


def needless(e):
    """Yalnızca yanlış alarm yüzünden mi yeniden üretildi?"""
    marks = [w.get("isaret") for w in e.get("yanlis_kelimeler") or []] + ([e.get("sessiz_isaret")] if _silent(e) else [])
    other = any(d["severity"] == "high" and not d["description"].startswith("Replik ") for d in e.get("kusurlar") or [])
    return e.get("karar") == REGENERATED and bool(marks) and all(m == FALSE_ALARM for m in marks) and not other


def _cell(text):
    return str(text).replace("|", "/").replace("\n", " ").strip()


def word_stats(rows):
    """[(kelime, yanlış, toplam, Counter(duyulanlar), yanlış alarm)], en çok yanlış çıkan önce. 'Gemini yanlış duymuş'
    diye işaretlenenler yanlış sayılmaz, ayrı sayılır. toplam: transkripti olan adaylarda
    kelimenin kaç kez söylenmesi beklendiği. Yazım farkı (İ/i, kesme işareti) aynı kelime sayılır."""
    total, wrong, alarm, heard, shown = Counter(), Counter(), Counter(), {}, {}
    for e in rows:
        if e.get("duyulan"):
            for line in e.get("beklenen") or []:
                total.update(key for _, key in review.words(line))
        for w in e.get("yanlis_kelimeler") or []:
            for text, key in review.words(w.get("beklenen")):
                (alarm if w.get("isaret") == FALSE_ALARM else wrong)[key] += 1
                shown.setdefault(key, text)
                heard.setdefault(key, Counter())[w.get("duyulan") or "(söylenmedi)"] += 1
    return [(shown[k], wrong[k], max(wrong[k] + alarm[k], total[k]), heard[k], alarm[k])
            for k in sorted(shown, key=lambda k: (-wrong[k], -alarm[k], shown[k]))]


def report(rows, limit=20):
    """Markdown özet."""
    if not rows:
        return "Henüz izleme kaydı yok. Otomatik izleme açıkken bir video üretin."
    watched = [e for e in rows if e.get("karar") != UNWATCHED]
    clean = sum(1 for e in watched if not e.get("kusurlar") and not e.get("yanlis_kelimeler"))
    again = sum(1 for e in rows if e.get("karar") == REGENERATED)
    out = ["# İzleme geri bildirimi", "",
           f"{len(watched)} video izlendi · {clean} kusursuz · {again} kez yeniden üretildi"
           + (f" · {len(rows) - len(watched)} video izlenemedi" if len(rows) > len(watched) else ""), "",
           "“Duyulan”, Gemini'nin duyduğudur; emin olmak için videoyu kendiniz de dinleyin.", ""]
    marks = [m for e in rows for m in [w.get("isaret") for w in e.get("yanlis_kelimeler") or [] if w.get("kaynak") != USER]
             + [e.get("sessiz_isaret")] if m]
    missed = [e["video"] for e in rows for w in e.get("yanlis_kelimeler") or [] if w.get("kaynak") == USER]
    if missed:
        out += [f"**Gemini'nin kaçırdığı:** {len(set(missed))} videoda {len(missed)} hata.", ""]
    if marks:
        wasted = sum(needless(e) for e in rows)
        out += [f"**İşaretleriniz:** {len(marks)} farkın {marks.count(FALSE_ALARM)} tanesinde Gemini yanlış duymuş, "
                f"{marks.count(REAL)} tanesi gerçek hata. Yalnızca yanlış alarm yüzünden yapılan yeniden üretim: {wasted}.", ""]
    stats = word_stats(rows)
    if stats:
        out += ["## En çok yanlış çıkan kelimeler", "", "| Kelime | Yanlış / toplam | Duyulan | Yanlış alarm |", "|---|---|---|---|"]
        out += [f"| {_cell(w)} | {n} / {t} | " + _cell(", ".join(f"{h} ({c})" if c > 1 else h for h, c in hs.most_common(4))) + f" | {al or '–'} |"
                for w, n, t, hs, al in stats[:limit]] + [""]
    kinds = Counter((d.get("category") or "diğer", d.get("severity")) for e in rows for d in e.get("kusurlar") or [])
    if kinds:
        names = sorted({k for k, _ in kinds}, key=lambda k: (-sum(kinds[k, s] for s in review.SEVERITIES), k))
        out += ["## Kusur türleri", "", "| Tür | Yüksek | Orta | Düşük |", "|---|---|---|---|"]
        out += [f"| {_cell(k)} | " + " | ".join(str(kinds[k, s]) for s in review.SEVERITIES) + " |" for k in names[:limit]] + [""]
    out += [f"## Son videolar (en yeni {min(limit, len(rows))})", "", "| Video | Karar | Yanlış kelimeler | Diğer kusurlar |", "|---|---|---|---|"]
    for e in list(reversed(rows))[:limit]:
        other = [d["description"] for d in e.get("kusurlar") or [] if not d["description"].startswith("Replik ")]
        words = review.diff_text(e.get("yanlis_kelimeler") or []) or ("replik duyulmadı" if _silent(e) else "–")
        words += " (gereksiz yeniden üretim)" if needless(e) else ""
        out.append(f"| {_cell(e['video'])}{' ⭐' if e.get('secildi') else ''} | {e.get('karar', '')} | {_cell(words)} | "
                   f"{_cell(' · '.join(other)) or '–'} |")
    return "\n".join(out) + "\n"
