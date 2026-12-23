# Home feed

A lightweight Linux daemon that subscribes to MQTT topics over mutual TLS
(mTLS) and speaks incoming messages sequentially. Python 3, Paho MQTT,
Festival and the Finnish Suopuhe voice; no pip, virtualenv or root service.

100% vibe coded.

## Install on Ubuntu or Debian

From the extracted directory:

```sh
sudo apt update
sudo apt install python3 python3-paho-mqtt festival festvox-suopuhe-lj
./install.sh
```

On Ubuntu, the Suopuhe voice is in Universe. If necessary, enable Universe
with `sudo add-apt-repository universe` and update APT. The package above
installs the Finnish female voice (LJ).

The installer places the executable at `~/.local/bin/homefeed`, a user
systemd unit at `~/.config/systemd/user/homefeed.service`, and the default
config at `~/.config/homefeed/config` (honoring XDG_CONFIG_HOME).
It never overwrites an existing configuration and does not start the service.
If upgrading from the first release, the installer copies existing config.ini
settings to config if no config file exists yet, retaining the original.

## Configure

Edit `~/.config/homefeed/config`:

```ini
[mqtt]
host = mqtt.example.net
port = 8883
topics = home/feed
ca_file = ca.pem
cert_file = client.crt
key_file = client.key
qos = 1
```

Replace the example broker and topic with real values. The supplied config
also includes the optional settings, speech section and schedule section.

Copy the PEM CA certificate, PEM client certificate (including any necessary
intermediate certificates), and private key into the configuration directory
(or set absolute paths to existing files). Keep the key private:

```sh
chmod 600 ~/.config/homefeed/client.key
```

A blank ca_file uses the system trust store. The server certificate and
hostname are always validated; TLS 1.2 or newer and a client certificate
are required. The broker must trust the client certificate and authorize
subscriptions to the specified topic(s). Do not use the literal example
hostname unless it is your actual broker. An encrypted private key can be
unlocked using HOMEFEED_KEY_PASSWORD in the program environment; don't put
passwords on command lines. An ordinary permission-protected unencrypted
client key is simpler for an unattended service.

## Quiet hours and deferred announcements

The following settings are included in fresh installations. For an existing
config file, append the section below to customize the built-in defaults.

```ini
[schedule]
enabled = true
weekday_quiet_start = 22:00
weekday_quiet_end = 08:00
weekday_buffer_read = 08:00
weekend_quiet_start = 22:00
weekend_quiet_end = 09:00
weekend_buffer_read = 09:00
buffer_size = 1000
buffer_file =
```

All times use the Linux system's local clock and 24-hour HH:MM format.
The quiet start belongs to the evening's calendar day, and the quiet end
and buffer read time belong to the following morning's calendar day.
Thus Friday 22:00 through Saturday 09:00 is quiet, as is Sunday 22:00
through Monday 08:00.

During quiet hours messages are saved, not spoken. Set the buffer read time
to a later hour (for example 10:00) to hold those messages until then.
Newly received messages outside quiet hours are spoken without waiting for
the buffer read time. When the saved messages become eligible, they are
played one at a time in arrival order, ahead of later waiting messages.
An announcement already in progress at quiet start may finish.

Each day's buffer read time must be at or after quiet_end and strictly
before quiet_start. Overnight quiet hours are supported; disabled scheduling
releases all held messages at once, sequentially. If Home feed is offline
at the read time, due messages are played at the next non-quiet opportunity,
even after a restart. Changed read times apply to any messages due that day.

The SQLite queue is stored in
`~/.local/state/homefeed/buffer.sqlite3` by default (honoring XDG_STATE_HOME).
Both immediate and deferred announcements are persisted, and successful
playback removes them. SQLite is included in Python, so no additional
packages are needed. A custom buffer_file may be absolute or relative to
the config directory. Keep this file private: it contains announcement text.
Only one instance can use a buffer file at a time.

The buffer_size setting limits deferred messages (default 1000); when
full, new deferred messages are dropped with a log warning. A pending
daytime backlog transferred at quiet start is retained even if this would
temporarily exceed the buffer limit. The regular queue_size remains the
limit for immediate messages (default 100).

`--test-speech` intentionally bypasses the scheduler for manual audio tests.
To test MQTT without waiting for a quiet period to end, set
`enabled = false` temporarily and restart the service.

