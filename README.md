# Homefeed 1.10

A lightweight Linux daemon that subscribes to MQTT topics over secure WebSockets (WSS) or direct TLS
(with client certificates and/or MQTT username/password) and speaks incoming messages sequentially. Python 3, Paho MQTT,
Festival and the Finnish Suopuhe voice; no pip or virtualenv. Both user and system service modes run unprivileged. The included homefeed-send
command lets you publish announcements from any Linux shell without a speech engine.

## About the code

100% vibe coded.

## Source tree

```text
homefeed.py
install.sh
uninstall.sh
system_install.py
media/
    station-chime.wav
system/
    config.example
    homefeed.service
    homefeed-system.service
tests/
    __init__.py
    homefeed.py
    sender.py
    speech_gain.py
    system_install.py
    tls_compatibility.py
    uninstall.py
.github/workflows/
    tests.yml
```

These subdirectories organize source files only. Installed configuration,
chime, service units, executable and buffered messages keep their existing
locations. The installers handle the source paths automatically.

## Install on Ubuntu or Debian

Install the dependencies from the extracted directory:

```sh
sudo apt update
sudo apt install python3 python3-paho-mqtt festival festvox-suopuhe-lj alsa-utils
```

On Ubuntu, the Suopuhe voice is in Universe. If necessary, enable Universe
with `sudo add-apt-repository universe` and update APT. The package above
installs the Finnish female voice (LJ).

Choose one installation mode. User mode is suitable for a regular desktop
account. System mode is recommended for unattended/headless hosts and
dedicated non-login service accounts.

### User installation (default)

```sh
./install.sh
```

The source file is `homefeed.py`. The installer copies it as the executable at `~/.local/bin/homefeed`, a user
systemd unit at `~/.config/systemd/user/homefeed.service`, and the default
config at `~/.config/homefeed/config` (honoring XDG_CONFIG_HOME), copied
from the bundled `system/config.example` on first install.
It also installs the MQTT publisher at `~/.local/bin/homefeed-send` and the uninstall helper at `~/.local/bin/homefeed-uninstall`.
It never overwrites an existing configuration and does not start the service.
If upgrading from the first release, the installer copies existing config.ini
settings to config if no config file exists yet, retaining the original.

### System installation

```sh
sudo ./install.sh --system
```

This installs a root-managed systemd service running as an unprivileged
`homefeed` account. The installer creates a dedicated system user with
`/usr/sbin/nologin` and a dedicated group if missing. An existing non-login
homefeed account is reused without changing its shell or home directory.
A conflicting interactive account or shared homefeed group is refused.
No login session, lingering, or sudo access for the service user is needed.

| File / directory | Purpose |
| --- | --- |
| `/usr/local/bin/homefeed` | Root-owned executable |
| `/usr/local/bin/homefeed-send` | Root-owned MQTT publisher |
| `/usr/local/bin/homefeed-uninstall` | Root-owned system uninstall helper |
| `/etc/homefeed/config` | Root-owned config, readable by the homefeed group |
| `/etc/homefeed/station-chime.wav` | Example WAV chime |
| `/var/lib/homefeed/buffer.sqlite3` | Persistent message buffer |
| `/etc/systemd/system/homefeed.service` | System service unit |

The service explicitly uses HOME=/var/lib/homefeed and XDG_STATE_HOME=/var/lib,
so the default state directory does not depend on the account's passwd home.
It has audio-group access only for the service through SupplementaryGroups,
a private temporary directory, read-only system directories and no new
privileges. It runs with no elevated Linux capabilities. The unit uses ALSA
directly; set a suitable audio_device (for example a plughw PCM listed by
aplay -L). Desktop PulseAudio/PipeWire output may require a separate user
session and is better suited to user mode.

The installer preserves existing system config, chime and buffer. It does
not start, enable or restart either service. Configure the system copy:

```sh
sudoedit /etc/homefeed/config
```

For certificate authentication, install the needed local files (omit those
not used by your config). Relative paths are resolved under /etc/homefeed:

```sh
sudo install -o root -g homefeed -m 0640 ca.pem client.crt client.key /etc/homefeed/
```

Use the same ownership and mode for any separate MQTT password file.
A system config or password file owned by root with mode 0600 is **not**
readable by the service; use root:homefeed and mode 0640. Restrict access
to the dedicated homefeed group. Do not copy secrets into Git.

