from datetime import date, datetime
import configparser
import io
import wave
import homefeed
import pathlib
import tempfile
import sys
import os
from types import SimpleNamespace
import unittest
from unittest.mock import patch, call, Mock

ROOT = pathlib.Path(__file__).resolve().parents[1]


class HomefeedTests(unittest.TestCase):
    def setUp(self):
        self.settings = homefeed.Settings(ROOT / "system/config.example")

    def test_default_config_path(self):
        with patch.dict(homefeed.os.environ, {"XDG_CONFIG_HOME": "/tmp/custom-config"}):
            self.assertEqual(homefeed.config_path(), pathlib.Path("/tmp/custom-config/homefeed/config"))

    def test_settings(self):
        self.assertEqual(self.settings.port, 8886)
        self.assertEqual(self.settings.transport, "websockets")
        self.assertEqual(self.settings.websocket_path, "/mqtt")
        self.assertEqual(self.settings.topics, ["home/feed"])
        self.assertEqual(self.settings.cert, str(ROOT / "system/client.crt"))
        self.assertTrue(self.settings.ignore_retained)

    def test_plain_utf8(self):
        self.assertEqual(homefeed.message_text("  Hyvää\n yötä!  ".encode(), self.settings),
                         "Hyvää yötä!")

    def test_invalid_utf8(self):
        with self.assertRaises(UnicodeError):
            homefeed.message_text(b"\xff", self.settings)

    def test_json(self):
        self.settings.json_field = "message"
        self.assertEqual(homefeed.message_text('{"message":"Yö"}'.encode(), self.settings), "Yö")
        for payload in [b"{}", b"[]", b'{"message": 123}']:
            with self.assertRaises(ValueError):
                homefeed.message_text(payload, self.settings)

    def test_limits(self):
        self.settings.max_chars = 3
        with self.assertRaises(ValueError):
            homefeed.message_text(b"long", self.settings)
        with self.assertRaises(ValueError):
            homefeed.message_text(b"a" * 65537, self.settings)

    def test_speech_bytes_and_no_shell(self):
        text = 'Ääkköset "$(whoami)"'
        with patch.object(homefeed.subprocess, "run") as process:
            self.assertTrue(homefeed.speak(text, self.settings))
            args, kwargs = process.call_args
            self.assertEqual(args[0], ["festival", "--tts", "--language", "finnish"])
            self.assertEqual(kwargs["input"], ("ATTENTION: " + text).encode("latin-1") + b"\n")
            self.assertFalse(kwargs.get("shell", False))

    def test_custom_prefix(self):
        self.settings.prefix = "Huomio!"
        with patch.object(homefeed.subprocess, "run") as process:
            self.assertTrue(homefeed.speak("Hyvää yötä", self.settings))
            self.assertEqual(process.call_args.kwargs["input"], "Huomio! Hyvää yötä\n".encode("latin-1"))

    def test_blank_prefix(self):
        self.settings.prefix = ""
        with patch.object(homefeed.subprocess, "run") as process:
            self.assertTrue(homefeed.speak("Hei", self.settings))
            self.assertEqual(process.call_args.kwargs["input"], b"Hei\n")

    def test_missing_prefix_defaults(self):
        with tempfile.TemporaryDirectory() as temp:
            path = pathlib.Path(temp) / "config"
            path.write_text("[mqtt]\n[speech]\n")
            self.assertEqual(homefeed.Settings(path).prefix, "ATTENTION:")

    def test_prefix_from_config(self):
        for value in ("Huomio!", ""):
            with tempfile.TemporaryDirectory() as temp:
                path = pathlib.Path(temp) / "config"
                path.write_text(f"[mqtt]\n[speech]\nprefix = {value}\n")
                self.assertEqual(homefeed.Settings(path).prefix, value)

    def test_buffered_prefix_only_once(self):
        player = homefeed.SpeechPlayer(self.settings)
        with patch.object(homefeed.subprocess, "run") as process:
            for text, buffered in [("live one", False), ("live two", False),
                                   ("night one", True), ("night two", True),
                                   ("night three", True), ("live three", False),
                                   ("new batch", True)]:
                self.assertTrue(player.play(text, buffered))
            self.assertEqual([call.kwargs["input"] for call in process.call_args_list],
                             [b"ATTENTION: live one\n", b"ATTENTION: live two\n",
                              b"ATTENTION: night one\n", b"night two\n",
                              b"night three\n", b"ATTENTION: live three\n",
                              b"ATTENTION: new batch\n"])

    def test_batch_retry_and_reset(self):
        player = homefeed.SpeechPlayer(self.settings)
        with patch.object(homefeed, "speak",
                          side_effect=[False, True, False, True, True]) as speech:
            self.assertFalse(player.play("first", True))
            self.assertTrue(player.play("first", True))
            self.assertFalse(player.play("second", True))
            self.assertTrue(player.play("second", True))
            player.reset_batch()
            self.assertTrue(player.play("new batch", True))
            self.assertEqual([call.kwargs["include_prefix"] for call in speech.call_args_list],
                             [True, True, False, False, True])

    def test_audio_device_from_config(self):
        with tempfile.TemporaryDirectory() as temp:
            path = pathlib.Path(temp) / "config"
            path.write_text("[mqtt]\n[speech]\naudio_device = plughw:CARD=USB,DEV=0\n")
            settings = homefeed.Settings(path)
            self.assertEqual(settings.audio_device, "plughw:CARD=USB,DEV=0")
            self.assertEqual(settings.wave_command,
                             ["text2wave", "-eval", "(language_finnish)", "-otype", "riff"])

    @staticmethod
    def wave_bytes(frames=b"\x01\x00" * 100):
        wavfile = io.BytesIO()
        with wave.open(wavfile, "wb") as writer:
            writer.setparams((1, 2, 16000, 0, "NONE", "not compressed"))
            writer.writeframes(frames)
        return wavfile.getvalue()

    def test_selected_device_playback(self):
        self.settings.audio_device = "plughw:CARD=USB,DEV=0"
        waveform = self.wave_bytes()
        files = []
        def run(argv, **kwargs):
            if argv[0] == "text2wave":
                self.assertEqual(argv, self.settings.wave_command)
                self.assertEqual(kwargs["input"], "ATTENTION: Hyvää huomenta\n".encode("latin-1"))
                output = kwargs["stdout"]
                self.assertTrue(output.seekable())
                files.append(output)
                output.write(waveform)
            else:
                self.assertEqual(argv, ["aplay", "-q", "-D", self.settings.audio_device])
                self.assertIs(kwargs["stdin"], files[0])
                # Verify the inherited OS descriptor itself was rewound.
                self.assertEqual(os.read(kwargs["stdin"].fileno(), len(waveform)), waveform)
                self.assertGreater(kwargs["timeout"], 0)
            self.assertFalse(kwargs.get("shell", False))
        with patch.object(homefeed.subprocess, "run", side_effect=run) as process:
            self.assertTrue(homefeed.speak("Hyvää huomenta", self.settings))
            self.assertEqual(process.call_count, 2)
        self.assertTrue(files[0].closed)

    def test_invalid_or_empty_wave_not_played(self):
        self.settings.audio_device = "default"
        for waveform in (b"not a wave", self.wave_bytes(b""), self.wave_bytes()[:44]):
            with self.subTest(waveform=waveform[:12]):
                def synth(argv, **kwargs):
                    kwargs["stdout"].write(waveform)
                with patch.object(homefeed.subprocess, "run", side_effect=synth) as process:
                    self.assertFalse(homefeed.speak("Hei", self.settings))
                    self.assertEqual(process.call_count, 1)

    def test_aplay_failure(self):
        self.settings.audio_device = "default"
        def run(argv, **kwargs):
            if argv[0] == "text2wave":
                kwargs["stdout"].write(self.wave_bytes())
            else:
                raise OSError("test")
        with patch.object(homefeed.subprocess, "run", side_effect=run):
            self.assertFalse(homefeed.speak("Hei", self.settings))

    def test_subprocess_can_seek_back_and_rewrite_wav_header(self):
        # Reproduce text2wave's provisional header, audio write and seek-back
        # using a real subprocess. This fails with subprocess.PIPE.
        self.settings.audio_device = "plughw:CARD=USB,DEV=0"
        waveform = self.wave_bytes()
        provisional = self.wave_bytes(b"")
        code = ("import os, sys; "
                "assert sys.stdin.buffer.read() == b'ATTENTION: Halojata halloo\\n'; "
                f"os.write(1, {provisional!r}); "
                f"os.write(1, {waveform[44:]!r}); "
                "os.lseek(1, 0, 0); "
                f"os.write(1, {waveform[:44]!r})")
        self.settings.wave_command = [sys.executable, "-c", code]
        real_run = homefeed.subprocess.run
        def run(argv, **kwargs):
            if argv[0] == sys.executable:
                return real_run(argv, **kwargs)
            self.assertEqual(argv, ["aplay", "-q", "-D", self.settings.audio_device])
            self.assertEqual(os.read(kwargs["stdin"].fileno(), len(waveform)), waveform)
        with patch.object(homefeed.subprocess, "run", side_effect=run) as process:
            self.assertTrue(homefeed.speak("Halojata halloo", self.settings))
            self.assertEqual(process.call_count, 2)

    def test_audio_device_executable_check(self):
        self.settings.audio_device = "default"
        with patch.object(homefeed.shutil, "which", side_effect=lambda name: "/usr/bin/text2wave" if name == "text2wave" else None):
            with self.assertRaisesRegex(ValueError, "aplay"):
                self.settings.check_speech()
        with patch.object(homefeed.shutil, "which", return_value="/usr/bin/test") as which:
            self.settings.check_speech()
            self.assertEqual(which.call_args_list, [call("text2wave"), call("aplay")])

    def test_startup_greeting_default(self):
        with patch.object(homefeed.subprocess, "run") as process:
            homefeed.greet_on_startup(self.settings, datetime(2026, 12, 23, 12))
            self.assertEqual(process.call_args.kwargs["input"],
                             f"Homefeed version {homefeed.VERSION} activated.\n".encode("latin-1"))

    def test_startup_greeting_disabled(self):
        self.settings.startup_greeting_enabled = False
        with patch.object(homefeed, "speak") as speech:
            homefeed.greet_on_startup(self.settings, datetime(2026, 12, 23, 12))
            speech.assert_not_called()

    def test_startup_greeting_quiet_hours(self):
        night = datetime(2026, 12, 23, 23)
        with patch.object(homefeed, "speak") as speech:
            homefeed.greet_on_startup(self.settings, night)
            speech.assert_not_called()
            self.settings.startup_greeting_during_quiet_hours = True
            homefeed.greet_on_startup(self.settings, night)
            speech.assert_called_once_with(f"Homefeed version {homefeed.VERSION} activated.",
                                           self.settings, include_prefix=False)

    def test_startup_greeting_custom_and_failed(self):
        self.settings.startup_greeting = "Hei, Homefeed {version} käynnissä."
        with patch.object(homefeed, "speak", return_value=False) as speech:
            homefeed.greet_on_startup(self.settings, datetime(2026, 12, 23, 12))
            speech.assert_called_once_with(f"Hei, Homefeed {homefeed.VERSION} käynnissä.",
                                           self.settings, include_prefix=False)
        self.settings.startup_greeting = ""
        with patch.object(homefeed, "speak") as speech:
            homefeed.greet_on_startup(self.settings, datetime(2026, 12, 23, 12))
            speech.assert_not_called()

    def test_startup_settings_from_config(self):
        with tempfile.TemporaryDirectory() as temp:
            path = pathlib.Path(temp) / "config"
            path.write_text("[mqtt]\n[speech]\nstartup_greeting_enabled = false\n"
                            "startup_greeting = Hello {version}\n"
                            "startup_greeting_during_quiet_hours = true\n")
            settings = homefeed.Settings(path)
            self.assertFalse(settings.startup_greeting_enabled)
            self.assertTrue(settings.startup_greeting_during_quiet_hours)
            self.assertEqual(settings.startup_greeting, "Hello {version}")

    def test_prefix_wav_setting(self):
        with tempfile.TemporaryDirectory() as temp:
            path = pathlib.Path(temp) / "config"
            path.write_text("[mqtt]\n[speech]\nprefix_wav = my chime.wav\n")
            settings = homefeed.Settings(path)
            self.assertEqual(settings.prefix_wav, str(path.parent / "my chime.wav"))

    def test_wav_instead_of_spoken_prefix(self):
        self.settings.prefix_wav = "/tmp/my chime.wav"
        with patch.object(homefeed.subprocess, "run") as process:
            self.assertTrue(homefeed.speak("Hyvää yötä", self.settings))
            cue, speech = process.call_args_list
            self.assertEqual(cue.args[0], ["aplay", "-q", "-D", "default", "/tmp/my chime.wav"])
            self.assertEqual(speech.kwargs["input"], "Hyvää yötä\n".encode("latin-1"))

    def test_wav_uses_selected_device(self):
        self.settings.prefix_wav = "/tmp/chime.wav"
        self.settings.audio_device = "plughw:CARD=USB,DEV=0"
        with patch.object(homefeed.subprocess, "run") as process:
            self.assertTrue(homefeed.play_prefix_wav(self.settings))
            self.assertEqual(process.call_args.args[0],
                             ["aplay", "-q", "-D", self.settings.audio_device, "/tmp/chime.wav"])
            self.assertFalse(process.call_args.kwargs.get("shell", False))

    def test_chime_once_per_buffer_batch(self):
        self.settings.prefix_wav = "/tmp/chime.wav"
        player = homefeed.SpeechPlayer(self.settings)
        with patch.object(homefeed.subprocess, "run") as process:
            for text, buffered in [("live one", False), ("live two", False),
                                   ("night one", True), ("night two", True),
                                   ("live three", False)]:
                self.assertTrue(player.play(text, buffered))
            calls = process.call_args_list
            self.assertEqual([x.args[0][0] for x in calls],
                             ["aplay", "festival", "aplay", "festival",
                              "aplay", "festival", "festival", "aplay", "festival"])
            self.assertEqual([x.kwargs["input"] for x in calls if x.args[0][0] == "festival"],
                             [b"live one\n", b"live two\n", b"night one\n",
                              b"night two\n", b"live three\n"])

    def test_chime_failure_falls_back_to_spoken_prefix(self):
        self.settings.prefix_wav = "/tmp/chime.wav"
        with patch.object(homefeed.subprocess, "run", side_effect=[OSError("test"), Mock()]) as process:
            self.assertTrue(homefeed.speak("Hei", self.settings))
            self.assertEqual(process.call_args.kwargs["input"], b"ATTENTION: Hei\n")

    def test_startup_greeting_has_no_chime(self):
        self.settings.prefix_wav = "/tmp/chime.wav"
        with patch.object(homefeed.subprocess, "run") as process:
            homefeed.greet_on_startup(self.settings, datetime(2026, 12, 23, 12))
            self.assertEqual(process.call_count, 1)
            self.assertEqual(process.call_args.args[0][0], "festival")

    def test_wav_requires_aplay(self):
        self.settings.prefix_wav = "/tmp/chime.wav"
        with patch.object(homefeed.shutil, "which", side_effect=lambda n: "/usr/bin/festival" if n == "festival" else None):
            with self.assertRaisesRegex(ValueError, "aplay"):
                self.settings.check_speech()

    def test_wav_config_validation(self):
        with tempfile.TemporaryDirectory() as temp:
            path = pathlib.Path(temp) / "chime.wav"
            self.settings.prefix_wav = str(path)
            with patch.object(homefeed.shutil, "which", return_value="/usr/bin/test"):
                with self.assertRaisesRegex(ValueError, "not found"):
                    self.settings.check_speech()
                path.write_bytes(b"not a wav")
                with self.assertRaisesRegex(ValueError, "RIFF/WAVE"):
                    self.settings.check_speech()
                with wave.open(str(path), "wb") as writer:
                    writer.setparams((1, 2, 16000, 0, "NONE", "not compressed"))
                    writer.writeframes(b"\x00\x00" * 100)
                self.settings.check_speech()

    def test_bundled_chime(self):
        with wave.open(str(ROOT / "media/station-chime.wav"), "rb") as reader:
            self.assertGreater(reader.getnframes(), 0)
            self.assertLessEqual(reader.getnframes() / reader.getframerate(), 10)

    def test_speech_failure(self):
        with patch.object(homefeed.subprocess, "run", side_effect=OSError("test")):
            self.assertFalse(homefeed.speak("Hei", self.settings))

    def test_missing_tls_settings(self):
        self.settings.cert = None
        with self.assertRaises(ValueError):
            self.settings.tls_context()

    def test_tls_verification(self):
        with patch.object(homefeed.ssl.SSLContext, "load_cert_chain"):
            self.settings.ca = None
            context = self.settings.tls_context()
        self.assertTrue(context.check_hostname)
        self.assertEqual(context.verify_mode, homefeed.ssl.CERT_REQUIRED)
        self.assertEqual(context.minimum_version, homefeed.ssl.TLSVersion.TLSv1_2)

    
