import pytest

from app.services.voice_tts import MODEL, prepare_tts_text


def test_preferred_model():
    assert MODEL == "eleven_v4_turbo"


@pytest.mark.parametrize("original, expected", [
    ("٣٩ درجة", "تِسْعَة وَتَلاتِين دَرَجَة"),
    ("١٢ ساعة", "اِتْناشَر ساعَة"),
    ("٢٤ ساعة", "أَرْبَعَة وَعِشْرِين ساعَة"),
    ("٣ أيام", "تَلات أَيّام"),
    ("أعلى حرارة قستها كانت ٣٩ درجة، والسخونية بقالها ٣ أيام. من حوالي ١٢ ساعة نفسها بقى أسرع.", "أَعْلَى حَرَارَة قِسْتَها كانِت تِسْعَة وَتَلاتِين دَرَجَة، وَالسُّخُونِيَّة بَقالْها تَلات أَيّام. مِن حَوالِي اِتْناشَر ساعَة نَفَسْها بَقَى أَسْرَع."),
    ("39.5 درجة", "39.5 درجة"),
    ("١٢ mg", "١٢ mg"),
    ("-12 درجة", "-12 درجة"),
    ("120 دقيقة", "120 دقيقة"),
    ("2 ساعة", "2 ساعة"),
    ("عندها كحة", "عندها كُحَّة"),
    ("No fever, SpO2 98%", "No fever, SpO2 98%"),
])
def test_speech_c(original, expected):
    assert prepare_tts_text(original) == expected
    assert prepare_tts_text(expected) == expected