Validate and start:

```sh
sudo -u homefeed -g homefeed /usr/local/bin/homefeed --config /etc/homefeed/config --check-config
sudo systemctl daemon-reload
sudo systemctl enable --now homefeed.service
sudo systemctl status homefeed.service
sudo journalctl -u homefeed.service -f
```

To test actual audio with the same account and audio group, without a
login shell or contacting MQTT:

```sh
sudo systemd-run --wait --pipe --collect \
    -p User=homefeed -p Group=homefeed -p SupplementaryGroups=audio \
    --setenv=HOME=/var/lib/homefeed --setenv=XDG_STATE_HOME=/var/lib \
    /usr/local/bin/homefeed --config /etc/homefeed/config --test-speech "Halojata halloo"
```

When upgrading from a user installation, stop and disable the old user
service first (or stop a manually running Homefeed instance). If necessary,
an administrator can target its running user manager with
`sudo systemctl --user --machine=homefeed@.host disable --now homefeed.service`.
Do not run both modes on the same MQTT feed. Existing user settings and data
are not automatically migrated: copy the desired config, chime and local
credential files into /etc/homefeed with root:homefeed ownership and mode 0640,
review absolute/custom paths, and copy any old buffer database into
/var/lib/homefeed/buffer.sqlite3 **after** the old instance stops cleanly.
Keep backups and give the buffer homefeed:homefeed ownership and mode 0600.
Do not overwrite an existing system buffer with another buffer. A custom
buffer_file in the config must be writable by the service and its parent
directory accessible. The service uses its own HOME, so review any custom
Festival user configuration too.

For future updates rerun `sudo ./install.sh --system`, then
`sudo systemctl daemon-reload && sudo systemctl restart homefeed.service`.

### Audio permissions (user mode)

On many Linux systems, especially headless installations and systems using
direct ALSA playback, the user running Homefeed must be a member of the
`audio` group to access the sound device. Desktop sessions may already
grant audio access without this group.

Check the current user's group membership:

```sh
id -nG
```

If necessary, add the user running Homefeed to the audio group (run this
while logged in as that user):

```sh
sudo usermod -aG audio "$USER"
```

Log out completely and log back in (or reboot) for the new group
membership to take effect. For a lingering systemd user service, a reboot
also ensures the user service manager picks up the new membership.
The user installer does not change group membership automatically. In system mode the unit grants supplementary audio access.

## Uninstall

### System mode

```sh
sudo /usr/local/bin/homefeed-uninstall
# or from the source directory:
sudo ./uninstall.sh --system
```

The system service is stopped and disabled before removal. If the system
manager is unavailable or stopping/disabling fails, removal is refused.
The configuration, certificates, chime, persistent buffer and dedicated
account/group are retained for reinstallation. To explicitly delete
the system config and default state too, back them up first and use:

```sh
sudo ./uninstall.sh --system --purge
# or sudo /usr/local/bin/homefeed-uninstall --purge
```

Purge does not remove the account/group or follow external paths from the
configuration. User-mode files and external dependencies are untouched.

### User mode

Run the installed uninstall command as your regular user (no sudo):

```sh
~/.local/bin/homefeed-uninstall
```

Alternatively run `./uninstall.sh` from the extracted source directory.
This also works for earlier versions of Homefeed. It stops and disables
the systemd user service when the user manager is accessible, removes
the receiver and sender executables, the unit and the installed uninstall helper. Configuration,
certificates, the chime and buffered messages are preserved so you can
reinstall without losing settings.

For a **complete purge**, including the contents of the Homefeed config
and default state directories, use:

```sh
./uninstall.sh --purge
```

Or use `~/.local/bin/homefeed-uninstall --purge` before uninstalling.
This permanently deletes the configuration, local certificate/key files,
the example or customized chime and pending announcements in those directories.
Back them up first if needed. It respects XDG_CONFIG_HOME and XDG_STATE_HOME
and never deletes certificate files or a custom buffer database stored
outside the Homefeed directories. External dependencies installed via APT
are left alone. No other user services are modified.

If the systemd user manager is unavailable, normal uninstall removes the
unit and default enablement link offline but cannot guarantee a running
service has stopped. Purge is refused in that case; stop any manually
running Homefeed process before uninstalling or purging.

### Sender only

To remove only the user-installed publisher, without touching the service
or credentials:

