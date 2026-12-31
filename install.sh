#!/bin/sh
set -eu
cd "$(dirname "$0")"
sender_only=false
case "${1:-}" in
    --system)
        [ "$#" -eq 1 ] || { echo "Usage: install.sh [--system|--sender]" >&2; exit 2; }
        exec /usr/bin/python3 ./system_install.py install ;;
    --sender)
        [ "$#" -eq 1 ] || { echo "Usage: install.sh [--system|--sender]" >&2; exit 2; }
        sender_only=true ;;
    -h|--help)
        printf '%s\n' "Usage: install.sh [--system|--sender]" "Default: install for current user." "With sudo --system: install dedicated system service." "With --sender: install only homefeed-send, no service."
        exit 0 ;;
    "") [ "$#" -eq 0 ] || exit 2 ;;
    *) echo "Usage: install.sh [--system|--sender]" >&2; exit 2 ;;
esac
config_dir="${XDG_CONFIG_HOME:-$HOME/.config}"
install -d "$HOME/.local/bin"
install -d -m 700 "$config_dir/homefeed"
install -m 755 homefeed.py "$HOME/.local/bin/homefeed-send"
install -m 755 uninstall.sh "$HOME/.local/bin/homefeed-uninstall"
if [ "$sender_only" = false ]; then
    install -d "$config_dir/systemd/user"
    install -m 755 homefeed.py "$HOME/.local/bin/homefeed"
    install -m 644 system/homefeed.service "$config_dir/systemd/user/homefeed.service"
    if [ ! -e "$config_dir/homefeed/station-chime.wav" ]; then
        install -m 644 media/station-chime.wav "$config_dir/homefeed/station-chime.wav"
    fi
fi
if [ ! -e "$config_dir/homefeed/config" ]; then
    if [ -f "$config_dir/homefeed/config.ini" ]; then
        install -m 600 "$config_dir/homefeed/config.ini" "$config_dir/homefeed/config"
        printf '%s\n' "Migrated existing settings to config (original retained)."
    else
        install -m 600 system/config.example "$config_dir/homefeed/config"
    fi
fi
if [ "$sender_only" = true ]; then
    printf '%s\n' "Homefeed sender installed." "Edit $config_dir/homefeed/config." "Run $HOME/.local/bin/homefeed-send --help."
    exit 0
fi
printf '%s\n' "Homefeed installed." "Edit $config_dir/homefeed/config." "Run $HOME/.local/bin/homefeed --check-config before starting the service."
