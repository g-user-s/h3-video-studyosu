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
    assert [(w, n, t) for w, n, t, _, _ in feedback.word_stats(rows)] == [("bir", 1, 2), ("boş", 1, 4)]
    text = feedback.report(rows)
    assert "2 video izlendi · 1 kusursuz · 1 kez yeniden üretildi · 1 video izlenemedi" in text
    assert "| boş | 1 / 4 | bos | – |" in text and "| b.mp4 ⭐ | kabul edildi | – | – |" in text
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
        assert "| boş |" in ui.show_feedback()[0]
        ui, _ = _ui(monkeypatch, tmp_path, [GOOD])
        monkeypatch.setattr(ui.feedback, "save", lambda *a, **k: 1 / 0)
        log = list(ui.generate(*args))[-1][0]
        assert "Geri bildirim kaydedilemedi" in log and "Tamamlandı" in log
    finally:
        ui._state["drive_dir"] = None


def test_marks_separate_false_alarms_and_survive_resave(tmp_path):
    out, drive = str(tmp_path / "out"), str(tmp_path / "drive")
    os.makedirs(drive)
    silent = feedback.entry("s.mp4", "2026-12-25", "H3", 1, 1, PROMPT, res(), feedback.REGENERATED)
    feedback.save([make("a.mp4", BAD, feedback.REGENERATED), make("b.mp4", GOOD, feedback.ACCEPTED), silent], out)
    assert [v for _, v in feedback.markable(feedback.load(out))] == ["b.mp4", "a.mp4", "s.mp4"]

    feedback.mark("a.mp4", ["1"], feedback.FALSE_ALARM, out)
    rows = feedback.load(out)
    assert [(w, n, t, al) for w, n, t, _, al in feedback.word_stats(rows)] == [("bir", 1, 2, 0), ("boş", 0, 4, 1)]
    assert not feedback.needless(rows[1])                      # 'bir' hâlâ işaretsiz
    feedback.mark("a.mp4", ["0"], feedback.FALSE_ALARM, out)
    feedback.mark("s.mp4", [feedback.SILENT], feedback.REAL, out)
    feedback.save([make("a.mp4", BAD, feedback.REGENERATED, chosen=True)], out)     # üretim aynı kaydı yeniden yazar
    rows = feedback.load(out)
    text = feedback.report(rows)
    assert "3 farkın 2 tanesinde Gemini yanlış duymuş, 1 tanesi gerçek hata" in text and "yeniden üretim: 1." in text
    assert "(gereksiz yeniden üretim)" in text and [label[0] for label, _ in feedback.markable(rows)] == ["b", "✔", "✔"]

    feedback.mark("a.mp4", ["0", "1"], None, out)
    assert not feedback.needless(next(e for e in feedback.load(out) if e["video"] == "a.mp4"))


def test_other_high_defect_means_regeneration_was_needed():
    e = make("a.mp4", BAD, feedback.REGENERATED)
    e["yanlis_kelimeler"] = [{**w, "isaret": feedback.FALSE_ALARM} for w in e["yanlis_kelimeler"]]
    assert feedback.needless(e)
    e["kusurlar"].append({"start_s": 0, "end_s": 1, "severity": "high", "category": "anatomy", "description": "Extra hand"})
    assert not feedback.needless(e)


def test_marking_from_the_interface(monkeypatch, tmp_path):
    ui, _ = _ui(monkeypatch, tmp_path, [GOOD])
    drive = tmp_path / "drive"
    monkeypatch.setitem(ui._state, "drive_dir", str(drive))
    ui._save_feedback([make("a.mp4", BAD, feedback.REGENERATED)], print)
    _, video, words = ui.show_feedback()
    assert video["value"] == "a.mp4" and words["value"] == ["0", "1"] and "boş → bos (1 sn)" in words["choices"][1][0]
    text, video, words = ui.mark_feedback("a.mp4", ["1"], feedback.FALSE_ALARM)
    assert words["value"] == ["0"] and "[Gemini yanlış duymuş]" in words["choices"][1][0] and "İşaretleriniz" in text
    assert feedback.FALSE_ALARM in (drive / feedback.LOG_NAME).read_text("utf-8")
    assert "seçin" in ui.mark_feedback("a.mp4", [], feedback.REAL)[0]
    assert "kaydedilemedi" in ui.mark_feedback("yok.mp4", ["0"], feedback.REAL)[0]