```sh
~/.local/bin/homefeed-uninstall --sender
```

## Send announcements from the shell

The normal receiver installations already include `homefeed-send`. To
install only the publisher on another Ubuntu/Debian machine, run from
the source directory as your regular user:

```sh
sudo apt install python3 python3-paho-mqtt
./install.sh --sender
```

This installs the command in `~/.local/bin` and creates the config from
`system/config.example` if missing. No Festival, Suopuhe, audio device,
systemd service or message buffer is needed on the sending machine.

Edit `~/.config/homefeed/config` (or the equivalent XDG config location).
For a sender-only configuration, only the MQTT section is required:

```ini
[mqtt]
host = mqtt.example.net
transport = websockets
port = 8886
websocket_path = /mqtt
publish_topic = home/feed
publish_qos = 1
ca_file = ca.pem
cert_file = sender.crt
key_file = sender.key
username = homefeed-publisher
password_file = sender.password
tls_strict = true
json_field =
```

Use the CA trusted for the broker, a client certificate and key if the
broker requires them, and MQTT credentials authorized to publish to the
topic. Prefer a separate publisher identity with a write-only ACL for the
announcement topic rather than copying the receiver's private key or
password. Certificate and password file paths above are relative to the
config directory. Restrict key and password files to mode 600. For the
legacy CA compatibility option see the TLS section below.

Then send a message:

```sh
homefeed-send "Hello everyone at home"
homefeed-send "Hyvää huomenta!"
homefeed-send --topic home/feed "Dinner is ready"
```

If `~/.local/bin` is not on PATH, invoke `~/.local/bin/homefeed-send`.
For a different config, use `homefeed-send --config /path/to/config "Hello"`.
The root-managed system installation provides the same command in
`/usr/local/bin`; an authorized user with access to the config and keys
can specify `--config /etc/homefeed/config`. A separate user publisher
config is preferable if the system receiver has read-only MQTT access.
You can also run `python3 homefeed.py --send "Hello"` from the source.

The sender chooses the topic from `--topic`, then `publish_topic`, then
a single concrete `topics` entry. Multiple subscription filters or
wildcards require an explicit publish topic. If `json_field` is set,
the sender creates a matching JSON payload automatically; otherwise it
publishes plain UTF-8. Its own unique MQTT client ID and clean session
avoid disconnecting the receiver. Messages are never retained.
The default publish QoS is 1, so success means the broker acknowledged
the publish, not that anyone heard it. The receiving Homefeed applies
its normal quiet hours, buffer, prefix and speech settings.

The command exits after confirmation, or returns a nonzero exit status
and reports an error. `--timeout 30` changes the default 15-second
confirmation deadline (older Paho versions use their own socket connect
timeout). The sender does not automatically retry on ambiguous failure;
a message might have reached the broker even if confirmation was lost.
Use `--help` for options.

## Configure

Edit `~/.config/homefeed/config` (user mode) or `/etc/homefeed/config` (system mode). The examples below use user-mode paths and permissions; for system mode use the ownership/permissions documented under System installation:

```ini
[mqtt]
host = mqtt.example.net
transport = websockets
port = 8886
websocket_path = /mqtt
topics = home/feed
ca_file = ca.pem
tls_strict = true
cert_file = client.crt
key_file = client.key
username =
password =
password_file =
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
hostname are always validated and TLS 1.2 or newer is required. The broker
must trust the client certificate (if configured) and authorize
subscriptions to the specified topic(s). Do not use the literal example
hostname unless it is your actual broker. An encrypted private key can be
unlocked using HOMEFEED_KEY_PASSWORD in the program environment; don't put
passwords on command lines. An ordinary permission-protected unencrypted
client key is simpler for an unattended service.

### TLS compatibility with legacy private CAs

Homefeed 1.8 explicitly enables strict X.509 verification on all supported
Python versions by default (Python 3.13 already enables it by default).
Some older private CA certificates lack standards-required extensions,
such as Key Usage, and can be rejected despite working with curl or older
Python versions. For example, the connection can fail with:

```text
CERTIFICATE_VERIFY_FAILED: CA cert does not include key usage extension
```

The preferred solution is to reissue the CA certificate with compliant
extensions and update the trust chain as needed. If you control and trust
the legacy private CA and cannot replace it yet, opt into compatibility
mode in the existing [mqtt] section:

```ini
tls_strict = false
```

This clears only OpenSSL's VERIFY_X509_STRICT flag. The broker certificate
chain is still verified against the configured CA/system trust store,
hostname verification stays on, TLS 1.2+ is required, and client
certificate/username/password authentication is unchanged. There is no
automatic retry with weakened verification. The setting applies to both
secure WebSockets and direct MQTT/TLS, and a warning is logged when used.
Restore tls_strict = true once the CA has been corrected.

See https://docs.python.org/3.13/library/ssl.html#ssl.create_default_context
for Python's strict verification policy.

## MQTT transport: secure WebSockets or direct TLS

Homefeed 1.7 defaults to MQTT over secure WebSockets (WSS), on port 8886
with URL path /mqtt. The equivalent endpoint is
`wss://mqtt.example.net:8886/mqtt`. Specify the hostname only in host;
do not include wss://, a port or the URL path in that setting.

