#!/bin/sh
# Remove irface. Enrolled faces in /var/lib/irface and the config in
# /etc/irface are kept. Usage: sudo ./uninstall.sh
set -e

if [ "$(id -u)" -ne 0 ]; then
    echo "Run as root: sudo ./uninstall.sh" >&2
    exit 1
fi

EXT_UUID=irface@cicciovillari.github.io
APP_ID=io.github.cicciovillari.FaceUnlock

# disable the PAM profile first, so that login never depends on a missing file
pam-auth-update --disable irface || true
rm -f /usr/share/pam-configs/irface /etc/pam.d/gdm-irface /etc/pam.d/irface-enroll
systemctl disable --now irfaced || true
rm -f /etc/systemd/system/irfaced.service
rm -f /usr/local/bin/irface /usr/local/bin/irface-app /usr/local/bin/face-unlock
rm -f /usr/share/applications/$APP_ID.desktop
rm -f /usr/share/icons/hicolor/scalable/apps/$APP_ID.svg /usr/share/icons/hicolor/symbolic/apps/$APP_ID-symbolic.svg
rm -rf /usr/local/lib/irface /usr/local/share/irface /usr/share/gnome-shell/extensions/$EXT_UUID
systemctl daemon-reload
echo "Removed. Config kept in /etc/irface, enrolled faces in /var/lib/irface."
echo "To delete them too: sudo rm -rf /etc/irface /var/lib/irface /var/log/irface"
