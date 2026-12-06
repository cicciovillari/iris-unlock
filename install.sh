#!/bin/sh
# Install irface. Usage: sudo ./install.sh
# The PAM profile is installed but NOT enabled: enroll your face first, then
# run: sudo pam-auth-update --enable irface
set -e
cd "$(dirname "$0")"

if [ "$(id -u)" -ne 0 ]; then
    echo "Run as root: sudo ./install.sh" >&2
    exit 1
fi

LIB=/usr/local/lib/irface
MODELS=/usr/local/share/irface/models
EXT_UUID=irface@cicciovillari.github.io
EXT=/usr/share/gnome-shell/extensions/$EXT_UUID
APP_ID=io.github.cicciovillari.FaceUnlock

# models are not part of the repository (non-commercial license, large files)
for m in det_10g.onnx w600k_r50.onnx; do
    if [ ! -f "models/$m" ]; then
        echo "Missing models/$m. Download the models first: ./scripts/download-models.sh" >&2
        exit 1
    fi
done

# daemon, CLI and PAM helper
install -d -m 755 $LIB/irface $MODELS /etc/irface
install -m 644 irface/*.py $LIB/irface/
install -m 755 bin/irface-pam bin/irfaced $LIB/
install -m 755 bin/irface /usr/local/bin/irface
install -m 644 models/det_10g.onnx models/w600k_r50.onnx $MODELS/
[ -f /etc/irface/config.yaml ] || install -m 644 config.yaml /etc/irface/config.yaml
install -m 644 systemd/irfaced.service /etc/systemd/system/
install -m 644 pam/irface /usr/share/pam-configs/irface
install -m 644 pam/gdm-irface pam/irface-enroll /etc/pam.d/
# if the profile is already enabled, regenerate common-auth (pam_exec options)
if grep -q irface-pam /etc/pam.d/common-auth 2>/dev/null; then
    pam-auth-update --package --enable irface
fi

# GNOME Shell extension (animated popup + lock screen unlock in parallel)
install -d -m 755 $EXT
install -m 644 shell/$EXT_UUID/* $EXT/

systemctl daemon-reload
systemctl enable irfaced
systemctl restart irfaced

# "Face Unlock" app (GTK4 + libadwaita)
install -d -m 755 $LIB/app/faceunlock /usr/share/icons/hicolor/scalable/apps /usr/share/icons/hicolor/symbolic/apps
install -m 755 app/irface-app $LIB/app/
install -m 644 app/faceunlock/*.py $LIB/app/faceunlock/
install -m 644 config.yaml $LIB/app/defaults.yaml
cat > /usr/local/bin/irface-app <<LAUNCHER
#!/bin/sh
export IRFACE_LIB=$LIB
exec /usr/bin/python3 $LIB/app/irface-app "\$@"
LAUNCHER
chmod 755 /usr/local/bin/irface-app
ln -sf /usr/local/bin/irface-app /usr/local/bin/face-unlock
install -m 644 app/$APP_ID.desktop /usr/share/applications/
install -m 644 app/$APP_ID.svg /usr/share/icons/hicolor/scalable/apps/
install -m 644 app/$APP_ID-symbolic.svg /usr/share/icons/hicolor/symbolic/apps/
gtk-update-icon-cache -q -t /usr/share/icons/hicolor 2>/dev/null || true
update-desktop-database -q /usr/share/applications 2>/dev/null || true

cat <<MSG
Installed.
Next steps:
  1. sudo irface enroll                 (or open the "Face Unlock" app)
  2. sudo pam-auth-update --enable irface
  3. log out and back in, then enable the extension:
     gnome-extensions enable $EXT_UUID
MSG