class FestivalInputTests(unittest.TestCase):
    def setUp(self):
        self.settings = homefeed.Settings(ROOT / "system/config.example")

    def test_default_festival_uses_stdin(self):
        self.assertEqual(self.settings.command_input, "stdin")
        with patch.object(homefeed.subprocess, "run") as process:
            self.assertTrue(homefeed.speak("Hyvää yötä", self.settings))
        self.assertEqual(process.call_args.args[0], ["festival", "--tts", "--language", "finnish"])
        self.assertEqual(process.call_args.kwargs["input"], "ATTENTION: Hyvää yötä\n".encode("latin-1"))

    def test_explicit_festival_file_input_and_cleanup(self):
        self.settings.command_input = "file"
        paths = []
        def check(argv, **kwargs):
            self.assertEqual(argv[:-1], ["festival", "--tts", "--language", "finnish"])
            path = pathlib.Path(argv[-1])
            paths.append(path)
            self.assertEqual(path.read_bytes(), 'ATTENTION: Hyvää yötä! "$(whoami)"\n'.encode("latin-1"))
            self.assertEqual(path.stat().st_mode & 0o777, 0o600)
            self.assertEqual(kwargs["stdin"], homefeed.subprocess.DEVNULL)
            self.assertNotIn("input", kwargs)
            self.assertFalse(kwargs.get("shell", False))
        with patch.object(homefeed.subprocess, "run", side_effect=check):
            self.assertTrue(homefeed.speak('Hyvää yötä! "$(whoami)"', self.settings))
        self.assertEqual(len(paths), 1)
        self.assertFalse(paths[0].exists())

    def test_old_festival_config_and_auto_use_stdin(self):
        for setting in ("", "command_input = auto\n"):
            with tempfile.TemporaryDirectory() as temp:
                path = pathlib.Path(temp) / "config"
                path.write_text("[mqtt]\n[speech]\ncommand = festival --language finnish --tts\n" + setting)
                settings = homefeed.Settings(path)
                with patch.object(homefeed.subprocess, "run") as process:
                    self.assertTrue(homefeed.speak("Halojata halloo", settings))
                self.assertEqual(process.call_args.args[0], ["festival", "--tts", "--language", "finnish"])
                self.assertEqual(process.call_args.kwargs["input"], b"ATTENTION: Halojata halloo\n")

    def test_chime_then_festival_stdin(self):
        self.settings.prefix_wav = "/tmp/example.wav"
        with patch.object(homefeed.subprocess, "run") as process:
            self.assertTrue(homefeed.speak("Halojata halloo", self.settings))
        cue, speech = process.call_args_list
        self.assertEqual(cue.args[0][0], "aplay")
        self.assertEqual(speech.args[0][0], "festival")
        self.assertEqual(speech.kwargs["input"], b"Halojata halloo\n")

    def test_cleanup_on_speech_failure(self):
        self.settings.command_input = "file"
        paths = []
        def fail(argv, **kwargs):
            paths.append(pathlib.Path(argv[-1]))
            raise homefeed.subprocess.TimeoutExpired(argv, 1)
        with patch.object(homefeed.subprocess, "run", side_effect=fail):
            self.assertFalse(homefeed.speak("Hei", self.settings))
        self.assertEqual(len(paths), 1)
        self.assertFalse(paths[0].exists())

    def test_custom_command_keeps_stdin_in_auto_mode(self):
        self.settings.command_input = "auto"
        self.settings.command = ["espeak-ng", "-v", "fi", "--stdin"]
        self.settings.encoding = "utf-8"
        with patch.object(homefeed.subprocess, "run") as process:
            self.assertTrue(homefeed.speak("Hyvää yötä", self.settings))
        self.assertEqual(process.call_args.args[0], self.settings.command)
        self.assertEqual(process.call_args.kwargs["input"], "ATTENTION: Hyvää yötä\n".encode("utf-8"))

    def test_explicit_file_mode_for_custom_command(self):
        self.settings.command = ["custom-reader", "--read"]
        self.settings.command_input = "file"
        def check(argv, **kwargs):
            self.assertEqual(argv[:-1], self.settings.command)
            self.assertEqual(pathlib.Path(argv[-1]).read_bytes(), b"ATTENTION: Hei\n")
        with patch.object(homefeed.subprocess, "run", side_effect=check):
            self.assertTrue(homefeed.speak("Hei", self.settings))

    def test_invalid_input_mode(self):
        with tempfile.TemporaryDirectory() as temp:
            path = pathlib.Path(temp) / "config"
            path.write_text("[mqtt]\n[speech]\ncommand_input = invalid\n")
            with self.assertRaisesRegex(ValueError, "command_input"):
                homefeed.Settings(path)


