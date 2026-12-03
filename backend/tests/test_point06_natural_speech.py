import pytest

from app.services.voice_tts import prepare_tts_text


@pytest.mark.parametrize("source,expected", [
    ("حرارتها ٣٩ درجة", "حرارتها تِسْعَة وَتَلاتِين دَرَجَة"),
    ("من 12 ساعة", "من اِتْناشَر ساعَة"),
    ("آخر ٢٤ ساعة", "آخر أَرْبَعَة وَعِشْرِين ساعَة"),
    ("من 3 أيام", "من تَلات أَيّام"),
    ("٣ حفاضات", "تَلات حَفّاضات"),
    ("حرارتها 39.5 درجة", "حرارتها 39.5 درجة"),
    ("جرعة 12 mg", "جرعة 12 mg"),
    ("من 120 دقيقة", "من 120 دقيقة"),
    ("من 2 ساعة", "من 2 ساعة"),
    ("-12 درجة", "-12 درجة"),
    ("عندها كحة", "عندها كُحَّة"),
])
def test_natural_speech(source, expected):
    assert prepare_tts_text(source) == expected
