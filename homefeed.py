#!/usr/bin/python3
"""Homefeed — read MQTT announcements aloud."""
import argparse
from array import array
from contextlib import ExitStack
import codecs
import configparser
import json
from datetime import date, datetime, timedelta
import fcntl
import logging
import os
from pathlib import Path
import shlex
import shutil
import signal
import socket
import ssl
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import unicodedata
import wave
import uuid

LOG = logging.getLogger("homefeed")
VERSION = "1.10"


def config_path():
    root = os.environ.get("XDG_CONFIG_HOME") or str(Path.home() / ".config")
    return Path(root) / "homefeed" / "config"


class Schedule:
    """Recurring overnight quiet hours, evaluated in system local time."""
    def __init__(self, cfg):
        self.enabled = cfg.getboolean("schedule", "enabled", fallback=True)
        self.days = {}
        for group, default_end in (("weekday", "08:00"), ("weekend", "09:00")):
            values = []
            for key, default in (("quiet_start", "22:00"), ("quiet_end", default_end),
                                 ("buffer_read", default_end)):
                value = cfg.get("schedule", f"{group}_{key}", fallback=default)
                try:
                    value = datetime.strptime(value, "%H:%M").time()
                except ValueError:
                    raise ValueError(f"{group}_{key} must be HH:MM (24-hour time)") from None
                values.append(value)
            start, end, read = values
            if not end <= read < start:
                raise ValueError(f"{group}: require quiet_end <= buffer_read < quiet_start")
            self.days[group] = (start, end, read)

    def hours(self, day):
        return self.days["weekend" if day.weekday() >= 5 else "weekday"]

    def release_day(self, now):
        """Date on which a quiet-hour message becomes eligible for playback."""
        if not self.enabled:
            return None
        start, end, _ = self.hours(now.date())
        if now.time() < end:
            return now.date()
        if now.time() >= start:
            return now.date() + timedelta(days=1)
        return None

    def due(self, now):
        """Latest release date eligible for speech, or None during quiet hours."""
        if self.release_day(now) is not None:
            return None
        if not self.enabled:
            return date.max
        if now.time() >= self.hours(now.date())[2]:
            return now.date()
        return now.date() - timedelta(days=1)