class MqttAuthenticationTests(unittest.TestCase):
    def setUp(self):
        self.settings = homefeed.Settings(ROOT / "system/config.example")
        self.settings.ca = None

    def test_default_certificate_only(self):
        self.assertIsNone(self.settings.mqtt_credentials())
        with patch.object(homefeed.ssl.SSLContext, "load_cert_chain") as load:
            self.settings.tls_context()
        load.assert_called_once()

    def test_legacy_config_without_credentials(self):
        with tempfile.TemporaryDirectory() as temp:
            path = pathlib.Path(temp) / "config"
            path.write_text("[mqtt]\nhost=broker.example\ntopics=home/feed\n"
                            "cert_file=client.crt\nkey_file=client.key\n[speech]\n")
            self.assertIsNone(homefeed.Settings(path).mqtt_credentials())

    def test_password_with_special_characters(self):
        with tempfile.TemporaryDirectory() as temp:
            path = pathlib.Path(temp) / "config"
            path.write_text("[mqtt]\nusername=homefeed\npassword=demo%#;=p@ss\n[speech]\n")
            self.assertEqual(homefeed.Settings(path).mqtt_credentials(),
                             ("homefeed", "demo%#;=p@ss"))

    def test_password_file_relative_to_config(self):
        with tempfile.TemporaryDirectory() as temp:
            path = pathlib.Path(temp) / "config"
            path.write_text("[mqtt]\nusername=homefeed\npassword_file=secret\n[speech]\n")
            (path.parent / "secret").write_bytes(" ä%#;=pass \r\n".encode("utf-8"))
            self.assertEqual(homefeed.Settings(path).mqtt_credentials(),
                             ("homefeed", " ä%#;=pass "))

    def test_invalid_credentials(self):
        for username, password, password_file in [
            ("", "demo", None), ("", "", "secret"), ("homefeed", "", None),
            ("homefeed", "demo", "secret"), ("homefeed", "one\ntwo", None),
        ]:
            with self.subTest(username=username, password_file=password_file):
                self.settings.username = username
                self.settings.password = password
                self.settings.password_file = password_file
                with self.assertRaises(ValueError):
                    self.settings.mqtt_credentials()

    def test_invalid_password_file(self):
        self.settings.username = "homefeed"
        with tempfile.TemporaryDirectory() as temp:
            path = pathlib.Path(temp) / "secret"
            self.settings.password_file = str(path)
            with self.assertRaises(FileNotFoundError):
                self.settings.mqtt_credentials()
            for data in ("", "\n", "one\ntwo\n"):
                path.write_text(data)
                with self.assertRaises(ValueError):
                    self.settings.mqtt_credentials()

    def test_password_only_retains_verified_tls(self):
        self.settings.username = "homefeed"
        self.settings.password = "demo"
        self.settings.cert = self.settings.key = None
        with patch.object(homefeed.ssl.SSLContext, "load_cert_chain") as load:
            context = self.settings.tls_context()
        load.assert_not_called()
        self.assertTrue(context.check_hostname)
        self.assertEqual(context.verify_mode, homefeed.ssl.CERT_REQUIRED)
        self.assertEqual(context.minimum_version, homefeed.ssl.TLSVersion.TLSv1_2)

    def test_client_certificate_and_password(self):
        self.settings.username = "homefeed"
        self.settings.password = "demo"
        with patch.object(homefeed.ssl.SSLContext, "load_cert_chain") as load:
            context = self.settings.tls_context()
        load.assert_called_once()
        self.assertTrue(context.check_hostname)
        self.assertEqual(self.settings.mqtt_credentials(), ("homefeed", "demo"))

    def test_no_client_auth_rejected(self):
        self.settings.cert = self.settings.key = None
        with self.assertRaises(ValueError):
            self.settings.tls_context()

    def test_incomplete_client_certificate_rejected_even_with_password(self):
        self.settings.username = "homefeed"
        self.settings.password = "demo"
        self.settings.key = None
        with self.assertRaises(ValueError):
            self.settings.tls_context()

    def test_paho_login_configured_for_both_supported_versions(self):
        self.settings.username = "homefeed"
        self.settings.password = "demo"
        for version in (1, 2):
            with self.subTest(paho_version=version):
                mqtt = SimpleNamespace(Client=Mock(), MQTTv311=4)
                if version == 2:
                    mqtt.CallbackAPIVersion = SimpleNamespace(VERSION2=2)
                context = object()
                client = homefeed.create_mqtt_client(self.settings, context, mqtt)
                options = dict(client_id=self.settings.client_id,
                               clean_session=self.settings.clean_session, protocol=4,
                               transport="websockets")
                if version == 2:
                    options["callback_api_version"] = 2
                mqtt.Client.assert_called_once_with(**options)
                self.assertEqual(client, mqtt.Client.return_value)
                self.assertEqual(client.method_calls[:3], [
                    call.ws_set_options(path="/mqtt"),
                    call.tls_set_context(context),
                    call.username_pw_set("homefeed", "demo")
                ])
                client.connect_async.assert_not_called()

    def test_paho_certificate_only_skips_login(self):
        mqtt = SimpleNamespace(Client=Mock(), MQTTv311=4)
        client = homefeed.create_mqtt_client(self.settings, object(), mqtt)
        client.username_pw_set.assert_not_called()