The Mosquitto broker or its TLS reverse proxy must expose a compatible
WebSocket listener at the specified port and path. For example, a
TLS-enabled native Mosquitto listener uses these settings on the **broker**,
in addition to its authentication/ACL configuration:

```conf
listener 8886
protocol websockets
certfile /path/to/server-cert.pem
keyfile /path/to/server-key.pem
```

This is an illustrative listener fragment, not a complete broker config.
Keep the existing authentication policy and access controls. If the broker
requires mutual TLS, retain its client CA and require_certificate settings
and Homefeed's client certificate/key. See
https://mosquitto.org/man/mosquitto-conf-5.html for broker configuration.

To use a different WebSocket endpoint (e.g. behind a reverse proxy), change
port and websocket_path as needed. For example, port 443 and /mqtt.
TLS 1.2+, certificate validation, client certificates and MQTT credentials
work with both transports. No plaintext transport is supported.

For a conventional MQTT/TLS listener instead:

```ini
transport = tcp
port = 8883
```

When port is omitted it defaults to 8886 for websockets or 8883 for tcp.
If transport is omitted it defaults to websockets. **Upgrading from 1.6
or earlier:** the installer preserves your existing config, including any
explicit port. To switch to WSS, set transport = websockets and port = 8886
(or the actual listener port) in the existing [mqtt] section. To continue
using your old direct TLS listener, explicitly set transport = tcp and
retain its configured port. There is no automatic transport fallback.

## Mosquitto username/password authentication

If Mosquitto requires MQTT credentials, set these in the existing `[mqtt]`
section:

```ini
username = homefeed
password = your-broker-password
```

Leave cert_file and key_file configured if the broker also requires a
client certificate. If the broker uses MQTT username/password over TLS
without requiring a client certificate, set both cert_file and key_file
to empty values. Keep ca_file configured for a private CA or leave it
empty to use the system trust store. TLS is never disabled.

For certificate-only authentication, leave username, password and
password_file blank. Password-only authentication without a username
is not supported; username/password must be configured together.

For better secret handling, use a separate client-side plaintext file
instead of putting the actual password in config:

```ini
username = homefeed
password =
password_file = mqtt-password
```

Create `~/.config/homefeed/mqtt-password` with the actual password as a
single UTF-8 line, using your text editor, then restrict its permissions:

```sh
chmod 600 ~/.config/homefeed/config ~/.config/homefeed/mqtt-password
```

Do not point password_file at the broker's hashed password database.
It is a client-side file, relative to config unless absolute. Never commit
it or an actual config containing credentials to Git. The MQTT password
is separate from HOMEFEED_KEY_PASSWORD, which unlocks an encrypted TLS key.
Config validation checks the credential settings and files without connecting.

For Mosquitto listeners using both client certificates and credentials,
the broker must be configured to validate the MQTT login rather than
automatically map certificate identity to the username. In particular,
if use_identity_as_username or use_subject_as_username is enabled,
Mosquitto uses the certificate identity instead. Follow your broker's
authentication and ACL configuration; do not weaken TLS to fix a login error.
See https://mosquitto.org/documentation/authentication-methods/ and
https://mosquitto.org/man/mosquitto-conf-5.html.

Restart Homefeed after editing credentials (in system mode use `sudo systemctl restart homefeed.service` and `sudo journalctl -u homefeed.service -f`):

```sh
systemctl --user restart homefeed.service
journalctl --user -u homefeed.service -f
```