class Outbox:
    """One durable, bounded FIFO with an optional deferred release date."""
    def __init__(self, path):
        path = Path(path)
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.fd = os.open(path, os.O_CREAT | os.O_RDWR, 0o600)
        self.lock = threading.Lock()
        try:
            # One running Homefeed per queue. SQLite locks alone don't prevent
            # two different processes from playing the same announcement.
            fcntl.flock(self.fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            self.db = sqlite3.connect(path, check_same_thread=False)
            try:
                self.db.execute("""CREATE TABLE IF NOT EXISTS announcements (
                    id INTEGER PRIMARY KEY,
                    text TEXT NOT NULL,
                    release_day TEXT
                )""")
                self.db.commit()
            except Exception:
                self.db.close()
                raise
        except Exception:
            os.close(self.fd)
            raise

    def add(self, text, release_day, limit):
        with self.lock, self.db:
            condition = "IS NULL" if release_day is None else "IS NOT NULL"
            count = self.db.execute(
                f"SELECT COUNT(*) FROM announcements WHERE release_day {condition}"
            ).fetchone()[0]
            if count >= limit:
                return False
            self.db.execute("INSERT INTO announcements(text, release_day) VALUES (?, ?)",
                            (text, release_day.isoformat() if release_day else None))
            return True

    def defer_pending(self, day):
        # A backlog from the evening must also respect quiet hours. Existing
        # messages are never dropped simply because their queue changes.
        with self.lock, self.db:
            self.db.execute("UPDATE announcements SET release_day = ? WHERE release_day IS NULL",
                            (day.isoformat(),))

    def next(self, due):
        if due is None:
            return None
        with self.lock:
            return self.db.execute(
                """SELECT id, text, release_day IS NOT NULL FROM announcements
                   WHERE release_day IS NULL OR release_day <= ?
                   ORDER BY release_day IS NULL, id LIMIT 1""", (due.isoformat(),)
            ).fetchone()

    def remove(self, item_id):
        with self.lock, self.db:
            self.db.execute("DELETE FROM announcements WHERE id = ?", (item_id,))

    def close(self):
        with self.lock:
            self.db.close()
            os.close(self.fd)


class Settings:
    def __init__(self, filename, *, sender=False):
        self.filename = Path(filename).expanduser().resolve()
        cfg = configparser.ConfigParser(interpolation=None)
        with self.filename.open(encoding="utf-8") as file:
            cfg.read_file(file)
        m = cfg["mqtt"]
        if sender and not cfg.has_section("speech"):
            cfg.add_section("speech")
        s = cfg["speech"]
        self.host = m.get("host", "").strip()
        # Both transports always use verified TLS; websockets means WSS.
        self.transport = m.get("transport", "websockets").strip().lower()
        if self.transport not in ("websockets", "tcp"):
            raise ValueError("mqtt.transport must be websockets or tcp (both use TLS)")
        self.port = m.getint("port", 8886 if self.transport == "websockets" else 8883)
        self.websocket_path = m.get("websocket_path", "/mqtt").strip()
        if self.transport == "websockets" and (
                not self.websocket_path.startswith("/") or "#" in self.websocket_path or
                any(not 33 <= ord(c) <= 126 for c in self.websocket_path)):
            raise ValueError("mqtt.websocket_path must be an absolute URL path, e.g. /mqtt, without whitespace or fragments")
        self.topics = [t.strip() for t in m.get("topics", "").splitlines() if t.strip()]
        self.qos = m.getint("qos", 1)
        self.publish_topic = m.get("publish_topic", "").strip()
        self.publish_qos = m.getint("publish_qos", 1)
        self.client_id = m.get("client_id", "").strip() or "homefeed-" + socket.gethostname()
        self.clean_session = m.getboolean("clean_session", True)
        self.ignore_retained = m.getboolean("ignore_retained", True)
        self.tls_strict = m.getboolean("tls_strict", True)
        self.ca = self.path(m.get("ca_file", ""))
        self.cert = self.path(m.get("cert_file", ""))
        self.key = self.path(m.get("key_file", ""))
        self.username = m.get("username", "").strip()
        self.password = m.get("password", "")
        self.password_file = self.path(m.get("password_file", ""))
        self.json_field = m.get("json_field", "").strip()
        self.max_chars = s.getint("max_chars", 1000)
        if not 1 <= self.port <= 65535 or self.qos not in (0, 1, 2) or self.publish_qos not in (0, 1, 2):
            raise ValueError("Invalid MQTT port or QoS")
        if self.max_chars < 1:
            raise ValueError("max_chars must be positive")
        if sender:
            return  # Publishing has no speech, scheduler or disk-buffer dependencies.
        self.queue_size = s.getint("queue_size", 100)
        self.schedule = Schedule(cfg)
        self.buffer_size = cfg.getint("schedule", "buffer_size", fallback=1000)
        state_root = os.environ.get("XDG_STATE_HOME") or str(Path.home() / ".local/state")
        self.buffer_file = self.path(cfg.get("schedule", "buffer_file", fallback="")) or str(
            Path(state_root) / "homefeed" / "buffer.sqlite3")
        self.timeout = s.getint("timeout", 60)
        self.command = shlex.split(s.get("command", "festival --tts --language finnish"))
        self.command_input = s.get("command_input", "stdin").strip().lower()
        if self.command_input not in ("auto", "file", "stdin"):
            raise ValueError("speech.command_input must be auto, file or stdin")
        self.encoding = s.get("encoding", "iso-8859-1").strip()
        self.prefix = s.get("prefix", "ATTENTION:").strip()
        self.prefix_wav = self.path(s.get("prefix_wav", ""))
        self.audio_device = s.get("audio_device", "").strip()
        self.speech_gain_db = s.getfloat("speech_gain_db", 0.0)
        if not -30 <= self.speech_gain_db <= 30:
            raise ValueError("speech.speech_gain_db must be between -30 and 30 dB")
        self.wave_command = shlex.split(s.get(
            "wave_command", 'text2wave -eval "(language_finnish)" -otype riff'))
        self.startup_greeting_enabled = s.getboolean("startup_greeting_enabled", True)
        self.startup_greeting = s.get(
            "startup_greeting", "Homefeed version {version} activated.").strip()
        self.startup_greeting_during_quiet_hours = s.getboolean(
            "startup_greeting_during_quiet_hours", False)
        codecs.lookup(self.encoding)
        if self.use_wave_playback:
            if not self.wave_command:
                raise ValueError("speech.wave_command must not be empty when an audio device or speech gain is configured")
        elif not self.command:
            raise ValueError("speech.command must not be empty")
        if min(self.queue_size, self.buffer_size, self.max_chars, self.timeout) < 1:
            raise ValueError("queue_size, buffer_size, max_chars and timeout must be positive")

    def path(self, value):
        if not value.strip():
            return None
        return str(self.filename.parent / Path(value.strip()).expanduser())

    @property
    def use_wave_playback(self):
        return bool(self.audio_device or self.speech_gain_db)

    def check_speech(self):
        executables = [self.wave_command[0]] if self.use_wave_playback else [self.command[0]]
        if self.use_wave_playback or self.prefix_wav:
            executables.append("aplay")
        for executable in executables:
            if not shutil.which(executable):
                raise ValueError("Speech executable not found: " + executable)
        if self.prefix_wav:
            if not Path(self.prefix_wav).is_file():
                raise ValueError("Prefix WAV file not found: " + self.prefix_wav)
            with open(self.prefix_wav, "rb") as file:
                header = file.read(12)
            if header[:4] != b"RIFF" or header[8:12] != b"WAVE":
                raise ValueError("prefix_wav must be a RIFF/WAVE audio file")

    def mqtt_credentials(self):
        """Read optional Mosquitto credentials without logging their values."""
        if self.password and self.password_file:
            raise ValueError("Set only one of mqtt.password or mqtt.password_file")
        if not self.username and (self.password or self.password_file):
            raise ValueError("Set mqtt.username when an MQTT password is configured")
        if not self.username:
            return None
        password = self.password
        if self.password_file:
            # One plaintext UTF-8 password. Preserve spaces and punctuation;
            # remove one editor-added line ending only.
            with open(self.password_file, encoding="utf-8") as file:
                password = file.read().removesuffix("\n")
        if not password or "\n" in password or "\r" in password:
            raise ValueError("MQTT password must be a nonempty single line")
        return self.username, password

    def tls_context(self, *, require_topics=True):
        if not self.host or (require_topics and not self.topics):
            raise ValueError("Set mqtt.host and topics" if require_topics else "Set mqtt.host")
        if bool(self.cert) != bool(self.key):
            raise ValueError("Set both mqtt.cert_file and key_file, or leave both blank")
        credentials = self.mqtt_credentials()
        if not self.cert and credentials is None:
            raise ValueError("Configure a client certificate/key or MQTT username/password")
        context = ssl.create_default_context(cafile=self.ca)
        context.minimum_version = ssl.TLSVersion.TLSv1_2
        # Python 3.13 enables strict X.509 validation by default; make the
        # policy explicit on all supported Python versions. Compatibility
        # mode removes only the strict flag, never hostname or CA checks.
        if self.tls_strict:
            context.verify_flags |= ssl.VERIFY_X509_STRICT
        else:
            context.verify_flags &= ~ssl.VERIFY_X509_STRICT
            LOG.warning("TLS strict X.509 checks are disabled (tls_strict=false); "
                        "CA and hostname verification remain enabled")
        if self.cert:
            # Avoid an interactive OpenSSL password prompt in a background service.
            context.load_cert_chain(self.cert, self.key,
                                    password=lambda: os.environ.get("HOMEFEED_KEY_PASSWORD", ""))
        return context


def message_text(payload, settings):
    if len(payload) > 65536:
        raise ValueError("payload exceeds 64 KiB")
    value = payload.decode("utf-8")
    if settings.json_field:
        value = json.loads(value)
        if not isinstance(value, dict) or not isinstance(value.get(settings.json_field), str):
            raise ValueError("missing or non-string JSON speech field")
        value = value[settings.json_field]
    # Normalize Finnish accents and remove non-printable control characters.
    value = unicodedata.normalize("NFC", value)
    value = " ".join("".join(c if c.isprintable() else " " for c in value).split())
    if len(value) > settings.max_chars:
        raise ValueError("announcement exceeds configured max_chars")
    return value


def play_prefix_wav(settings):
    """Play a local announcement cue through the selected ALSA PCM."""
    try:
        subprocess.run(["aplay", "-q", "-D", settings.audio_device or "default",
                        settings.prefix_wav], stdin=subprocess.DEVNULL,
                       stdout=subprocess.DEVNULL, timeout=settings.timeout, check=True)
        return True
    except (OSError, subprocess.SubprocessError) as error:
        LOG.warning("Prefix WAV playback failed; using spoken prefix if configured: %s", error)
        return False


def speak_direct(data, settings):
    """Pass text via stdin unless explicit file input was requested."""
    command = settings.command.copy()
    if Path(command[0]).name == "festival" and command[1:] == ["--language", "finnish", "--tts"]:
        command[1:] = ["--tts", "--language", "finnish"]
    # Preserve compatibility with 1.5.1 configs; auto now uses stdin.
    if settings.command_input == "file":
        # A private, uniquely named file, removed even on error or timeout.
        with tempfile.NamedTemporaryFile(prefix="homefeed-", suffix=".txt") as message:
            message.write(data)
            message.flush()
            subprocess.run(command + [message.name], stdin=subprocess.DEVNULL,
                           timeout=settings.timeout, check=True, stdout=subprocess.DEVNULL)
    else:
        subprocess.run(command, input=data, timeout=settings.timeout, check=True,
                       stdout=subprocess.DEVNULL)


def amplify_speech_wav(source, destination, gain_db, deadline):
    """Apply peak-limited gain to Festival's 16-bit PCM without modifying the chime.

    Scan the samples first to avoid clipping. Read and write bounded chunks
    rather than loading an entire utterance into memory.
    """
    def chunks(wav):
        remaining = wav.getnframes()
        frame_bytes = wav.getnchannels() * wav.getsampwidth()
        while remaining:
            if time.monotonic() >= deadline:
                raise TimeoutError("Speech gain processing exceeded the playback deadline")
            nframes = min(remaining, 32768)
            data = wav.readframes(nframes)
            if len(data) != nframes * frame_bytes:
                raise wave.Error("truncated speech WAV")
            samples = array("h")
            samples.frombytes(data)
            yield samples
            remaining -= nframes

    source.seek(0)
    with wave.open(source, "rb") as wav:
        if wav.getsampwidth() != 2:
            raise wave.Error("speech gain requires a 16-bit PCM wave_command output")
        if not wav.getnframes():
            raise wave.Error("empty speech WAV")
        peak = 0
        for samples in chunks(wav):
            peak = max(peak, abs(min(samples)), abs(max(samples)))
        requested = 10 ** (gain_db / 20)
        factor = min(requested, 32767 / peak) if peak else requested
        if factor < requested:
            LOG.debug("Speech gain limited to prevent clipping")
        wav.rewind()
        with wave.open(destination, "wb") as writer:
            writer.setparams(wav.getparams())
            for samples in chunks(wav):
                amplified = array("h", (max(-32768, min(32767, round(v * factor)))
                                        for v in samples))
                writer.writeframesraw(amplified.tobytes())
    destination.seek(0)


def speak(text, settings, *, include_prefix=True):
    if include_prefix:
        played = bool(settings.prefix_wav) and play_prefix_wav(settings)
        if not played and settings.prefix:
            text = f"{settings.prefix} {text}"
    # No shell or Scheme interpolation: text is only stdin or file data.
    data = text.encode(settings.encoding, errors="replace") + b"\n"
    try:
        if settings.use_wave_playback:
            # text2wave writes a provisional header and seeks to offset 0
            # to update it. A PIPE is not seekable and can leave zero frames.
            # Use an anonymous, unbuffered temporary WAV (not a text file).
            deadline = time.monotonic() + settings.timeout
            with ExitStack() as stack:
                output = stack.enter_context(tempfile.TemporaryFile(mode="w+b", buffering=0))
                subprocess.run(settings.wave_command, input=data, timeout=settings.timeout,
                               check=True, stdout=output)
                output.seek(0)
                try:
                    with wave.open(output, "rb") as wav:
                        if (wav.getnframes() == 0 or
                                len(wav.readframes(1)) < wav.getsampwidth() * wav.getnchannels()):
                            LOG.error("wave_command produced an empty WAV; no speech to play")
                            return False
                except (wave.Error, EOFError) as error:
                    LOG.error("wave_command did not produce valid PCM WAV audio: %s", error)
                    return False
                playback = output
                if settings.speech_gain_db:
                    playback = stack.enter_context(tempfile.TemporaryFile(mode="w+b", buffering=0))
                    try:
                        amplify_speech_wav(output, playback, settings.speech_gain_db, deadline)
                    except (wave.Error, EOFError) as error:
                        LOG.error("Speech gain failed: %s", error)
                        return False
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    LOG.error("Speech synthesis exceeded the playback deadline")
                    return False
                # aplay inherits the descriptor, so rewind the unbuffered file.
                playback.seek(0)
                subprocess.run(["aplay", "-q", "-D", settings.audio_device or "default"], stdin=playback,
                               timeout=remaining, check=True, stdout=subprocess.DEVNULL)
        else:
            speak_direct(data, settings)
        return True
    except (OSError, subprocess.SubprocessError) as error:
        LOG.error("Speech failed: %s", error)
        return False


def greet_on_startup(settings, now=None):
    """Announce process startup once, without the message prefix."""
    if not settings.startup_greeting_enabled or not settings.startup_greeting:
        return
    if not settings.startup_greeting_during_quiet_hours:
        if settings.schedule.release_day(now if now is not None else datetime.now()) is not None:
            LOG.info("Startup greeting suppressed during quiet hours")
            return
    text = settings.startup_greeting.replace("{version}", VERSION)
    if not speak(text, settings, include_prefix=False):
        LOG.warning("Startup greeting failed; continuing normal operation")


class SpeechPlayer:
    """Track one uninterrupted buffered playback batch, not live messages."""
    def __init__(self, settings):
        self.settings = settings
        self.reset_batch()

    def reset_batch(self):
        self.buffer_started = False

    def play(self, text, buffered):
        if not buffered:
            self.reset_batch()
        success = speak(text, self.settings,
                        include_prefix=not buffered or not self.buffer_started)
        if buffered and success:
            self.buffer_started = True
        return success


def create_mqtt_client(settings, context, mqtt, *, client_id=None, clean_session=None):
    """Configure transport, mandatory TLS and login before connecting."""
    options = dict(client_id=client_id or settings.client_id,
                   clean_session=settings.clean_session if clean_session is None else clean_session,
                   protocol=mqtt.MQTTv311, transport=settings.transport)
    # Debian/Ubuntu ship both Paho 1.x and 2.x depending on release.
    if hasattr(mqtt, "CallbackAPIVersion"):
        options["callback_api_version"] = mqtt.CallbackAPIVersion.VERSION2
    client = mqtt.Client(**options)
    if settings.transport == "websockets":
        client.ws_set_options(path=settings.websocket_path)
    client.tls_set_context(context)
    credentials = settings.mqtt_credentials()
    if credentials is not None:
        client.username_pw_set(*credentials)
    client.reconnect_delay_set(min_delay=1, max_delay=60)
    client.enable_logger(LOG)
    return client


def run(settings, context):
    try:
        import paho.mqtt.client as mqtt
    except ImportError:
        raise ValueError("Install python3-paho-mqtt with APT") from None
    client = create_mqtt_client(settings, context, mqtt)
    stopping = threading.Event()
    fatal = threading.Event()
    wake = threading.Event()
    pending = Outbox(settings.buffer_file)
    player = SpeechPlayer(settings)

    def stop(signum, frame):
        stopping.set()
        wake.set()

    def connected(c, userdata, flags, reason, *rest):
        if reason != 0:
            LOG.error("Broker rejected connection: %s", reason)
            return
        LOG.info("Connected to %s:%d via %s", settings.host, settings.port,
                 "WSS" if settings.transport == "websockets" else "MQTT/TLS")
        for topic in settings.topics:
            try:
                result, _ = c.subscribe(topic, qos=settings.qos)
                if result != mqtt.MQTT_ERR_SUCCESS:
                    LOG.error("Could not subscribe to %s (code %s)", topic, result)
            except ValueError as error:
                LOG.error("Invalid MQTT topic filter %s: %s", topic, error)

    def subscribed(c, userdata, mid, reasons, *rest):
        if any(getattr(r, "is_failure", False) or r == 128 for r in reasons):
            LOG.error("Broker rejected a subscription (mid=%d)", mid)
        else:
            LOG.info("Subscription confirmed (mid=%d)", mid)

    def received(c, userdata, msg):
        if stopping.is_set() or (settings.ignore_retained and msg.retain):
            return
        try:
            announcement = message_text(msg.payload, settings)
            if announcement:
                release = settings.schedule.release_day(datetime.now())
                limit = settings.buffer_size if release else settings.queue_size
                if not pending.add(announcement, release, limit):
                    LOG.warning("%s full; dropping incoming announcement",
                                "Quiet-hours buffer" if release else "Speech queue")
                wake.set()
        except sqlite3.Error:
            LOG.exception("Could not save announcement to local queue; stopping")
            fatal.set()
            stopping.set()
            wake.set()
        except (ValueError, UnicodeError) as error:
            # Don't leak JSON payloads or message contents into logs.
            LOG.warning("Ignoring invalid or oversized announcement (%s)", type(error).__name__)

    def failed(c, userdata):
        LOG.warning("MQTT connection attempt failed; retrying")

    def disconnected(c, userdata, *args):
        if not stopping.is_set():
            LOG.warning("MQTT disconnected; reconnecting automatically")

    client.on_connect = connected
    client.on_subscribe = subscribed
    client.on_message = received
    client.on_connect_fail = failed
    client.on_disconnect = disconnected
    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)
    try:
        LOG.info("Connecting to %s:%d via %s", settings.host, settings.port,
                 "WSS" if settings.transport == "websockets" else "MQTT/TLS")
        client.connect_async(settings.host, settings.port, keepalive=60)
        client.loop_start()
        LOG.info("Homefeed started")
        if not stopping.is_set():
            greet_on_startup(settings)
        while not stopping.is_set():
            wake.clear()
            now = datetime.now()
            release = settings.schedule.release_day(now)
            if release is not None:
                player.reset_batch()
                pending.defer_pending(release)
            else:
                item = pending.next(settings.schedule.due(now))
                if item is not None and not stopping.is_set():
                    # Recheck at playback time (including the evening boundary).
                    release = settings.schedule.release_day(datetime.now())
                    if release is not None:
                        player.reset_batch()
                        pending.defer_pending(release)
                        continue
                    item_id, announcement, buffered = item
                    success = player.play(announcement, buffered)
                    if success:
                        pending.remove(item_id)
                    elif not stopping.is_set():
                        LOG.warning("Announcement retained; retrying speech in 30 seconds")
                        stopping.wait(30)
                    continue
                player.reset_batch()
            wake.wait(1)
    finally:
        client.disconnect()
        client.loop_stop()
        pending.close()
        LOG.info("Homefeed stopped")
    return 1 if fatal.is_set() else 0


