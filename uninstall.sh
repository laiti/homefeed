#!/bin/sh
set -eu

usage() {
    printf '%s\n' "Usage: uninstall.sh [--system] [--purge] or uninstall.sh --sender" \
        "Remove the current user's Homefeed executable and systemd user unit." \
        "  --system  Remove the system service instead (requires sudo)." \
        "  --sender  Remove only the user sender; preserve credentials and other data." \
        "  --purge   Also delete Homefeed's config, certificates, chime and default state directory."
}

# The installed system helper is a separate root-owned Python executable.
# This source wrapper accepts --system first and forwards remaining options.
if [ "${1:-}" = "--system" ]; then
    shift
    exec /usr/bin/python3 "$(dirname "$0")/system_install.py" uninstall "$@"
fi

if [ "${1:-}" = "--sender" ]; then
    [ "$#" -eq 1 ] || { usage >&2; exit 2; }
    : "${HOME:?HOME must be set}"
    case "$HOME" in /*) ;; *) echo "HOME must be absolute" >&2; exit 2 ;; esac
    rm -f -- "$HOME/.local/bin/homefeed-send"
    if [ ! -e "$HOME/.local/bin/homefeed" ]; then
        rm -f -- "$HOME/.local/bin/homefeed-uninstall"
    fi
    echo "Homefeed sender removed; configuration preserved."
    exit 0
fi

purge=false
case "${1:-}" in
    "") ;;
    --purge) purge=true ;;
    -h|--help) usage; exit 0 ;;
    *) usage >&2; exit 2 ;;
esac
if [ "$#" -gt 1 ]; then
    usage >&2
    exit 2
fi
: "${HOME:?HOME must be set}"
config_dir="${XDG_CONFIG_HOME:-$HOME/.config}"
state_dir="${XDG_STATE_HOME:-$HOME/.local/state}"
case "$HOME" in /*) ;; *) echo "HOME must be absolute" >&2; exit 2 ;; esac
case "$config_dir" in /*) ;; *) echo "XDG_CONFIG_HOME must be absolute" >&2; exit 2 ;; esac
case "$state_dir" in /*) ;; *) echo "XDG_STATE_HOME must be absolute" >&2; exit 2 ;; esac
unit="$config_dir/systemd/user/homefeed.service"
want="$config_dir/systemd/user/default.target.wants/homefeed.service"

manager=false
if command -v systemctl >/dev/null 2>&1 && systemctl --user show-environment >/dev/null 2>&1; then
    manager=true
    # A missing unit is normal on repeated uninstalls. Abort on actual
    # stop/disable errors instead of claiming the running service is stopped.
    if ! load_state=$(systemctl --user show -p LoadState --value homefeed.service); then
        if [ "$load_state" != "not-found" ]; then
            echo "Could not determine Homefeed service status; no files removed." >&2
            exit 1
        fi
    fi
    if [ "$load_state" != "not-found" ]; then
        systemctl --user stop homefeed.service
    fi
    if [ -e "$unit" ] || [ -L "$unit" ]; then
        systemctl --user disable homefeed.service
    fi
else
    printf '%s\n' "Warning: systemd user manager is unavailable; cannot stop a running service." \
        "Removing the installed unit and default enablement link offline." \
        "Stop any manually running Homefeed process first." >&2
    if [ "$purge" = true ]; then
        printf '%s\n' "Before purging, verify Homefeed is not running. Purge refused while the service manager is unavailable." >&2
        exit 1
    fi
fi

# Only this application's installed files and its known enablement link.
rm -f -- "$want" "$unit" "$HOME/.local/bin/homefeed" "$HOME/.local/bin/homefeed-send" "$HOME/.local/bin/homefeed-uninstall"
if [ "$manager" = true ]; then
    systemctl --user daemon-reload
fi

if [ "$purge" = true ]; then
    # Never follow paths from the user's config: custom/external certificate
    # and buffer locations may be shared with other applications.
    rm -rf -- "$config_dir/homefeed" "$state_dir/homefeed"
    printf '%s\n' "Homefeed removed, including its configuration and default state." \
        "Any files stored at custom paths outside these directories were left untouched."
else
    printf '%s\n' "Homefeed uninstalled." \
        "Configuration preserved: $config_dir/homefeed" \
        "Buffered messages preserved: $state_dir/homefeed (or configured custom path)"
fi
