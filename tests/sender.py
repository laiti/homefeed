"""One-shot MQTT sender and sender-only installation regression tests."""
import json
import os
from pathlib import Path
import subprocess
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import homefeed

ROOT = Path(__file__).resolve().parents[1]


class SenderTests(unittest.TestCase):
    def settings(self, extra="", topics="topics=home/feed\n"):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "config"
            path.write_text("[mqtt]\nhost=broker.test\nusername=sender\npassword=demo\n"
                            + topics + extra)
            return homefeed.Settings(path, sender=True)

    def fake_client(self, reason=0, ack=True, publish_rc=0, connect_rc=0, loop_rc=0):
        client = Mock()
        client.connect.return_value = connect_rc
        info = Mock(rc=publish_rc)
        info.is_published.return_value = False
        client.publish.return_value = info
        def loop(**kwargs):
            if not client.publish.called:
                client.on_connect(client, None, {}, reason)
            elif ack:
                info.is_published.return_value = True
            return loop_rc
        client.loop.side_effect = loop
        mqtt = SimpleNamespace(Client=Mock(return_value=client), MQTTv311=4,
                               MQTT_ERR_SUCCESS=0)
        return mqtt, client

    def test_single_subscription_topic_and_unicode_payload(self):
        settings = self.settings()
        self.assertEqual(homefeed.prepare_publication(settings, "Hyvää iltaa!"),
                         ("home/feed", "Hyvää iltaa!".encode()))
        self.assertEqual(settings.publish_qos, 1)
        self.assertFalse(hasattr(settings, "audio_device"))

    def test_explicit_publish_topic_without_subscription(self):
        settings = self.settings("publish_topic=home/greeting\n", topics="")
        self.assertEqual(homefeed.prepare_publication(settings, "Hello")[0], "home/greeting")
        self.assertEqual(homefeed.prepare_publication(settings, "Hello", "other/feed")[0],
                         "other/feed")
        self.assertTrue(settings.tls_context(require_topics=False).check_hostname)

    def test_json_payload_matches_receiver(self):
        settings = self.settings("json_field=announcement\n")
        _, data = homefeed.prepare_publication(settings, "Hyvää iltaa!")
        self.assertEqual(json.loads(data), {"announcement": "Hyvää iltaa!"})
        self.assertEqual(homefeed.message_text(data, settings), "Hyvää iltaa!")

    def test_ambiguous_or_invalid_topic_rejected(self):
        for topics in ("", "topics=home/#\n", "topics=first\n  second\n"):
            settings = self.settings(topics=topics)
            with self.assertRaises(ValueError):
                homefeed.prepare_publication(settings, "Hello")
        for topic in ("", "home/+", "home/#", "a\x00b", "x"*65536):
            with self.assertRaises(ValueError):
                homefeed.prepare_publication(self.settings(), "Hello", topic)

    def test_empty_and_oversize_payload_rejected(self):
        settings = self.settings()
        for text in ("", "  ", "x"*1001):
            with self.assertRaises(ValueError):
                homefeed.prepare_publication(settings, text)

    def test_sender_waits_for_connack_and_puback_and_uses_unique_id(self):
        settings = self.settings("client_id=receiver\nclean_session=false\n")
        for version in (1, 2):
            mqtt, client = self.fake_client()
            if version == 2:
                mqtt.CallbackAPIVersion = SimpleNamespace(VERSION2=2)
            context = settings.tls_context(require_topics=False)
            homefeed.publish_message(settings, context, mqtt, "home/feed", b"Hi")
            options = mqtt.Client.call_args.kwargs
            self.assertTrue(options["client_id"].startswith("hfsend-"))
            self.assertNotEqual(options["client_id"], "receiver")
            self.assertTrue(options["clean_session"])
            self.assertEqual(options["transport"], "websockets")
            client.ws_set_options.assert_called_once_with(path="/mqtt")
            client.tls_set_context.assert_called_once_with(context)
            client.username_pw_set.assert_called_once_with("sender", "demo")
            client.connect.assert_called_once_with("broker.test", 8886, keepalive=60)
            client.publish.assert_called_once_with("home/feed", b"Hi", qos=1, retain=False)
            self.assertGreaterEqual(client.loop.call_count, 2)
            client.disconnect.assert_called_once()
            self.assertEqual(settings.client_id, "receiver")
            self.assertFalse(settings.clean_session)

    def test_rejected_connection_never_publishes(self):
        settings = self.settings()
        mqtt, client = self.fake_client(reason=5)
        with self.assertRaisesRegex(RuntimeError, "rejected"):
            homefeed.publish_message(settings, object(), mqtt, "home/feed", b"Hi")
        client.publish.assert_not_called()
        client.disconnect.assert_called_once()

    def test_publish_error_reported(self):
        mqtt, client = self.fake_client(publish_rc=4)
        with self.assertRaisesRegex(RuntimeError, "publish failed"):
            homefeed.publish_message(self.settings(), object(), mqtt, "home/feed", b"Hi")
        client.disconnect.assert_called_once()

    def test_connection_loss_before_ack_reported(self):
        mqtt, client = self.fake_client(ack=False, loop_rc=4)
        with self.assertRaisesRegex(RuntimeError, "connection lost"):
            homefeed.publish_message(self.settings(), object(), mqtt, "home/feed", b"Hi")
        client.publish.assert_called_once()
        client.disconnect.assert_called_once()

    def test_timeout_without_ack_does_not_retry_publish(self):
        mqtt, client = self.fake_client(ack=False)
        with patch.object(homefeed.time, "monotonic", side_effect=[0, 0, 0, 0, 20]):
            with self.assertRaises(TimeoutError):
                homefeed.publish_message(self.settings(), object(), mqtt, "home/feed", b"Hi", 15)
        client.publish.assert_called_once()
        client.disconnect.assert_called_once()


