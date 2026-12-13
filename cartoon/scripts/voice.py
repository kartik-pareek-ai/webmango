"""
voice.py - a free narration voice for script.txt with edge-tts (Microsoft's online read-aloud voices, no account).

Used only when voice/ holds no audio file: the check step then writes voice/free-voice.mp3 and says so.
film.json may set "voice" (an edge-tts voice name) and "voice_rate" (for example "-5%").
"""
import os, re, asyncio

from base import Stop, say, offline

VOICES = {'en': 'en-US-AndrewNeural', 'ur': 'ur-PK-AsadNeural', 'hi': 'hi-IN-MadhurNeural'}
RATE = '-4%'          # a touch slower than the default reads like a narrator


def language_of(text):
    if re.search(r'[\u0600-\u06FF]', text):
        return 'ur'
    if re.search(r'[\u0900-\u097F]', text):
        return 'hi'
    return 'en'


def make_voice(lines, out_mp3, voice=None, rate=None):
    if offline():
        raise Stop('No voice file in voice/, and the free voice needs the internet (offline mode is on).')
    try:
        import edge_tts
    except ImportError:
        raise Stop('No voice file in voice/, and the free voice (edge-tts) is not installed. Run start again, or put '
                   'your own narration (mp3/wav/m4a) in voice/.')
    text = '\n'.join(l.strip() for l in lines if l.strip())
    voice = voice or VOICES[language_of(text)]
    rate = rate or RATE

    async def run():
        await edge_tts.Communicate(text, voice, rate=rate).save(out_mp3)
    try:
        asyncio.run(run())
    except Exception as e:
        if os.path.isfile(out_mp3):
            os.remove(out_mp3)
        raise Stop('The free voice could not be made (%s). Check the internet, or put your own narration in voice/.'
                   % str(e)[:160])
    if not os.path.isfile(out_mp3) or os.path.getsize(out_mp3) < 2000:
        raise Stop('The free voice came back empty. Put your own narration (mp3/wav/m4a) in voice/.')
    say('free voice made: %s (%s, rate %s)' % (os.path.basename(out_mp3), voice, rate))
    return out_mp3