class MqttTransportTests(unittest.TestCase):
    def settings(self, mqtt_config=""):
        with tempfile.TemporaryDirectory() as temp:
            path = pathlib.Path(temp) / "config"
            path.write_text("[mqtt]\nhost=broker.example\ntopics=home/feed\n" +
                            mqtt_config + "\n[speech]\n")
            return homefeed.Settings(path)

    def test_defaults_without_transport_or_port(self):
        settings = self.settings()
        self.assertEqual((settings.transport, settings.port, settings.websocket_path),
                         ("websockets", 8886, "/mqtt"))

    def test_explicit_port_preserved(self):
        settings = self.settings("port=443")
        self.assertEqual((settings.transport, settings.port), ("websockets", 443))

    def test_tcp_transport_has_correct_default_port(self):
        settings = self.settings("transport=tcp")
        self.assertEqual((settings.transport, settings.port), ("tcp", 8883))
        self.assertEqual(self.settings("transport=tcp\nport=9443").port, 9443)

    def test_invalid_transport_and_port_rejected(self):
        for config in ("transport=ws", "transport=unix", "transport=",
                       "port=0", "port=65536"):
            with self.subTest(config=config), self.assertRaises(ValueError):
                self.settings(config)

    def test_invalid_websocket_path_rejected(self):
        for path in ("", "mqtt", "wss://broker/mqtt", "/mqtt #frag", "/a b",
                     "/mqtt#anchor", "/ää"):
            with self.subTest(path=path), self.assertRaisesRegex(ValueError, "websocket_path"):
                self.settings("websocket_path=" + path)

    def test_custom_path_and_secure_context_with_credentials(self):
        settings = self.settings("transport=websockets\nport=443\n"
                                 "websocket_path=/proxy/mqtt?site=demo%20test\n"
                                 "username=homefeed\npassword=demo")
        context = settings.tls_context()
        self.assertTrue(context.check_hostname)
        self.assertEqual(context.verify_mode, homefeed.ssl.CERT_REQUIRED)
        self.assertEqual(context.minimum_version, homefeed.ssl.TLSVersion.TLSv1_2)
        mqtt = SimpleNamespace(Client=Mock(), MQTTv311=4)
        client = homefeed.create_mqtt_client(settings, context, mqtt)
        self.assertEqual(mqtt.Client.call_args.kwargs["transport"], "websockets")
        self.assertEqual(client.method_calls[:3], [
            call.ws_set_options(path="/proxy/mqtt?site=demo%20test"),
            call.tls_set_context(context),
            call.username_pw_set("homefeed", "demo")])
        client.tls_insecure_set.assert_not_called()
        client.connect_async.assert_not_called()

    def test_tcp_skips_websocket_options_and_still_requires_tls(self):
        settings = self.settings("transport=tcp\nwebsocket_path=ignored\n"
                                 "username=homefeed\npassword=demo")
        context = settings.tls_context()
        mqtt = SimpleNamespace(Client=Mock(), MQTTv311=4,
                               CallbackAPIVersion=SimpleNamespace(VERSION2=2))
        client = homefeed.create_mqtt_client(settings, context, mqtt)
        self.assertEqual(mqtt.Client.call_args.kwargs["transport"], "tcp")
        client.ws_set_options.assert_not_called()
        client.tls_set_context.assert_called_once_with(context)
        client.username_pw_set.assert_called_once_with("homefeed", "demo")
        self.assertTrue(context.check_hostname)