## Audio device and startup greeting

New optional settings in the `[speech]` section:

```ini
audio_device =
speech_gain_db = 0
wave_command = text2wave -eval "(language_finnish)" -otype riff
startup_greeting_enabled = true
startup_greeting = Homefeed version {version} activated.
startup_greeting_during_quiet_hours = false
```

With a blank audio_device and zero speech gain, Homefeed uses the configured speech command
(the default Festival setup controls playback itself) with text on stdin.
To route
all announcements and the greeting to a specific ALSA output, install the
optional playback utility:

```sh
sudo apt install alsa-utils
aplay -L
```

Select a PCM name printed by aplay, for example:

```ini
audio_device = plughw:CARD=USB,DEV=0
```

The example is illustrative; use your own device name. `audio_device =
default` explicitly selects the ALSA default PCM. A plughw PCM is often
more convenient than raw hw because it can perform format conversion.
When audio_device is nonempty or speech_gain_db is nonzero, Homefeed uses wave_command instead of
command: the former must read text from stdin in the configured encoding
and output PCM RIFF/WAV on stdout. Homefeed 1.5.2 captures the WAV in a
private seekable temporary stream because text2wave must seek back to
update the WAV header. It validates that the WAV contains audio frames,
rewinds it and plays it with aplay -D on the chosen device. No shell is
invoked. The same timeout covers synthesis and playback. The WAV stream
is closed automatically and no temporary text file is needed.
For an alternative voice using eSpeak NG, set wave_command to
`espeak-ng -v fi --stdin --stdout` and encoding to utf-8.
The service needs access to the chosen audio device; system mode grants audio-group access via its unit.

Test through the selected output with:
```sh
~/.local/bin/homefeed --test-speech "Hyvää huomenta."
```

### Speech volume (Festival / Suopuhe)

If the chime is loud but synthesized speech is quiet, adjust only speech
in the existing `[speech]` section:

```ini
speech_gain_db = 9
```

Start at 6 dB (about twice the waveform amplitude) or 9 dB (about 2.8
times). Values from -30 to +30 dB are accepted; 0 preserves the old
behavior. Homefeed applies digital gain to the synthesized 16-bit PCM
WAV, limiting the gain to prevent digital clipping. This affects spoken
prefixes, greetings, live announcements and buffered messages, but never
the WAV chime. Peak limiting means the actual gain can be less than the
requested setting if the waveform already has loud peaks. No extra
Python packages or audio processing tools are required.

Nonzero gain requires the configured wave_command (Festival text2wave
by default) to output 16-bit PCM and uses aplay from alsa-utils, even if
audio_device is blank (then the ALSA default PCM is used). The existing
direct Festival command is used when both audio_device and gain are
zero/blank. If a custom speech engine is configured, configure its
matching wave_command before enabling gain. Keep the text2wave command
at its normal scale when using this setting; do not amplify twice.

Test speech at a comfortable speaker volume before changing the service
configuration. On a system installation:

```sh
sudo systemd-run --wait --pipe --collect \
    -p User=homefeed -p Group=homefeed -p SupplementaryGroups=audio \
    --setenv=HOME=/var/lib/homefeed --setenv=XDG_STATE_HOME=/var/lib \
    /usr/local/bin/homefeed --config /etc/homefeed/config --test-speech "Hyvää huomenta!"
sudo systemctl restart homefeed.service
```

When the service starts, it speaks the configured greeting once, before
any queued message, without the ATTENTION prefix. The literal token
{version} is replaced with the running version automatically; MQTT
connection or reconnection is not the trigger. By default, the greeting
is skipped during quiet hours (not buffered). To allow it at night,
set startup_greeting_during_quiet_hours = true. To disable it completely
set startup_greeting_enabled = false; an empty greeting also disables it.
A failed greeting is logged but does not stop normal message processing.
The ordinary test-speech and check-config commands do not trigger it.

If upgrading, add the desired settings to the existing [speech] section;
missing settings use the defaults, and the installer preserves your config.

## Speech prefix

The `[speech]` section of `system/config.example` contains:

```ini
prefix = ATTENTION:
```

By default, each normal announcement begins with "ATTENTION: " followed
by its text. Homefeed adds one separating space automatically. Replace
the prefix with any phrase (for example `prefix = Huomio!`) or leave it
empty (`prefix =`) to disable it.