class SenderInstallationTests(unittest.TestCase):
    def test_sender_only_install_and_remove(self):
        with tempfile.TemporaryDirectory() as temp:
            home = Path(temp)
            env = dict(os.environ, HOME=str(home), XDG_CONFIG_HOME=str(home / ".config"))
            def run(script, *args):
                subprocess.run(["sh", str(ROOT / script), *args], env=env, check=True,
                               stdout=subprocess.PIPE, stderr=subprocess.PIPE)
            run("install.sh", "--sender")
            bin_dir = home / ".local/bin"
            config = home / ".config/homefeed/config"
            self.assertTrue((bin_dir/"homefeed-send").is_file())
            self.assertFalse((bin_dir/"homefeed").exists())
            self.assertFalse((home/".config/systemd/user/homefeed.service").exists())
            self.assertFalse((config.parent/"station-chime.wav").exists())
            self.assertEqual(config.stat().st_mode & 0o777, 0o600)
            result = subprocess.run([str(bin_dir/"homefeed-send"), "--version"],
                                    env=env, check=True, capture_output=True, text=True)
            self.assertEqual(result.stdout.strip(), homefeed.VERSION)
            config.write_text("custom configuration")
            run("install.sh", "--sender")
            self.assertEqual(config.read_text(), "custom configuration")
            run("uninstall.sh", "--sender")
            self.assertFalse((bin_dir/"homefeed-send").exists())
            self.assertTrue(config.exists())

    def test_sender_only_removal_leaves_receiver_installed(self):
        with tempfile.TemporaryDirectory() as temp:
            home = Path(temp)
            env = dict(os.environ, HOME=str(home), XDG_CONFIG_HOME=str(home / ".config"))
            for argv in (["sh", str(ROOT/"install.sh")],
                         ["sh", str(ROOT/"uninstall.sh"), "--sender"]):
                subprocess.run(argv, env=env, check=True, capture_output=True)
            self.assertTrue((home/".local/bin/homefeed").exists())
            self.assertTrue((home/".local/bin/homefeed-uninstall").exists())
            self.assertFalse((home/".local/bin/homefeed-send").exists())
            self.assertTrue((home/".config/systemd/user/homefeed.service").exists())