def test_unwanted_speech_can_be_marked(tmp_path):
    r = res(seg("Kim o?", 2.5, "adam"), seg("Gel buraya", 4), prompt="replik yok")
    e = feedback.entry("a.mp4", "2026-12-26", "H3", 1, 1, "replik yok", r, feedback.REGENERATED)
    assert feedback.items(e) == [("(fazladan) → Kim o? (2,5 sn)", "0"), ("(fazladan) → Gel buraya (4 sn)", "1")]
    feedback.save([e], str(tmp_path))
    feedback.mark("a.mp4", ["0", "1"], feedback.FALSE_ALARM, str(tmp_path))
    rows = feedback.load(str(tmp_path))
    assert feedback.needless(rows[0]) and feedback.word_stats(rows) == []


def test_missed_error_can_be_added_and_removed(tmp_path):
    """26.12.2026: seed1022'de "bos" söylendi, Gemini "boş" yazdı ve videoyu temiz saydı."""
    out = str(tmp_path)
    feedback.save([make("b.mp4", GOOD, feedback.ACCEPTED)], out)
    feedback.add_missed("b.mp4", "boş", "bos", out)
    feedback.save([make("b.mp4", GOOD, feedback.ACCEPTED, chosen=True)], out)      # üretimin yeniden yazması silmez
    rows = feedback.load(out)
    assert rows[0]["secildi"] and "_isaret" not in rows[0] and feedback.items(rows[0]) == [("boş → bos  [Gemini kaçırdı]", "0")]
    text = feedback.report(rows)
    assert "1 videoda 1 hata" in text and "· 0 kusursuz ·" in text and "| boş | 1 / 2 | bos | – |" in text
    assert "İşaretleriniz" not in text
    feedback.mark("b.mp4", ["0"], None, out)
    assert feedback.load(out)[0]["yanlis_kelimeler"] == []


def test_dropped_r_in_bir_is_natural_speech():
    lines = ["Dede, bir numaralı koltuk boş mu?"]
    assert review.word_diff(lines, [seg("Dede bi numaralı koltuk boş mu")]) == []
    assert review.diff_text(review.word_diff(lines, [seg("Dede bi numaralı koltuk bos mu")])) == "boş → bos"
    assert review.diff_text(review.word_diff(["İki kişi"], [seg("bi kişi")])) == "İki → bi"


def test_adding_missed_error_from_the_interface(monkeypatch, tmp_path):
    ui, _ = _ui(monkeypatch, tmp_path, [GOOD])
    monkeypatch.setitem(ui._state, "drive_dir", None)
    ui._save_feedback([make("b.mp4", GOOD, feedback.ACCEPTED)], print)
    text, _, words, exp, _ = ui.add_missed_feedback("b.mp4", "boş", "bos")
    assert "kaçırdığı" in text and "Gemini kaçırdı" in words["choices"][0][0] and exp["value"] == ""
    assert "yazın" in ui.add_missed_feedback("b.mp4", " ", "")[0]


V1 = ["Paşa kalktı, aniden vali beyden kâğıt istedi.", "Çığ düşünce öğretmen doğru yolu gösterdi."]
V2 = ["Şu köşedeki yaşlı kuşçu üç şişe şıra sattı.", "Kılıç ustası ılık rüzgârda kır atını arıyor."]


def heard(lines, *texts):
    return review.diff_text(review.word_diff(lines, [seg(t) for t in texts]))


def test_real_listening_results_of_26_december():
    """Gerçek kör dinleme çıktıları: gerçek hatalar kalır, doğal söyleyiş ve yazım farkı alarm vermez."""
    assert heard(V1, "Paşa kalktı. Aniden vali beyden kaat istedi.", "Çı dününce öretmen doru yolu gösterdi.") == "kâğıt → kaat, düşünce → dününce"
    assert heard(V2, "Şu köşedeki yaşlı kuşçu 3 şişe şıra sattı.", "Kılıç ustası ılık rüzgarda kıratını arıyor.") == ""
    assert heard(V2, "Şu köşedeki yaşlı kuşçu üç şişe şıraa sattı.", "Kılıç ustası ılık rüzgarda kıratını arıyo.") == ""


def test_natural_speech_does_not_hide_real_errors():
    for said, wrong in (("Paşa", "Pasa"), ("yaşlı", "yaslı"), ("ılık", "ilik"), ("Çığ", "Cığ"), ("kâğıt", "kagıt"),
                        ("saat", "sat"), ("sat", "saat"), ("arıyor", "arıyorum"), ("üç", "4"), ("doru", "doğru")):
        assert heard([said], wrong) == f"{said} → {'dört' if wrong == '4' else wrong}"
    assert heard(["yüz yirmi beş lira"], "125 lira") == "" and heard(["iki yüz"], "200") == "" and heard(["sıfır"], "0") == ""
    assert heard(["üç şişe"], "") == "üç şişe → (söylenmedi)"