## Test

```sh
~/.local/bin/homefeed --test-speech "Hyvää huomenta! Ulkona sataa lunta."
~/.local/bin/homefeed --check-config
~/.local/bin/homefeed
```

The first command tests local audio without needing certificates or MQTT.
The second validates the config and reads the TLS files (it does not contact
the broker). The third runs in the foreground; stop with Ctrl+C.

Publish a UTF-8 message to the configured MQTT topic, e.g. using an authorized
publisher. If you have mosquitto-clients installed, a test using your client
certificate (only if it is permitted to publish) is:

```sh
mosquitto_pub -h mqtt.example.net -p 8883 \
    --cafile ~/.config/homefeed/ca.pem \
    --cert ~/.config/homefeed/client.crt \
    --key ~/.config/homefeed/client.key \
    -t home/feed -q 1 -m "Ovikello soi."
```

## Background operation

Once foreground tests work:

```sh
systemctl --user daemon-reload
systemctl --user enable --now homefeed.service
systemctl --user status homefeed.service
journalctl --user -u homefeed.service -f
```

After changing the config or certificates, run:

```sh
systemctl --user restart homefeed.service
```

Stop and disable with `systemctl --user disable --now homefeed.service`.
The user service normally starts with the user's systemd session. To run
even without login, consider `loginctl enable-linger "$USER"` (may require
admin authorization). Audio still needs to be accessible to that user; on
desktop environments PipeWire/PulseAudio may require a running audio session.
If Festival audio fails, test its playback from the terminal under the same
user first. No additional audio server is configured by the installer.

## Configuration reference

- `topics`: one topic/filter per line, indented continuation lines;
  standard MQTT + and # wildcards are supported.
- `client_id`: blank uses homefeed-<hostname>; a stable unique ID is important
  for persistent sessions.
- `clean_session`: true by default, so old offline messages are not saved
  by the broker for this subscription. False requests a persistent MQTT
  3.1.1 session; offline QoS 1/2 delivery depends on the broker.
- `ignore_retained`: true prevents retained replay announcements.
- `qos`: requested subscription QoS (0, 1 or 2), default 1.
- `json_field`: blank expects plain UTF-8. Set to a top-level string field
  name (e.g. message) for JSON payloads such as
  `{"message":"Pesukone on valmis."}`.
- `command`: speech synthesizer command accepting stdin; no shell, pipes
  or redirections. Set executable and arguments here.
- `encoding`: ISO-8859-1 for Suopuhe, which preserves Finnish accents.
  Unsupported characters are replaced with question marks.
  For an alternative Finnish voice, install `espeak-ng` and set
  `command = espeak-ng -v fi --stdin` and `encoding = utf-8`.
- `queue_size`: waiting announcement limit; incoming announcements beyond
  the limit are dropped and logged rather than blocking MQTT.
- `max_chars`: messages above this character limit (or 64 KiB of input)
  are rejected; empty or invalid UTF-8 messages are ignored.
- `timeout`: maximum runtime per speech process in seconds.

Speech is a single process at a time; MQTT stays active in a network thread
during playback. Reconnect uses exponential backoff and resubscribes on
connection. Message contents are not logged by Home feed. Do not allow
untrusted publishers on the announcement topics.

## Delivery semantics and limitations

MQTT is a publish/subscribe protocol, not a transactional speech queue.
The default is intended for ordinary domestic announcements, not critical
alarms: MQTT acknowledgments are independent of playback, and QoS 1 messages
can be duplicated. The local queue survives restart, but messages arriving
when Home feed is offline depend on the broker session, and messages above
the configured capacity are dropped. Failed speech is retried after 30
seconds rather than discarded; a repeatedly failing message can delay
later messages. A currently running announcement may finish or be terminated
by systemd's stop timeout. If interrupted before its successful playback
is committed, it can be repeated after restart. Exactly-once speech is
not guaranteed. No extra application-level MQTT acknowledgment is sent.

## Development

```sh
python3 -m unittest -v test_homefeed
```

These tests do not need a broker or installed speech engine. See also:
- https://eclipse.dev/paho/clients/python/docs/
- https://sources.debian.org/src/festvox-suopuhe-lj/1.0g-20051204-5/debian/festvox-suopuhe-common.README.Debian/
