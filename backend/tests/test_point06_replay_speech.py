from app.services.voice_tts import prepare_tts_text


def test_temperature_without_unit():
    text = prepare_tts_text("السخونية وصلت لـ39")
    assert "تِسْعَة وَتَلاتِين" in text
    assert prepare_tts_text(text) == text


def test_decimal_and_unrelated_values_preserved():
    assert "39.5" in prepare_tts_text("السخونية وصلت لـ39.5")
    assert "39-40" in prepare_tts_text("السخونية وصلت لـ39-40")
    assert "39" in prepare_tts_text("جرعة 39 mg")


def test_common_spoken_words():
    assert prepare_tts_text("بقالها") == "بَقالْها"
    assert prepare_tts_text("بتتنفس") == "بِتِتْنَفِّس"
    assert prepare_tts_text("زي ما قلت لحضرتك") == "زَيّ ما قُلْت لِحَضْرَتَك"