class ScheduleTests(unittest.TestCase):
    def setUp(self):
        self.config = configparser.ConfigParser()
        self.schedule = homefeed.Schedule(self.config)

    def test_weekday(self):
        self.assertIsNone(self.schedule.release_day(datetime(2026, 12, 23, 21, 59)))
        self.assertEqual(self.schedule.release_day(datetime(2026, 12, 23, 22)), date(2026, 12, 24))
        self.assertIsNone(self.schedule.due(datetime(2026, 12, 24, 7, 59)))
        self.assertEqual(self.schedule.due(datetime(2026, 12, 24, 8)), date(2026, 12, 24))

    def test_weekend_transitions(self):
        self.assertEqual(self.schedule.release_day(datetime(2026, 12, 25, 22)), date(2026, 12, 26))
        self.assertIsNone(self.schedule.due(datetime(2026, 12, 26, 8, 59)))
        self.assertEqual(self.schedule.due(datetime(2026, 12, 26, 9)), date(2026, 12, 26))
        self.assertEqual(self.schedule.release_day(datetime(2026, 12, 27, 22)), date(2026, 12, 28))
        self.assertEqual(self.schedule.due(datetime(2026, 12, 28, 8)), date(2026, 12, 28))

    def test_delayed_release(self):
        self.config.read_dict({"schedule": {"weekday_buffer_read": "12:00"}})
        schedule = homefeed.Schedule(self.config)
        morning = datetime(2026, 12, 23, 8)
        self.assertIsNone(schedule.release_day(morning))
        self.assertEqual(schedule.due(morning), date(2026, 12, 22))
        self.assertEqual(schedule.due(datetime(2026, 12, 23, 12)), date(2026, 12, 23))

    def test_disabled(self):
        self.config.read_dict({"schedule": {"enabled": "false"}})
        schedule = homefeed.Schedule(self.config)
        self.assertIsNone(schedule.release_day(datetime(2026, 12, 23, 23)))
        self.assertEqual(schedule.due(datetime(2026, 12, 23, 23)), date.max)

    def test_invalid_schedule(self):
        for value in ("25:00", "07:00", "23:00"):
            self.config.read_dict({"schedule": {"weekday_buffer_read": value}})
            with self.assertRaises(ValueError):
                homefeed.Schedule(self.config)

    def test_missing_section_defaults(self):
        self.assertTrue(self.schedule.enabled)
        self.assertEqual(self.schedule.due(datetime(2026, 12, 26, 9)), date(2026, 12, 26))