def prepare_publication(settings, text, topic=None):
    """Choose one concrete topic and prepare the receiver's expected payload."""
    if topic is None:
        topic = settings.publish_topic
        if not topic and len(settings.topics) == 1:
            topic = settings.topics[0]
    if not topic or any(char in topic for char in ("+", "#", "\x00")):
        raise ValueError("Set mqtt.publish_topic or --topic to one concrete MQTT topic (no wildcards)")
    if len(topic.encode("utf-8")) > 65535:
        raise ValueError("MQTT publish topic is too long")
    payload = (json.dumps({settings.json_field: text}, ensure_ascii=False)
               if settings.json_field else text).encode("utf-8")
    if not message_text(payload, settings):
        raise ValueError("Announcement must not be empty")
    return topic, payload


def publish_message(settings, context, mqtt, topic, payload, timeout=15):
    """Publish once, waiting for CONNACK and the MQTT publish completion."""
    # Do not disconnect the receiver by reusing its configured client ID.
    client = create_mqtt_client(settings, context, mqtt,
                                client_id="hfsend-" + uuid.uuid4().hex[:16],
                                clean_session=True)
    connack = []
    def connected(c, userdata, flags, reason, *rest):
        connack.append(reason)

    client.on_connect = connected
    deadline = time.monotonic() + timeout

    def wait_until(predicate, description):
        while not predicate():
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError("Timed out waiting for " + description)
            result = client.loop(timeout=min(1.0, remaining))
            if result != mqtt.MQTT_ERR_SUCCESS and not predicate():
                raise RuntimeError(f"MQTT connection lost while waiting for {description} (code {result})")

    try:
        # Paho 2.x supports a public connect_timeout; 1.x uses its own default.
        if hasattr(client, "connect_timeout"):
            client.connect_timeout = timeout
        result = client.connect(settings.host, settings.port, keepalive=60)
        if result != mqtt.MQTT_ERR_SUCCESS:
            raise RuntimeError(f"MQTT connection failed (code {result})")
        wait_until(lambda: bool(connack), "broker connection acknowledgement")
        if connack[0] != 0:
            raise RuntimeError(f"Broker rejected MQTT connection: {connack[0]}")
        if time.monotonic() >= deadline:
            raise TimeoutError("Timed out before publishing")
        info = client.publish(topic, payload, qos=settings.publish_qos, retain=False)
        if info.rc != mqtt.MQTT_ERR_SUCCESS:
            raise RuntimeError(f"MQTT publish failed (code {info.rc})")
        wait_until(info.is_published, "publish completion")
    finally:
        try:
            client.disconnect()
        except (OSError, RuntimeError):
            pass


