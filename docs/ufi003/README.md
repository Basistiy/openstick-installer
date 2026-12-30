# UFI003

A white "LTE 4G Wifi Dongle" with **`UFI003_MB_V02`** on the PCB: Qualcomm MSM8916 (Snapdragon 410),
512 MB RAM, 4 GB eMMC. Sticks that look the same can hold another board, so check the name on the PCB.

## The image

The releases have no UFI003 image, so it is built on your computer. The community
[joe12801/openstick-debian](https://github.com/joe12801/openstick-debian) project ships a UFI003
package, but its `flash.py` only writes `aboot`, `boot` and `rootfs` and keeps the existing partition
table. A stick with factory Android has no `rootfs` partition, so that script would overwrite the
bootloader and then fail.

`scripts/build_ufi003_image.py` downloads the pinned `v6.12.1-openstick` files, checks their SHA-256,
places them on the OpenStick partition table from that project's `gpt_both0.bin`, and writes
`dist/openstick-ufi003-linux.zip`. The calibration partitions are left blank.

| Source file | SHA-256 |
| --- | --- |
| `openstick-debian-13.8-6.12.1-ufi003.zip` | `28164dbb0409cb2c81569b89ac9c4d8cf968658c24b0957e6a19f0a09d842c1a` |
| `gpt_both0.bin` | `ffc7bd063be34a3e06f78d0c80eb86b38c5c00a80a86cbb628e0ca9064d7d28c` |

Before flashing, the installer injects the stick's own calibration and grows `rootfs`, which must be
the last partition, to the stick's real eMMC size. The image grows the file system on first boot.

## Stock firmware of the unit used

- `ro.board.platform = msm8916`, `ro.product.model = msm8916_32_512`, Android 4.4.4.
- eMMC: 7 634 944 sectors (3.91 GB) of 512 bytes.
- Stock GPT: 27 partitions, no `rootfs`.

## Back up and flash (Windows)

Needs Python, git, the Android SDK platform-tools (`adb` and `fastboot` on PATH), and
[Zadig](https://github.com/pbatard/libwdi/releases) once for the EDL USB driver.

1. Build the image: `python scripts/build_ufi003_image.py`.
2. Identify the stick: plug it in, wait about 60 s. `adb shell getprop ro.board.platform` should
   print `msm8916`. Unplug phones first.
3. Enter EDL (9008) mode: unplug, hold the button next to the SIM slot, plug back in. Windows shows
   `QHSUSB__BULK` with USB ID `05C6:9008`.
4. First time only: in Zadig, select Options, *List All Devices*, pick `QHSUSB__BULK`, check the ID
   is `05C6 9008`, choose **WinUSB** and *Install Driver*.
5. Run `run.bat --board ufi003` (or `python main.py --board ufi003`). Say **yes** to the backup, then
   choose **Install Linux**.
   - The backup in `backups/ufi003_<timestamp>/` is the only way back to factory and holds the
     stick's unique modem data. Copy it to another drive and do not share it.
   - If you skip the backup, the saved calibration must come from this same stick.
6. After boot the stick is a USB network adapter: `ssh user@192.168.5.1`, password `1`. Wi-Fi
   fallback: `Openstick` / `openstick`.
7. Renew the SSH keys and machine id, and change both passwords.

## Renew the SSH keys and machine id

The image's package is a public download with fixed SSH host keys (private keys included) and a fixed
machine id, so they are the same on every stick. On the stick:

```bash
sudo sh -c 'rm -f /etc/ssh/ssh_host_* /etc/machine-id /var/lib/dbus/machine-id &&
  ssh-keygen -A && systemd-machine-id-setup &&
  cp /etc/machine-id /var/lib/dbus/machine-id && reboot'
```

Then on your computer, remove the old host key: `ssh-keygen -R 192.168.5.1`. Do the same after every
re-flash.

## Recovery

- Restore factory: enter EDL again and choose **Restore Stock Backup**.
- If the stick does not boot, holding the button while plugging it in still enters EDL mode.

## Credits

Partition images and GPT: [joe12801/openstick-debian](https://github.com/joe12801/openstick-debian)
(`v6.12.1-openstick`).
