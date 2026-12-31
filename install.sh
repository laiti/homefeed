#!/bin/sh
set -eu
cd "$(dirname "$0")"
case "${1:-}" in
    --system)
        [ "$#" -eq 1 ] || { echo "Usage: install.sh [--system]" >&2; exit 2; }
        exec /usr/bin/python3 ./system_install.py install ;;
    -h|--help)
        printf '%s\n' "Usage: install.sh [--system]" "Default: install for current user." "With sudo --system: install dedicated system service."
        exit 0 ;;
    "") [ "$#" -eq 0 ] || exit 2 ;;
    *) echo "Usage: install.sh [--system]" >&2; exit 2 ;;
esac
config_dir="${XDG_CONFIG_HOME:-$HOME/.config}"
install -d "$HOME/.local/bin" "$config_dir/systemd/user"
install -d -m 700 "$config_dir/homefeed"
install -m 755 homefeed.py "$HOME/.local/bin/homefeed"
install -m 755 uninstall.sh "$HOME/.local/bin/homefeed-uninstall"
install -m 644 system/homefeed.service "$config_dir/systemd/user/homefeed.service"
if [ ! -e "$config_dir/homefeed/station-chime.wav" ]; then
    install -m 644 media/station-chime.wav "$config_dir/homefeed/station-chime.wav"
fi
if [ ! -e "$config_dir/homefeed/config" ]; then
    if [ -f "$config_dir/homefeed/config.ini" ]; then
        install -m 600 "$config_dir/homefeed/config.ini" "$config_dir/homefeed/config"
        printf '%s\n' "Migrated existing settings to config (original retained)."
    else
        install -m 600 system/config.example "$config_dir/homefeed/config"
    fi
fi
printf '%s\n' "Homefeed installed." "Edit $config_dir/homefeed/config." "Run $HOME/.local/bin/homefeed --check-config before starting the service."
