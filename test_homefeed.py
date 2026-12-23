from datetime import date, datetime
import configparser
import importlib.machinery
import importlib.util
import pathlib
import tempfile
import unittest
from unittest.mock import patch

ROOT = pathlib.Path(__file__).parent
loader = importlib.machinery.SourceFileLoader("homefeed", str(ROOT / "homefeed"))
spec = importlib.util.spec_from_loader(loader.name, loader)
homefeed = importlib.util.module_from_spec(spec)
loader.exec_module(homefeed)


class HomeFeedTests(unittest.TestCase):
    def setUp(self):
        self.settings = homefeed.Settings(ROOT / "config")

    def test_default_config_path(self):
        with patch.dict(homefeed.os.environ, {"XDG_CONFIG_HOME": "/tmp/custom-config"}):
            self.assertEqual(homefeed.config_path(), pathlib.Path("/tmp/custom-config/homefeed/config"))

    def test_settings(self):
        self.assertEqual(self.settings.port, 8883)
        self.assertEqual(self.settings.topics, ["home/feed"])
        self.assertEqual(self.settings.cert, str(ROOT.resolve() / "client.crt"))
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
            self.assertEqual(args[0], ["festival", "--language", "finnish", "--tts"])
            self.assertEqual(kwargs["input"], text.encode("latin-1") + b"\n")
            self.assertFalse(kwargs.get("shell", False))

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
                    item_id, message = outbox.next(day)
                    self.assertEqual(message, text)
                    outbox.remove(item_id)
                self.assertIsNone(outbox.next(day))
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