When deferred announcements become due, the prefix is added to the first
message only; subsequent messages in that buffered playback batch are
spoken without a prefix. A new batch after a restart or an interruption
by quiet hours gets its own prefix. Empty buffers produce no announcement.
The prefix is used by `--test-speech` as well. If an existing config has
no prefix setting, the default is applied without editing the file.

### Optional WAV announcement chime

Instead of saying the text prefix, Homefeed can play a short alert sound,
just like a public-address announcement. An original example chime,
`media/station-chime.wav`, is included and installed alongside your config
without overwriting an existing file of the same name.

Install the playback utility if it is not already present:

```sh
sudo apt install alsa-utils
```

Add the following to the existing `[speech]` section:

```ini
prefix = ATTENTION:
prefix_wav = station-chime.wav
```

When prefix_wav is nonempty, it takes precedence over prefix. Use any
readable RIFF/WAV supported by aplay, with a path relative to the config
directory or an absolute path. An invalid or missing file is reported
during configuration validation. If playback fails at runtime, Homefeed
logs a warning and falls back to the spoken prefix if one is configured.

The chime plays once per normal announcement and once before a buffered
batch, never before the startup greeting. It uses audio_device if set
or the default ALSA PCM otherwise, and completes before speech starts.
Set audio_device = default if you want both speech and chime explicitly
routed through the default ALSA PCM. Chime playback has its own timeout
using the existing timeout setting. To return to the spoken prefix,
set prefix_wav = (empty); to disable both, leave prefix and prefix_wav
empty. Test with:

```sh
~/.local/bin/homefeed --test-speech "Ovikello soi."
```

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
played one at a time in arrival order, grouped together ahead of waiting
normal messages. The speech prefix is spoken only at the start of this batch.
An announcement already in progress at quiet start may finish.

Each day's buffer read time must be at or after quiet_end and strictly
before quiet_start. Overnight quiet hours are supported; disabled scheduling
releases all held messages at once, sequentially. If Homefeed is offline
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

Publish a UTF-8 message using the bundled publisher and authorized credentials:

```sh
homefeed-send "Ovikello soi."
```

Alternatively use another authorized publisher. The publisher may use any listener on the same broker with
permission to publish on the topic. For example, for a separate direct
MQTT/TLS certificate-only listener (not the WSS port), if mosquitto-clients
is installed and the certificate is permitted to publish:

```sh
mosquitto_pub -h mqtt.example.net -p 8883 \
    --cafile ~/.config/homefeed/ca.pem \
    --cert ~/.config/homefeed/client.crt \
    --key ~/.config/homefeed/client.key \
    -t home/feed -q 1 -m "Ovikello soi."
```

If the listener requires MQTT credentials, use an authorized publisher with
those credentials configured securely as well. If the server only exposes
WSS, use a publisher supporting secure MQTT WebSockets and configure its
port, path, TLS and credentials accordingly.

### Troubleshooting: chime plays but speech is silent

If audio_device is set or speech_gain_db is nonzero, Homefeed uses text2wave + aplay rather than
Festival's own playback. Versions before 1.5.2 captured text2wave's
output using a pipe; the WAV header could remain empty because text2wave
could not seek back to update it. Upgrade to 1.5.2 and use these settings
in the existing [speech] section (substitute your actual ALSA PCM):

```ini
command = festival --tts --language finnish
command_input = stdin
encoding = iso-8859-1
audio_device = plughw:CARD=USB,DEV=0
wave_command = text2wave -eval "(language_finnish)" -otype riff
```

Run `~/.local/bin/homefeed --test-speech "Halojata halloo"` again.
If playback still fails, test synthesis and playback independently
using a seekable WAV file and the same device:

```sh
tmp=$(mktemp --suffix=.wav)
printf '%s\n' 'Halojata halloo' | iconv -f UTF-8 -t ISO-8859-1 |
    text2wave -eval '(language_finnish)' -otype riff > "$tmp"
aplay -D plughw:CARD=USB,DEV=0 "$tmp"
rm -f -- "$tmp"
```

Use a PCM listed by aplay -L. Prefer plughw over hw if raw hardware
does not support the synthesized speech's sample rate or channels.
If necessary, temporarily clear audio_device and set speech_gain_db = 0 to isolate the problem.
Direct Festival playback uses stdin by default again; command_input =
file remains an optional fallback if a real text filename is needed.
Existing command_input = auto is accepted as stdin.