class OutboxTests(unittest.TestCase):
    def test_persistence_order_and_limit(self):
        with tempfile.TemporaryDirectory() as temp:
            path = pathlib.Path(temp) / "buffer.sqlite3"
            day = date(2026, 12, 23)
            outbox = homefeed.Outbox(path)
            self.assertTrue(outbox.add("night 1", day, 2))
            self.assertTrue(outbox.add("night 2", day, 2))
            self.assertFalse(outbox.add("night 3", day, 2))
            self.assertTrue(outbox.add("live", None, 1))
            self.assertFalse(outbox.add("live 2", None, 1))
            self.assertIsNone(outbox.next(None))
            self.assertEqual(outbox.next(date(2026, 12, 22))[1], "live")
            with self.assertRaises(BlockingIOError):
                homefeed.Outbox(path)
            outbox.close()
            outbox = homefeed.Outbox(path)
            try:
                for text in ("night 1", "night 2", "live"):
                    item_id, message, buffered = outbox.next(day)
                    self.assertEqual(bool(buffered), text.startswith("night"))
                    self.assertEqual(message, text)
                    outbox.remove(item_id)
                self.assertIsNone(outbox.next(day))
            finally:
                outbox.close()

    def test_buffered_batch_priority(self):
        with tempfile.TemporaryDirectory() as temp:
            outbox = homefeed.Outbox(pathlib.Path(temp) / "buffer.sqlite3")
            day = date(2026, 12, 23)
            try:
                outbox.add("live one", None, 10)
                outbox.add("night one", day, 10)
                outbox.add("live two", None, 10)
                outbox.add("night two", day, 10)
                for text in ("night one", "night two", "live one", "live two"):
                    item_id, message, buffered = outbox.next(day)
                    self.assertEqual(message, text)
                    self.assertEqual(bool(buffered), text.startswith("night"))
                    outbox.remove(item_id)
            finally:
                outbox.close()

    def test_pending_moves_to_buffer(self):
        with tempfile.TemporaryDirectory() as temp:
            outbox = homefeed.Outbox(pathlib.Path(temp) / "buffer.sqlite3")
            try:
                outbox.add("evening backlog", None, 3)
                outbox.defer_pending(date(2026, 12, 24))
                self.assertIsNone(outbox.next(date(2026, 12, 23)))
                self.assertEqual(outbox.next(date(2026, 12, 24))[1], "evening backlog")
            finally:
                outbox.close()


if __name__ == "__main__":
    unittest.main()
