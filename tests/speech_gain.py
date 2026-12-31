import io
import pathlib
import struct
import tempfile
import time
import unittest
import wave
from unittest.mock import patch, call
import homefeed

ROOT = pathlib.Path(__file__).resolve().parents[1]


def wave_bytes(samples, *, channels=1, width=2):
    output = io.BytesIO()
    with wave.open(output, "wb") as wav:
        wav.setparams((channels, width, 16000, 0, "NONE", "not compressed"))
        wav.writeframes(struct.pack("<" + ("h" if width == 2 else "B") * len(samples), *samples))
    return output.getvalue()


def read_samples(source):
    with wave.open(source, "rb") as wav:
        data = wav.readframes(wav.getnframes())
        return wav.getparams(), struct.unpack("<" + "h" * (len(data) // 2), data)


class SpeechGainTests(unittest.TestCase):
    def setUp(self):
        self.settings = homefeed.Settings(ROOT / "system/config.example")

    def amplify(self, samples, gain, channels=1):
        output = io.BytesIO()
        homefeed.amplify_speech_wav(io.BytesIO(wave_bytes(samples, channels=channels)),
                                   output, gain, time.monotonic() + 10)
        return read_samples(output)

    def test_gain_defaults_and_validation(self):
        self.assertEqual(self.settings.speech_gain_db, 0)
        self.assertFalse(self.settings.use_wave_playback)
        with tempfile.TemporaryDirectory() as tmp:
            config = pathlib.Path(tmp) / "config"
            for value in ("6", "-9.5", "30", "-30"):
                config.write_text(f"[mqtt]\n[speech]\nspeech_gain_db = {value}\n")
                settings = homefeed.Settings(config)
                self.assertEqual(settings.speech_gain_db, float(value))
                self.assertTrue(settings.use_wave_playback)
            for value in ("nan", "inf", "-31", "31", "loud"):
                config.write_text(f"[mqtt]\n[speech]\nspeech_gain_db = {value}\n")
                with self.assertRaises(ValueError):
                    homefeed.Settings(config)

    def test_six_db_and_stereo(self):
        params, result = self.amplify([1000, -1000, 0, 2000], 6, channels=2)
        self.assertEqual(params.nchannels, 2)
        self.assertEqual(params.framerate, 16000)
        self.assertEqual(params.nframes, 2)
        self.assertEqual(result, (1995, -1995, 0, 3991))

    def test_peak_limiter_preserves_dynamics(self):
        _, result = self.amplify([20000, -20000, 10000, 0], 18)
        self.assertEqual(result, (32767, -32767, 16384, 0))

    def test_attenuation_and_silence(self):
        self.assertEqual(self.amplify([1000, -1000, 0], -6)[1], (501, -501, 0))
        self.assertEqual(self.amplify([0, 0], 30)[1], (0, 0))

    def test_multiple_chunks(self):
        samples = [1000, -1000] * 20000
        self.assertEqual(self.amplify(samples, 6)[1], (1995, -1995) * 20000)

    def test_invalid_or_truncated_wav(self):
        for data in (wave_bytes([0, 1], width=1), wave_bytes([]), wave_bytes([1, 2])[:-2]):
            with self.subTest(data=data), self.assertRaises(wave.Error):
                homefeed.amplify_speech_wav(io.BytesIO(data), io.BytesIO(), 6, time.monotonic() + 10)

    def test_deadline(self):
        with self.assertRaises(TimeoutError):
            homefeed.amplify_speech_wav(io.BytesIO(wave_bytes([100])), io.BytesIO(), 6, 0)

    def test_gain_applies_only_to_speech_with_default_or_explicit_pcm(self):
        self.settings.speech_gain_db = 6
        self.settings.prefix_wav = "/tmp/chime.wav"
        for device in ("", "plughw:CARD=USB,DEV=0"):
            with self.subTest(device=device):
                self.settings.audio_device = device
                seen = []
                def run(argv, **kwargs):
                    seen.append(argv)
                    if argv == self.settings.wave_command:
                        self.assertEqual(kwargs["input"], b"Hei\n")
                        kwargs["stdout"].write(wave_bytes([1000, -1000]))
                    elif argv[-1] == self.settings.prefix_wav:
                        self.assertEqual(argv, ["aplay", "-q", "-D",
                                                device or "default", "/tmp/chime.wav"])
                    else:
                        self.assertEqual(argv, ["aplay", "-q", "-D", device or "default"])
                        self.assertEqual(read_samples(kwargs["stdin"])[1], (1995, -1995))
                with patch.object(homefeed.subprocess, "run", side_effect=run):
                    self.assertTrue(homefeed.speak("Hei", self.settings))
                    self.assertEqual(len(seen), 3)

    def test_gain_requires_wave_command_and_aplay(self):
        self.settings.speech_gain_db = 6
        with patch.object(homefeed.shutil, "which", return_value="/usr/bin/test") as which:
            self.settings.check_speech()
            self.assertEqual(which.call_args_list, [call("text2wave"), call("aplay")])

    def test_bad_wave_does_not_play(self):
        self.settings.speech_gain_db = 6
        with patch.object(homefeed.subprocess, "run",
                          side_effect=lambda argv, **kw: kw["stdout"].write(wave_bytes([1], width=1))) as run:
            self.assertFalse(homefeed.speak("Hei", self.settings))
            self.assertEqual(run.call_count, 1)
