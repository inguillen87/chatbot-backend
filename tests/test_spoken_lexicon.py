from services.spoken_lexicon import spoken_text


def test_local_words_are_read_as_people_say_them():
    text = spoken_text('🪪 El CUD se tramita en la UATID de Tolhuin.')
    assert text == 'El Cud se tramita en la Uatid de Tolhuín.'


def test_only_whole_words_change():
    assert spoken_text('CUDA y UATIDES, tolhuinense') == 'CUDA y UATIDES, tolhuinense'
    assert spoken_text('CUD-1') == 'CUD-1'
