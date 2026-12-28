# LG Blu-ray Home Cinema for Home Assistant

Control an LG Blu-ray home cinema over the local network: power off, volume, source, playback and remote control keys. The integration talks directly to the device over UDP. It needs no cloud, no account and no extra Python packages.

> This is an unofficial community project. It is not affiliated with, or endorsed by, LG Electronics. LG and the LG logo are trademarks of LG Electronics and are used only to identify the device.

## Supported devices

| Device | Status |
|---|---|
| LG LHB755 | Tested |
| Other LG Blu-ray home cinemas from about 2015 that work with the LG AV Remote app | May work, not tested |

LG soundbars that use the LG Sound Bar or LG ThinQ app speak a different protocol. For those, use the LG Soundbars integration in Home Assistant.

If you try another model, please [open an issue](https://github.com/Scoofer4/ha-lg-home-cinema/issues) and say what works.

<!-- ha-marketplace:exclude-start -->
## Installation

1. Open the repository in the Home Assistant Marketplace and download it:

   [![Open the repository in the Marketplace](https://my.home-assistant.io/badges/marketplace_repository.svg)](https://my.home-assistant.io/redirect/marketplace_repository/?owner=Scoofer4&repository=ha-lg-home-cinema&category=integration)

2. Restart Home Assistant.

To install by hand instead, copy `custom_components/lg_roap` to the `custom_components` folder of your configuration, and restart.
<!-- ha-marketplace:exclude-end -->

## Setup

1. Give the home cinema a fixed IP address in your router, and switch it on.
2. Go to **Settings > Devices & services > Add integration**, and pick **LG Blu-ray Home Cinema**.
3. Check the IP address and the name. The address is filled in when the device is found on the network.

Home Assistant must be able to reach the device on UDP ports 9740 (discovery) and 9741 (control), and get replies back.

## What you get

A media player entity with:

- state: off, on, playing, paused
- power off, volume up and down, mute, play, pause, stop, next and previous
- source selection: Optical, FM radio, Bluetooth, LG Sound Sync, AUX, Home menu
- FM frequency and RDS station, and title, artist, album and position when the device reports them

| Attribute | Meaning |
|---|---|
| `view` | What the device shows: `home`, `radio`, `external`, `app` or `playback` |
| `source_certain` | `false` when the device only reports "an external input", also when a source is assumed |
| `sample_rate` | Sample rate of the audio signal in Hz |

### Options

The device only reports "an external input", not which one. Under **Settings > Devices & services > LG Blu-ray Home Cinema > Configure** you can pick the source to assume after the device switches on, and after it leaves the home menu. For example Optical, when a computer on the optical cable switches the device on. After a restart of Home Assistant, the last known source is used while the device reports only an external input, or the radio from before its last silent change.

### Actions

`lg_roap.send_key` sends a key of the remote control:

```yaml
action: lg_roap.send_key
target:
  entity_id: media_player.lg_home_cinema
data:
  key: VOLUME_UP
```

`lg_roap.select_source` selects a source by an id that is the same in every language: `optical`, `fm_radio`, `bluetooth`, `lg_sound_sync`, `aux` or `home_menu`.

```yaml
action: lg_roap.select_source
target:
  entity_id: media_player.lg_home_cinema
data:
  source: optical
```

## Limitations

- **No power on.** The device leaves the network in standby. Use an infrared remote or HDMI-CEC.
- **No volume level.** The device doesn't report its volume, so only volume up and down are available. Mute is an assumption: it can be wrong after you use the original remote.
- **Selecting a source takes a few seconds.** The device has no direct command for most sources, so the integration steps through them: about 5 s for Optical, 8 s for FM radio, and 10 to 14 s for Bluetooth, LG Sound Sync and AUX. You hear the sources in between; selecting Optical starts with the radio, also when Optical is already on.
- **The result of a selection is not verified**, except for the Home menu. The device doesn't say which external input is active. If a key press gets lost, Home Assistant shows the wrong source until the next selection.
- **After a restart of Home Assistant, a change to FM radio made in the meantime can be missed.** The device repeats its last report, and that can be an old one. The source is then marked as not certain until the next change.
- **The OPTICAL key opens the Home menu when the optical input is already on.** Selecting a source avoids this, but `lg_roap.send_key` with `OPTICAL` does not.
- **The Home menu can switch on a TV** that is connected over HDMI-CEC.
- **The INPUT key is left out on purpose.** On the tested device it switched the device off.

## Troubleshooting

- **"The home cinema does not answer"**: check that the device is on, that it is in the same network, and that a firewall doesn't block UDP port 9741.
- To report a problem, turn on debug logging for the integration, repeat the problem, and attach the log. Remove private data first: the log contains the IP address of the device.

## How it works

The device speaks LG's ROAP protocol: protobuf messages over UDP. LG has not published it. The messages were worked out from the LG AV Remote app and from tests with a real device, only to make the device work with Home Assistant. This repository contains no code from LG.

## Removal

Go to **Settings > Devices & services > LG Blu-ray Home Cinema**, delete the entry, then remove the download in the Marketplace and restart.

## License

[MIT](LICENSE). The LG logo in `custom_components/lg_roap/brand` belongs to LG Electronics and is not covered by this license.
