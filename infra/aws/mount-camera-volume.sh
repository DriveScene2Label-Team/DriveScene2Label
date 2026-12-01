# Embedded in GPU instance user data. CAMERA_VOLUME_ID and CAMERA_PROJECT come from validated parameters.
# This path only accepts a preformatted, explicitly designated camera volume.
set -eu
state=/var/lib/drivescene-camera
serial=$(printf '%s' "$CAMERA_VOLUME_ID" | tr -d -)
device=
for attempt in $(seq 1 120); do
    device=$(lsblk -dno PATH,SERIAL | awk -v serial="$serial" '$2 == serial {print $1}')
    [ -b "$device" ] && break
    sleep 2
done
[ -b "$device" ] || { echo "Dedicated camera EBS volume did not appear." >&2; exit 1; }
[ "$(blkid -s TYPE -o value "$device")" = ext4 ] &&
    [ "$(blkid -s LABEL -o value "$device")" = DS2L_CAMERA ] ||
    { echo "Expected a whole-device ext4 filesystem labeled DS2L_CAMERA." >&2; exit 1; }
mkdir -p "$state"
mount -o ro,noload,nodev,nosuid,noexec "$device" "$state"
if [ ! -f "$state/.ds2l-camera-project" ] || [ "$(cat "$state/.ds2l-camera-project")" != "$CAMERA_PROJECT" ]; then
    umount "$state"
    echo "Camera volume is missing the matching .ds2l-camera-project marker." >&2
    exit 1
fi
umount "$state"
uuid=$(blkid -s UUID -o value "$device")
printf 'UUID=%s %s ext4 defaults,nodev,nosuid,noexec,nofail 0 2\n' "$uuid" "$state" >> /etc/fstab
mount "$state"
mkdir -p "$state/jobs-data" "$state/rabbitmq" /etc/systemd/system/ecs.service.d
printf '[Unit]\nRequiresMountsFor=%s\nConditionPathIsMountPoint=%s\n' "$state" "$state" > /etc/systemd/system/ecs.service.d/camera-volume.conf
systemctl daemon-reload