def send_main(argv=None):
    parser = argparse.ArgumentParser(prog="homefeed-send",
                                     description="Publish one greeting to the Homefeed MQTT feed")
    parser.add_argument("--config", type=Path, default=config_path(),
                        help="configuration file (default: ~/.config/homefeed/config)")
    parser.add_argument("--topic", help="override mqtt.publish_topic or single subscription topic")
    parser.add_argument("--timeout", type=int, default=15,
                        help="connection/publish confirmation timeout in seconds (default: 15)")
    parser.add_argument("--version", action="version", version=VERSION)
    parser.add_argument("message", help="message to publish, quoted if it contains spaces")
    args = parser.parse_args(argv)
    if args.timeout < 1:
        parser.error("--timeout must be positive")
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
    try:
        settings = Settings(args.config, sender=True)
        topic, payload = prepare_publication(settings, args.message, args.topic)
        context = settings.tls_context(require_topics=False)
        try:
            import paho.mqtt.client as mqtt
        except ImportError:
            raise RuntimeError("Install python3-paho-mqtt with APT") from None
        publish_message(settings, context, mqtt, topic, payload, args.timeout)
        print(f"Published to {topic} (QoS {settings.publish_qos})")
        return 0
    except Exception as error:
        # Paho WebSocket/TLS exceptions vary by release. Report the actual
        # connection error rather than silently retrying an announcement.
        LOG.error("Send failed: %s", error)
        return 1


def main():
    parser = argparse.ArgumentParser(description="Homefeed — MQTT announcements aloud")
    parser.add_argument("--config", type=Path, default=config_path(), help="alternative configuration file")
    parser.add_argument("--version", action="version", version=VERSION)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--test-speech", metavar="TEXT", help="speak text without MQTT")
    mode.add_argument("--check-config", action="store_true", help="check settings and TLS files locally")
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
    try:
        settings = Settings(args.config)
        settings.check_speech()
        if args.test_speech is not None:
            return 0 if speak(args.test_speech, settings) else 1
        context = settings.tls_context()
        if args.check_config:
            LOG.info("Configuration, MQTT credentials and TLS files OK (broker not contacted)")
            return 0
        return run(settings, context)
    except (OSError, ValueError, LookupError, configparser.Error, sqlite3.Error) as error:
        LOG.error("%s", error)
        return 1


if __name__ == "__main__":
    if Path(sys.argv[0]).name == "homefeed-send":
        raise SystemExit(send_main())
    if sys.argv[1:2] == ["--send"]:
        raise SystemExit(send_main(sys.argv[2:]))
    raise SystemExit(main())
