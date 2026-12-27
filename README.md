# Aigostar Smart Lights for Home Assistant

[![hacs_badge](https://img.shields.io/badge/HACS-Custom-41BDF5.svg?style=for-the-badge)](https://github.com/hacs/integration)
[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg?style=for-the-badge)](LICENSE)
[![GitHub Release](https://img.shields.io/github/v/release/MarcoM1993/ha-aigostar?style=for-the-badge)](https://github.com/MarcoM1993/ha-aigostar/releases)
A Home Assistant custom integration for **Aigostar smart bulbs** (TG7100C chipset), **smart fans**, **smart kettles** and **smart air fryers** (experimental).

Control your Aigostar devices directly from Home Assistant — no local flashing required. The integration communicates with the same backend as the AigoSmart app.

## Features

- **Automatic device discovery** — all devices linked to your AigoSmart account are added automatically
- **Periodic device sync** — new devices added via the AigoSmart app are detected every 30 seconds
- **Manual sync service** — `aigostar.sync_devices` to force device re-discovery
- **Automatic token refresh** — iotToken is renewed before expiration, and the session is kept across restarts so Home Assistant does not log in again at every start
- **Brightness control** (1–100%)
- **Color temperature** (2700K warm – 6500K cool)
- **RGB color** (hue/saturation) on color-capable bulbs — detected per device from the bulb's `LightType`, so white-only bulbs keep a plain brightness/temperature UI
- **Smart fans** — on/off, 3 speeds, presets, swing, auto-off timer and key beep
- **Smart kettles** — boil on/off, current and target temperature, keep warm
- **Smart air fryers** (experimental) — cooking on/off, program, temperature, cook time, flip reminder, delay start, status, error and alerts
- **Email verification** support (when the server requires a security code)
- **Multilingual UI** — English, Italian, French, Spanish and German translations included

## Supported Devices

| Device | Chipset | Protocol | Home Assistant entities | Status |
|--------|---------|----------|-------------------------|--------|
| Aigostar smart bulb, white/CCT (E27/E14/GU10) | TG7100C (Bouffalo Lab) | AigoSmart | `light` | Tested |
| Aigostar smart bulb, RGBCCT (E27/E14/GU10) | TG7100C (Bouffalo Lab) | AigoSmart | `light` with color | Experimental |
| Aigostar Bluetooth Mesh lights behind the Smart Mesh Gw (e.g. Downlight RGB CCT, `productKey a1uh0UxUu3Z`) | — | AigoSmart, via the gateway | `light` with color | Experimental |
| Aigostar A60 RGB CCT Wi-Fi bulb (`productKey a1tgw5jbxTS`) | — | AigoSmart | `light` | Experimental |
| Aigostar smart tower fan (`productKey a1mZFNZz7pq`) | — | AigoSmart | `fan`, `number`, `switch` | Experimental |
| Aigostar smart kettle (1.7 L, 2200 W) | — | AigoSmart | `water_heater`, `switch` | Experimental |
| Aigostar smart air fryer (`productKey a1MqVKrp9JA`, 7 L) | — | AigoSmart | `switch`, `select`, `number`, `sensor` | Experimental, untested |

The device type is detected from the properties each device reports (and, until it has reported any, from its category and product name). Devices that are not recognized are added as lights, as before.

> Other Aigostar smart devices using the AigoSmart app may work but have not been tested. If yours is not recognized, open an issue and attach the integration's diagnostics (see [Reporting a device or a problem](#reporting-a-device-or-a-problem)).

Gateways (such as the "Smart Mesh Gw") get no entities: a device whose account data marks it as a gateway is skipped unless it reports the properties of a light, fan, kettle or air fryer. Earlier versions created a light entity for it. That entity is not deleted automatically: Home Assistant shows it as no longer provided by the integration, and you can delete it from **Settings** → **Devices & services** → **Entities**. The lights behind a mesh gateway are supported, see [Lights with lower-camelCase properties](#lights-with-lower-camelcase-properties).

### RGB bulbs

RGBCCT bulbs are driven through the `HSVColor` property. A bulb offers the color wheel once it reports a `LightType` (0 C, 1 CW, 2 RGB, 3 RGBC, 4 RGBCW) of RGB, RGBC or RGBCW, even if it has only ever been used in white mode, or once it reports a readable `HSVColor`. Once offered, the color wheel stays. A bulb that reports neither (no `LightType`, and only ever used in white mode) may need one color change from the AigoSmart app before Home Assistant sees it as color-capable.

Every bulb keeps the color temperature control, whatever its `LightType`: no C (single white) or RGB-only bulb has been tested yet.

### Lights with lower-camelCase properties

Bluetooth Mesh lights behind the Smart Mesh Gw (`netType` `NET_BT`) and some Wi-Fi bulbs, such as the A60 RGB CCT, name their properties `powerstate`, `brightness` and `colorTemperature` instead of `LightSwitch`, `Brightness` and `ColorTemperature`. Each light uses the names it reports; until it has reported any, a Bluetooth Mesh light is assumed to use the lower-camelCase ones. Color works as on the RGB bulbs, through `HSVColor` and `LightMode`, which the mesh downlights share. Their `mode` property starts scenes (spring, rainbow, strobe...) and is never written. The Downlight RGB CCT reports no `LightType`, so it is recognized as color-capable from its product key, even if it has only ever been used in white mode.

These lights have not been tested on real hardware by the maintainer yet. If one does not respond, open an issue and attach the diagnostics.

### Fans

| Control | Entity | TSL property |
|---|---|---|
| On / off, speed 1-3 | `fan.*` | `powerstate`, `windspeed` |
| Preset modes: Normal, Natural, Sleep | `fan.*` | `mode` |
| Left/right swing | `fan.*` | `angleAutoLROnOff` |
| Auto-off timer, 0-24 h | `number.*` | `appointmentClosingTime` |
| Key beep | `switch.*` | `buzzerSwitch` |

The fan also reports `CuTemperature`. It is **not** exposed: the probe sits next to the motor and reads its warm air, not the room temperature.

### Kettles

| Control | Entity | TSL property |
|---|---|---|
| Boil on / off | `water_heater.*` | `HeatingSwitch` |
| Current temperature | `water_heater.*` | `temperature` |
| Target temperature, 40-100 °C | `water_heater.*` | `Target_temperature` |
| Keep warm | `switch.*` | `heatpreservation` |

> Turning a kettle on from Home Assistant starts heating remotely, exactly like the AigoSmart app does. Make sure there is water in it.

### Air fryers

**Experimental:** air fryer support is built from the properties an owner reported in [#25](https://github.com/MarcoM1993/ha-aigostar/issues/25) and has not been tested on a real air fryer yet. If you have one, please report how it behaves.

| Control | Entity | TSL property |
|---|---|---|
| Cooking on / off | `switch.*` | `K` |
| Program: Default, Cake, Fries, Shrimp, Chicken leg, Steak, Pork chop, Fish, Keep warm, Preheat, DIY (a program code not in this list shows as unknown) | `select.*` | `M` |
| Temperature, 80-200 °C in steps of 10 | `number.*` | `W` |
| Cook time, 1-60 min | `number.*` | `T` |
| Flip reminder, 0-30 min | `number.*` | `F` |
| Delay start, 0-960 min | `number.*` | `Y` |
| Status: Standby, Setting up, Cooking, other (raw code in the `code` attribute) | `sensor.*` | `K` |
| Error: OK, temperature probe open circuit (225) or short circuit (226), other (raw code in the `code` attribute) | `sensor.*` (diagnostic) | `E` |
| Flip food alert | `sensor.*` | `Z` |
| Lid open alert | `sensor.*` | `G` |

`K` is the fryer's power state: 0 standby, 1 setting, 2 running. The cooking switch is on only while the fryer reports 2 (running): 1 shows as off. Turning it on sends 2, turning it off sends 0. The fryer starts with the program, temperature and times it has at that moment, so set those first. The temperature and times show what the fryer reports, even outside the ranges above (0 min, for example, is shown as 0 min, not 1). Values you set are rounded to the step and kept within the ranges.

> **Warning: turning Cooking on from Home Assistant starts the air fryer's heating element remotely**, exactly like the AigoSmart app does, with nobody necessarily next to it. Before you turn it on, make sure the basket is in place with food in it and nothing is on top of or against the fryer. Be careful with automations and voice assistants that can turn it on.
>
> Voice assistants can turn it on without you choosing to expose it: when **Expose new entities** is on for Assist, or for Alexa or Google Assistant through Home Assistant Cloud, Home Assistant exposes new `switch` entities automatically, the Cooking switch included. To keep it away from voice control, open **Settings** → **Voice assistants** → **Expose** and stop exposing the Cooking switch to each assistant.

Fans, kettles and air fryers were shown as (non-working) lights by earlier versions. Those light entities are removed automatically after the update, as soon as each device is online and reports its properties. In the same way, if a device that has never reported is first guessed wrong from its category or name, the wrong entities are replaced as soon as its properties show what it is.

## Installation

### HACS (Recommended)

[![Open your Home Assistant instance and open a repository inside the Home Assistant Community Store.](https://my.home-assistant.io/badges/hacs_repository.svg)](https://my.home-assistant.io/redirect/hacs_repository/?owner=MarcoM1993&repository=ha-aigostar&category=integration)

Click the button above, or manually:

1. Open HACS in Home Assistant
2. Go to **Integrations** → **⋮** (top right) → **Custom repositories**
3. Add this repository URL: `https://github.com/MarcoM1993/ha-aigostar`
4. Select **Integration** as the category
5. Click **Add**, then find **Aigostar Smart** in the list and install it
6. Restart Home Assistant

### Beta versions

Every change merged for the next release is published as a pre-release (`vX.Y.Z-beta.N`) before it reaches a stable version. To help test them:

1. Go to **Settings** → **Devices & services** → **HACS**, open the **Aigostar Smart** device and enable its **Pre-release** switch entity (it is disabled by default)
2. Turn the switch on: the update to the latest pre-release shows up in **Settings** → **Updates** (if it does not, open the repository in HACS and choose **⋮** → **Update information**)
3. Install it and restart Home Assistant

When the stable version comes out, HACS offers it as an update. Turn the switch off to go back to stable versions only. Pre-releases may have bugs: if something does not work, open an issue with the diagnostics attached (see [Reporting a device or a problem](#reporting-a-device-or-a-problem)).

### Manual

1. Download or clone this repository
2. Copy the `custom_components/aigostar` folder to your Home Assistant `config/custom_components/` directory
3. Restart Home Assistant

## Configuration

[![Open your Home Assistant instance and start setting up a new integration.](https://my.home-assistant.io/badges/config_flow_start.svg)](https://my.home-assistant.io/redirect/config_flow_start/?domain=aigostar)

Or manually:

1. Go to **Settings** → **Devices & Services** → **Add Integration**
2. Search for **Aigostar Smart**
3. Enter your **AigoSmart** account email and password
4. If the server requests a verification code, enter the code sent to your email
5. All devices linked to your account will be discovered automatically (you can repeat this step to add multiple AigoSmart accounts)

## Services

### `aigostar.sync_devices`

Force re-discovery of all devices from your Aigostar account. New devices are added automatically. You can call this service from:

- **Developer Tools** → **Services**
- Automations or scripts

## How It Works

The integration uses the same 5-step login flow as the AigoSmart Android app (reverse-engineered via APK decompilation):

1. **UC Login** — authenticate with email/password on Aigostar User Center
2. **UC Authorize** — obtain an authorization code
3. **Region Discovery** — resolve the account's region: its OAuth gateway and the IoT gateway every later call goes to
4. **OAuth Login** — exchange the authCode for an OA session ID
5. **IoT Session** — exchange the session ID for an iotToken

The session tokens (`iotToken` and `refreshToken`) are stored in the integration's configuration — your password is never stored on disk. The session is reused across Home Assistant restarts and renewed automatically via `refreshToken`. If the refresh token ever expires (for example after Home Assistant has been powered off for an extended period, after a password change, or once when upgrading directly from a pre-`v2.2.0` release that did not persist session tokens), Home Assistant shows a **Reauthenticate** prompt in **Settings** → **Devices & services**.

Device control is performed via the same API gateway used by the AigoSmart app.

## Troubleshooting

### Login fails
- Verify your email and password are correct (same as the AigoSmart app)
- If you get a verification code prompt, check your email inbox (including spam): the code can take a few minutes to arrive
- If Home Assistant says the verification code could not be sent, the Home Assistant log has the server's answer: include it if you open an issue
- Some accounts never receive the verification email even though the server accepts the request ([#14](https://github.com/MarcoM1993/ha-aigostar/issues/14)). The cause is on the Aigostar side and has not been found yet

### Devices show as unavailable
- The bulb must be powered on and connected to Wi-Fi
- Check that the bulb works in the AigoSmart app first

### New bulbs not appearing
- Wait up to 30 seconds for auto-sync, or call `aigostar.sync_devices`
- You can also reload the integration: **Settings** → **Integrations** → **Aigostar** → **⋮** → **Reload**

### Reporting a device or a problem
Download the diagnostics: **Settings** → **Devices & services** → **Aigostar** → **⋮** → **Download diagnostics**, and attach the file to your issue.

For each device it contains the account metadata (product, category, online state), the properties the cloud reports and any error the cloud returns. For each product it also contains the TSL, the list of properties a new device type needs. Your email, device IDs, device names and Wi-Fi details (BSSID, SSID, MAC and IP addresses) are replaced by `**REDACTED**`, wherever they appear. Have a look at the file before you share it.

## Contributors

Thanks to everyone who helped this integration grow with code, device data, bug reports and testing.

### Code

These pull requests were written for v2.0.4 and ported to v2.1.0, where their authors are credited as co-authors of the commits.

| | Contributor | Contribution |
|---|---|---|
| <img src="https://github.com/blappsx.png?size=80" width="40" alt="blappsx"> | [blappsx](https://github.com/blappsx) | RGB color support for RGBCCT bulbs, the starting point of color support ([#20](https://github.com/MarcoM1993/ha-aigostar/pull/20)) |
| <img src="https://github.com/RTV4.png?size=80" width="40" alt="RTV4"> | [RTV4](https://github.com/RTV4) | RGB polish tested on real RGBCCT bulbs, symmetric brightness conversion ([#22](https://github.com/MarcoM1993/ha-aigostar/pull/22)) |
| <img src="https://github.com/LoanTB.png?size=80" width="40" alt="LoanTB"> | [LoanTB](https://github.com/LoanTB) | Smart kettle support, with the kettle's properties worked out on a real device ([#17](https://github.com/MarcoM1993/ha-aigostar/pull/17)) |
| <img src="https://github.com/easly1989.png?size=80" width="40" alt="easly1989"> | [easly1989](https://github.com/easly1989) | Smart fan support, with the fan's properties and cloud lag mapped on a real device ([#21](https://github.com/MarcoM1993/ha-aigostar/pull/21)) |

Work from these forks was ported to v2.2.0's code base, where their authors are credited as co-authors of the commits.

| | Contributor | Contribution |
|---|---|---|
| <img src="https://github.com/PBartrina.png?size=80" width="40" alt="PBartrina"> | [PBartrina](https://github.com/PBartrina) | Found why the token refresh always failed, and kept the session across restarts ([#38](https://github.com/MarcoM1993/ha-aigostar/pull/38), [#42](https://github.com/MarcoM1993/ha-aigostar/pull/42)) |
| <img src="https://github.com/andreazllin.png?size=80" width="40" alt="andreazllin"> | [andreazllin](https://github.com/andreazllin) | Spanish and German translations, and gathered and refined the fork work behind the token refresh fix, the stored session and lights with lower-camelCase properties ([#37](https://github.com/MarcoM1993/ha-aigostar/pull/37), [#38](https://github.com/MarcoM1993/ha-aigostar/pull/38), [#40](https://github.com/MarcoM1993/ha-aigostar/pull/40), [#42](https://github.com/MarcoM1993/ha-aigostar/pull/42)) |
| <img src="https://github.com/Francisco-Rua.png?size=80" width="40" alt="Francisco-Rua"> | [Francisco-Rua](https://github.com/Francisco-Rua) | IoT gateway of the account's region, and white-mode commands split from the brightness ([#39](https://github.com/MarcoM1993/ha-aigostar/pull/39), [#41](https://github.com/MarcoM1993/ha-aigostar/pull/41)) |
| <img src="https://github.com/davidgomesdev.png?size=80" width="40" alt="davidgomesdev"> | [davidgomesdev](https://github.com/davidgomesdev) | Lights with lower-camelCase properties, found on the A60 RGB CCT bulb ([#40](https://github.com/MarcoM1993/ha-aigostar/pull/40)) |
| <img src="https://github.com/Toshiuk.png?size=80" width="40" alt="Toshiuk"> | [Toshiuk](https://github.com/Toshiuk) | Bluetooth Mesh lights behind the Smart Mesh Gw, with the mesh downlight's TSL ([#40](https://github.com/MarcoM1993/ha-aigostar/pull/40)) |

### Reports, device data and ideas

| | Contributor | Contribution |
|---|---|---|
| <img src="https://github.com/PBartrina.png?size=80" width="40" alt="PBartrina"> | [PBartrina](https://github.com/PBartrina) | Root-cause analysis of the verification email that never arrives, which led to the clearer error in v2.2.0 ([#14](https://github.com/MarcoM1993/ha-aigostar/issues/14)) |
| <img src="https://github.com/humza-hz.png?size=80" width="40" alt="humza-hz"> | [humza-hz](https://github.com/humza-hz) | Reproduced the verification email problem ([#14](https://github.com/MarcoM1993/ha-aigostar/issues/14)) |
| <img src="https://github.com/Lemckert.png?size=80" width="40" alt="Lemckert"> | [Lemckert](https://github.com/Lemckert) | Asked for smart kettle support ([#15](https://github.com/MarcoM1993/ha-aigostar/issues/15)) |
| <img src="https://github.com/kiketorres98.png?size=80" width="40" alt="kiketorres98"> | [kiketorres98](https://github.com/kiketorres98) | Found that Bluetooth mesh bulbs behind the Aigostar gateway use different properties ([#16](https://github.com/MarcoM1993/ha-aigostar/issues/16)) |
| <img src="https://github.com/Toshiuk.png?size=80" width="40" alt="Toshiuk"> | [Toshiuk](https://github.com/Toshiuk) | Shared a fork with mesh bulb support through the Aigostar gateway ([#16](https://github.com/MarcoM1993/ha-aigostar/issues/16)) |
| <img src="https://github.com/danhealymusic1.png?size=80" width="40" alt="danhealymusic1"> | [danhealymusic1](https://github.com/danhealymusic1) | Asked for RGB color support on color-capable bulbs ([#18](https://github.com/MarcoM1993/ha-aigostar/issues/18)) |
| <img src="https://github.com/rubenfnsantos-dotcom.png?size=80" width="40" alt="rubenfnsantos-dotcom"> | [rubenfnsantos-dotcom](https://github.com/rubenfnsantos-dotcom) | Shared a fork with HSV color support ([#18](https://github.com/MarcoM1993/ha-aigostar/issues/18)) |
| <img src="https://github.com/rndm2.png?size=80" width="40" alt="rndm2"> | [rndm2](https://github.com/rndm2) | Raised the question of local control without internet ([#19](https://github.com/MarcoM1993/ha-aigostar/issues/19)) |
| <img src="https://github.com/msihefi.png?size=80" width="40" alt="msihefi"> | [msihefi](https://github.com/msihefi) | Reported a Bluetooth mesh RGBW ceiling light ([#23](https://github.com/MarcoM1993/ha-aigostar/issues/23)) |
| <img src="https://github.com/Janschmidt1905-cloud.png?size=80" width="40" alt="Janschmidt1905-cloud"> | [Janschmidt1905-cloud](https://github.com/Janschmidt1905-cloud) | Detailed report on the Smart Mesh Gw and its downlights, which led to gateway handling in v2.2.0 and to support for the mesh lights behind it ([#24](https://github.com/MarcoM1993/ha-aigostar/issues/24), [#40](https://github.com/MarcoM1993/ha-aigostar/pull/40)) |
| <img src="https://github.com/jazzvivi2.png?size=80" width="40" alt="jazzvivi2"> | [jazzvivi2](https://github.com/jazzvivi2) | Shared the air fryer's TSL, the basis of the experimental air fryer support ([#25](https://github.com/MarcoM1993/ha-aigostar/issues/25), [#35](https://github.com/MarcoM1993/ha-aigostar/pull/35)) |
| <img src="https://github.com/nicolasjpeg.png?size=80" width="40" alt="nicolasjpeg"> | [nicolasjpeg](https://github.com/nicolasjpeg) | Reported LED strips that are detected but do not switch ([#26](https://github.com/MarcoM1993/ha-aigostar/issues/26)) |
| <img src="https://github.com/davidaparicioalvarez.png?size=80" width="40" alt="davidaparicioalvarez"> | [davidaparicioalvarez](https://github.com/davidaparicioalvarez) | Detailed report of the 401 "request auth error" on property reads and writes ([#27](https://github.com/MarcoM1993/ha-aigostar/issues/27)) |

## Support This Project

This integration was built from scratch by reverse engineering the AigoSmart app — no public API, no documentation, just hours of packet sniffing and APK decompilation.

If it saved you time or you just enjoy using it, consider buying me a coffee. It keeps the project alive and motivates new features and device support.

<a href="https://paypal.me/marcomicheli93">
  <img src="https://img.shields.io/badge/Support%20via-PayPal-00457C?style=for-the-badge&logo=paypal&logoColor=white" alt="Support via PayPal" height="40">
</a>

Every contribution — no matter how small — is truly appreciated. Thank you!

## Contact

For questions, suggestions, or bug reports: **marcomicheli1993@gmail.com**

## Disclaimer

This integration is unofficial and not affiliated with Aigostar. It was developed through reverse engineering of the AigoSmart Android app for personal and educational use. Use at your own risk.

## License

[MIT](LICENSE)