## Background operation

For system mode use the root-managed commands from System installation
(without --user). The following commands apply to user mode only.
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

- `transport`: websockets (default, always WSS) or tcp (direct MQTT/TLS).
- `port`: broker listener port; defaults to 8886 for websockets, 8883 for tcp.
- `websocket_path`: WebSocket URL path, default /mqtt; ignored for tcp.
- `tls_strict`: strict X.509 validation (true by default). False allows
  traffic with trusted legacy CA certificates that fail strict checks,
  without disabling CA or hostname verification.
- `topics`: one topic/filter per line, indented continuation lines;
  standard MQTT + and # wildcards are supported.
- `publish_topic`: concrete destination for homefeed-send; blank falls back to
  a single concrete subscription topic.
- `publish_qos`: sender QoS (0, 1 or 2), default 1; never retained.
- `username`, `password`: optional MQTT login credentials (use both).
- `password_file`: optional path to a private plaintext client password file instead of the password setting.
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
- `command`: direct speech synthesizer executable and arguments; no shell,
  pipes or redirections. Default: `festival --tts --language finnish`.
- `command_input`: direct speech input method, default stdin. Set file
  to append a private temporary text filename as the final argument.
  Existing auto is an alias for stdin. Applies when audio_device is blank and speech_gain_db is zero.
- `encoding`: ISO-8859-1 for Suopuhe, which preserves Finnish accents.
  Unsupported characters are replaced with question marks.
  For an alternative Finnish voice, install `espeak-ng` and set
  `command = espeak-ng -v fi --stdin` and `encoding = utf-8`.
- `audio_device`: ALSA PCM name (blank with zero gain preserves direct speech playback).
- `speech_gain_db`: speech-only digital gain in dB (-30 to 30), default 0.
  Nonzero requires 16-bit PCM WAV output and uses aplay; peak-limited.
- `wave_command`: text-to-WAV command for explicit ALSA output or speech gain.
- `startup_greeting_enabled`: true by default, false disables the greeting.
- `startup_greeting`: greeting text, with {version} replaced automatically.
- `startup_greeting_during_quiet_hours`: false by default; true overrides quiet hours for startup only.
- `prefix`: announcement prefix (default ATTENTION:); blank disables the spoken prefix.
- `prefix_wav`: optional WAV path taking priority over spoken prefix; blank disables the chime.
- `queue_size`: waiting announcement limit; incoming announcements beyond
  the limit are dropped and logged rather than blocking MQTT.
- `max_chars`: messages above this character limit (or 64 KiB of input)
  are rejected; empty or invalid UTF-8 messages are ignored.
- `timeout`: maximum runtime per speech process in seconds.

Speech is a single process at a time; MQTT stays active in a network thread
during playback. Reconnect uses exponential backoff and resubscribes on
connection. Message contents are not logged by Homefeed. Do not allow
untrusted publishers on the announcement topics.

## Delivery semantics and limitations

MQTT is a publish/subscribe protocol, not a transactional speech queue.
The default is intended for ordinary domestic announcements, not critical
alarms: MQTT acknowledgments are independent of playback, and QoS 1 messages
can be duplicated. The local queue survives restart, but messages arriving
when Homefeed is offline depend on the broker session, and messages above
the configured capacity are dropped. Failed speech is retried after 30
seconds rather than discarded; a repeatedly failing message can delay
later messages. A currently running announcement may finish or be terminated
by systemd's stop timeout. If interrupted before its successful playback
is committed, it can be repeated after restart. Exactly-once speech is
not guaranteed. No extra application-level MQTT acknowledgment is sent.

## Development

```sh
python3 -m unittest discover -v
```

Tests are discovered through the tests package even though module
filenames do not begin with test_. To run just one module, use for example
`python3 -m unittest tests.tls_compatibility -v`.

These tests do not need a broker, sound device or installed speech engine.
The GitHub Actions workflow verifies the source, runs the full unit test
suite, and smoke-tests installation and uninstallation on Ubuntu 22.04 and 24.04 on pushes
and pull requests, or when started manually.

See also:
- https://eclipse.dev/paho/clients/python/docs/
- https://sources.debian.org/src/festvox-suopuhe-lj/1.0g-20051204-5/debian/festvox-suopuhe-common.README.Debian/
