"""İzleme geri bildirimi: yanlış kelimelerin bulunması, oturumlar arası kayıt, rapor ve üretim döngüsü."""

import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from h3app import feedback, review  # noqa: E402
from tests.test_review import _ui  # noqa: E402

PROMPT = "<d>[Turkish] Dede, bir numaralı koltuk boş mu?</d> <d>[Turkish] Boş kızım, buyur otur.</d>"


def seg(text, start=0, who=""):
    return {"start_s": start, "end_s": start + 1, "speaker": who, "text": text}


def res(*segs, prompt=PROMPT):
    r = review.normalize({"defects": [], "transcript": list(segs)})
    r["defects"] = review.compare_transcript(prompt, r["transcript"])
    r["model"] = "g"
    return r


BAD = res(seg("Dede, ismin numaralı koltuk bos mu?", 1, "kadın"), seg("Boş kızım buyur otur", 6, "dede"))
GOOD = res(seg("Dede bir numaralı koltuk boş mu", 1), seg("Boş kızım buyur otur", 6))


def test_word_diff_names_each_wrong_word_with_time_and_speaker():
    diff = BAD["defects"][0]["words"]
    assert [(d["beklenen"], d["duyulan"]) for d in diff] == [("bir", "ismin"), ("boş", "bos")]
    assert all(d["saniye"] == 1 and d["konusan"] == "kadın" for d in diff)
    assert "bir → ismin, boş → bos" in review.summary(BAD) and review.summary(BAD).count("Duyulan: ") == 1
    assert GOOD["defects"] == []
    lines = review.dialogue_lines(PROMPT)
    d = review.word_diff(lines, [seg("Dede bir numaralı koltuk boş mu"), seg("Boş buyur otur hadi", 6)])
    assert review.diff_text(d) == "kızım → (söylenmedi), (fazladan) → hadi" and d[1]["saniye"] == 6
    assert review.word_diff(["Vâli Paşa'nın İSTERİM"], [seg("vali paşanın isterim")]) == []


def make(video, result, decision, when="2026-12-26 10:00:00", **kw):
    return feedback.entry(video, when, "H3", 22, 1, PROMPT, result, decision, **kw)


def test_history_survives_new_sessions_and_bad_lines(tmp_path):
    s1, s2, drive = (str(tmp_path / x) for x in ("s1", "s2", "drive"))
    os.makedirs(drive)
    paths = feedback.save([make("a.mp4", BAD, feedback.REGENERATED)], s1)
    with open(paths[0], encoding="utf-8") as f:
        old = f.read()
    with open(os.path.join(drive, feedback.LOG_NAME), "w", encoding="utf-8") as f:
        f.write(old + "bozuk satır\n{\"x\": 1}\n")
    # Yeni oturum: yerel klasör boş, Drive'daki geçmiş korunur; aynı video yeniden yazılınca çoğalmaz
    feedback.save([make("b.mp4", GOOD, feedback.ACCEPTED, "2026-12-27 10:00:00")], s2, drive)
    paths = feedback.save([make("b.mp4", GOOD, feedback.ACCEPTED, "2026-12-27 10:00:00", chosen=True)], s2, drive)
    with open(paths[0], encoding="utf-8") as f:
        rows = [json.loads(x) for x in f]
    assert [e["video"] for e in rows] == ["a.mp4", "b.mp4"] and rows[1]["secildi"]


def test_report_counts_words_across_videos():
    rows = [make("a.mp4", BAD, feedback.REGENERATED), make("b.mp4", GOOD, feedback.ACCEPTED, chosen=True),
            make("c.mp4", None, feedback.UNWATCHED)]
    assert [(w, n, t) for w, n, t, _ in feedback.word_stats(rows)] == [("bir", 1, 2), ("boş", 1, 4)]
    text = feedback.report(rows)
    assert "2 video izlendi · 1 kusursuz · 1 kez yeniden üretildi · 1 video izlenemedi" in text
    assert "| boş | 1 / 4 | bos |" in text and "| b.mp4 ⭐ | kabul edildi | – | – |" in text
    assert "| a.mp4 | yeniden üretildi | bir → ismin, boş → bos | – |" in text
    silent = make("d.mp4", res(), feedback.GAVE_UP)
    assert "replik duyulmadı" in feedback.report([silent]) and "Henüz" in feedback.report([])


def test_generation_records_every_candidate_and_never_stops_on_write_error(monkeypatch, tmp_path):
    from h3app import prompt_writer
    args = (prompt_writer.EXAMPLE_OUTPUT, ["pika"], "16:9 yatay · 1344×768", 5, 22, "f", "", None, "real", [], {}, None, True, 2, "k")
    ui, _ = _ui(monkeypatch, tmp_path, [BAD, GOOD])
    drive = tmp_path / "drive"
    ui._state["drive_dir"] = str(drive)
    try:
        log, _l, _r, files, _s = list(ui.generate(*args))[-1]
        assert "Yanlış kelimeler: bir → ismin, boş → bos" in log
        rows = feedback.load(str(tmp_path / "out"))
        assert [(e["seed"], e["karar"], e["secildi"]) for e in rows] == [
            (22, feedback.REGENERATED, False), (1022, feedback.ACCEPTED, True)]
        assert (drive / feedback.LOG_NAME).read_text("utf-8").count("\n") == 2 and (drive / feedback.REPORT_NAME).exists()
        assert sum(f.endswith(feedback.REPORT_NAME) for f in files) == 1
        assert "| boş |" in ui.show_feedback()
        ui, _ = _ui(monkeypatch, tmp_path, [GOOD])
        monkeypatch.setattr(ui.feedback, "save", lambda *a, **k: 1 / 0)
        log = list(ui.generate(*args))[-1][0]
        assert "Geri bildirim kaydedilemedi" in log and "Tamamlandı" in log
    finally:
        ui._state["drive_dir"] = None
