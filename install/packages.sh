#!/usr/bin/env bash
# Packages from the system's configured Arch/Manjaro repositories.
# These arrays are consumed by postinstall.sh when this file is sourced.
# shellcheck disable=SC2034
REPO_PACKAGES=(
    base-devel man-db git go curl python uv zsh zsh-autosuggestions zsh-syntax-highlighting zsh-completions
    hyprland hyprsunset uwsm libnewt waybar swaync kitty rofi hyprlock hypridle hyprpolkitagent hyprshutdown
    hyprpaper cliphist wl-clipboard brightnessctl ddcutil networkmanager network-manager-applet
    pipewire wireplumber pipewire-pulse wiremix bluez bluez-utils bluetui upower
    xdg-desktop-portal-hyprland xdg-desktop-portal-gtk xdg-utils xdg-user-dirs desktop-file-utils
    kwallet libsecret
    qt5ct qt6ct qt5-wayland qt6-wayland breeze breeze-gtk breeze-icons
    plasma-browser-integration
    inter-font ttf-jetbrains-mono-nerd noto-fonts udisks2 udiskie
    grim slurp hyprpicker swappy wtype libnotify util-linux jq zenity qrencode greetd greetd-tuigreet
    xournalpp libimobiledevice usbmuxd bc qalculate-qt xclip neovim nodejs npm
    ripgrep fd fzf unzip stylua python-black shfmt shellcheck clang konsole sxiv libx11 imagemagick gimp glib2 vlc vlc-plugin-ffmpeg wf-recorder superfile
    python-dbus python-gobject python-cairo gtk3 gtk4 gtk-layer-shell python-pypdf python-openpyxl python-pandas python-numpy python-pyqt6
    ghostscript cups system-config-printer lua-language-server bash-language-server pyright
    vscode-json-languageserver yaml-language-server typescript-language-server prettier
    exiftool zoxide
)
AUR_PACKAGES=(sioyek-appimage onlyoffice-bin brave-bin zapfast gotop-bin snappy-switcher ttf-apple-emoji hyprmod nextcloud-client-appimage-daily rusty-teams-bin)
