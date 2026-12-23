# Aigostar Smart Lights — Claude Code Project Guide

## Project Overview

Custom Home Assistant integration for Aigostar smart bulbs (TG7100C chipset), smart fans, smart kettles and smart air fryers (experimental).
These bulbs use **Alibaba Cloud IoT** as their backend (not Tuya cloud, despite the Tuya-OEM chip).
The integration communicates via the Alibaba Cloud IoT API Gateway using x-ca-signature authentication.

## Architecture

### Login Flow (5 steps, reverse-engineered from AigoSmart APK)

1. **UC Login** — `POST uc.aigostar.com/v1.0/connect/token` → access_token
2. **UC Authorize** — `GET uc.aigostar.com/v1.0/connect/authorize` → authCode
3. **Region Discovery** — `POST api.link.aliyun.com/living/account/region/get` → OA host, and from its region id the IoT gateway (`iot_base_url_for_oa_host`)
4. **OAuth Login** — `POST {oaHost}/api/prd/loginbyoauth.json` → sid (OA session)
5. **IoT Session** — `POST {region}.api-iot.aliyuncs.com/account/createSessionByAuthCode` → iotToken (the session also carries the gateway as `apiBaseUrl`)

### API Authentication

- **UC API** (uc.aigostar.com): Custom MD5 signature → `MD5(AppKey + AESKey + timestamp + METHOD + URL + sortedParams)`
- **IoT API** (api-iot.aliyuncs.com): x-ca-signature → `Base64(HMAC-SHA1(canonical_string, AppSecret))`
- **Canonical string format**: `METHOD\nACCEPT\nCONTENT-MD5\nCONTENT-TYPE\nDATE\nCANONICAL-HEADERS\nPATH`
- **Password encryption**: AES-256-CBC, key = `tCx8BA0yKVr+NbBChH928URAV90=0000`, IV = 16 zero bytes

### API Credentials (from APK decompilation via jadx)

- AppKey: `28770785` (Android), `28803202` (iOS)
- Source: `com.aigostar.lib.aigo.api.constants.CommonValueApiConstant` in classes2.dex
- These are public app credentials, not user secrets

### TSL Properties (device data model)

| Property | Type | Range | Description |
|----------|------|-------|-------------|
| LightSwitch | bool | 0/1 | On/off |
| Brightness | int | 1-100 | Percentage |
| ColorTemperature | int | 0-100 | 0=warm 2700K, 100=cool 6500K |
| LightMode | enum | 0/1 | 0=white, 1=color |
| HSVColor | struct | Hue 0-360, Saturation 0-100, Value 1-100 | Color, RGBCCT bulbs only (may arrive as a JSON string) |
| LightType | enum | 0-4 | What the bulb is: 0=C, 1=CW, 2=RGB, 3=RGBC, 4=RGBCW (the white/CCT "Filament lamp" a1gRg58FW1e reports 1 and has no HSVColor in its TSL) |

Colour support (`light.py`) only ever grows: a readable `LightType` 2/3/4, a readable `HSVColor` or a productKey in `COLOR_PRODUCT_KEYS` (the mesh Downlight RGB CCT a1uh0UxUu3Z, whose TSL has colour but no `LightType`) grants `HS`, and nothing retracts it. `LightType` 0/1 does not overrule a readable `HSVColor` (no colour bulb has been seen, and a wrong or default `LightType` must not take colour away from users who have it). `COLOR_TEMP` is kept for every `LightType`, C (no CCT) included: no such bulb has been seen, and dropping it would change existing entities on the strength of a TSL label.

Lights with lower-camelCase properties (Bluetooth Mesh lights behind the Smart Mesh Gw, `netType` `NET_BT`, and some Wi-Fi bulbs such as the A60 a1tgw5jbxTS) use `powerstate` / `brightness` / `colorTemperature` with the same ranges, and the TG7100C `HSVColor` / `LightMode` for colour. `light.light_property_names()` picks each light's identifiers from what it has reported; `AigostarLight` renames snapshots to the TG7100C names and renames commands back. `LightMode` is only sent to such a light once it has reported it. Their lower-case `mode` is a scene selector and is never written.

Fans (`categoryKey` "fan", productKey a1mZFNZz7pq):

| Property | Type | Range | Description |
|----------|------|-------|-------------|
| powerstate | bool | 0/1 | On/off |
| windspeed | enum | 1/2/3 | Speed |
| mode | enum | 0/1/2 | normal / natural / sleep |
| angleAutoLROnOff | bool | 0/1 | Left/right swing |
| appointmentClosingTime | int | 0-24 | Auto-off timer (hours) |
| buzzerSwitch | bool | 0/1 | Key beep |
| CuTemperature | int | °C | Motor air, not the room: not exposed |

Kettles:

| Property | Type | Range | Description |
|----------|------|-------|-------------|
| HeatingSwitch | bool | 0/1 | Boil |
| temperature | int | °C | Current water temperature |
| Target_temperature | int | 40-100 | Target temperature |
| heatpreservation | bool | 0/1 | Keep warm |

Air fryers (`categoryKey` "Airfryer", productKey a1MqVKrp9JA). **Experimental**: the TSL comes from the owner's report in issue #25, nothing has been tested on hardware here.

| Property | Type | Range | Description |
|----------|------|-------|-------------|
| K | enum | 0/1/2 | Power: standby / setting / running |
| M | enum | 1-11 | Program: default, cake, fries, shrimp, chicken leg, steak, pork chop, fish, keep warm, preheat, DIY |
| W | int | 80-200, step 10 | Temperature (°C) |
| T | int | 1-60 | Cook time (min) |
| F | int | 0-30 | Flip reminder timer (min) |
| Y | int | 0-960 | Delay start (min) |
| E | enum | 0/225/226 | Error: ok / NTC open / NTC short (read-only) |
| Z | bool | 0/1 | Flip food alert (read-only) |
| G | bool | 0/1 | Lid open alert |
| LocalTimer | array | — | Local timers: not exposed |

The cooking switch (`switch.py`, unique_id suffix `cooking`) drives `K`: on sends 2 (running), off sends 0 (standby), and it is on only while `K` is 2 (1, "setting", shows as off). It starts the heating element remotely with the program/temperature/time the fryer has at that moment; README carries the warning. The other entities: select `program` (`M`), numbers `temperature`/`cook_time`/`flip_reminder`/`delay_start` (`W`/`T`/`F`/`Y`, the temperature rounded to the nearest 10 °C), enum sensors `status`/`error`/`flip_food`/`lid` (`K`/`E`/`Z`/`G`; a status or error code the TSL does not list shows as "other" with the raw code in the `code` attribute). A program code the TSL does not list makes the select unknown (its current option must be one of its options). A value that is not a number keeps the last state everywhere. Commands to the numbers are rounded to the step and clamped into the TSL range, but their readings are shown as reported, outside the range too (`clamp_readings=False`; the fan timer still clamps its readings), so the user sees the settings the fryer really has.

### Device types

`devices.resolve_device_type()` decides each device's type in the coordinator, in this order: what the TSL properties prove (`LightSwitch` → light, which wins so a working light is never lost; `powerstate`+`windspeed` → fan; `HeatingSwitch`+`Target_temperature` → kettle; `K`+`M`+`W`+`T` → air fryer, four single-letter properties together; `powerstate`+`brightness`+`colorTemperature` → light, for lights with lower-camelCase properties, checked after the fan, the kettle and the air fryer); what the device already was in this session; gateway metadata (`devices.is_gateway()`: `nodeType` "GATEWAY" or `isEdgeGateway` true → `gateway`, a type no platform serves); the type of the fan/water_heater/light entity, or the air fryer's `cooking` switch, it already has in the entity registry (a device offline at restart keeps its type); `categoryKey` (`fan`, `airfryer`)/`productName` (productName is localized, so it is only a hint for devices never seen before). Anything unrecognized stays a light. Only a type proved by properties is `type_confirmed`. Every platform goes through `entity.async_setup_device_entities()`: a device gets entities for its current type, and once its type is confirmed each platform removes the registry entries it owns for any other type (unique_id suffixes included) and builds the right ones. A guess never deletes anything.

Lower-camelCase lights: `powerstate` is the fan's switch too, and `powerstate`+`brightness` alone could be a fan with a display-brightness property, so `colorTemperature` is required as well (every lower-camelCase light seen so far reports it). A dimmable-only one stays a light through the metadata fallback, unconfirmed.

Gateways: the check sits before the registry because earlier versions registered a light for every device, gateways included. That light is never deleted (metadata is not proof): it stays in the registry, no longer provided, until the user removes it. Only `nodeType` "DEVICE" and `isEdgeGateway` false have been seen on a real account; "GATEWAY" is assumed from Alibaba's naming.

## File Structure

```
custom_components/aigostar/
├── __init__.py      — Entry setup, coordinator initialization, service registration
├── alibaba_api.py   — Full API client: login flow, device list, property get/set
├── brand/           — Integration icons for HA 2026.3+ (icon.png, icon@2x.png)
├── config_flow.py   — HA config flow: email/password → optional verification code
├── const.py         — Constants: API keys, TSL property names, conversion ranges
├── coordinator.py   — DataUpdateCoordinator: online status tracking, token refresh, TSL polling, device type
├── devices.py       — Device type classification and defensive parsing of TSL values
├── diagnostics.py   — Diagnostics download: per-device metadata, properties and cloud errors, per-product TSL (redacted)
├── entity.py        — AigostarEntity base (online state, post-command grace window, commands) + discovery helper
├── fan.py           — FanEntity: on/off, speed, presets, swing
├── light.py         — LightEntity: brightness, color temperature, HS color (per-device capability from LightType, HSVColor fallback)
├── manifest.json    — HA integration metadata
├── number.py        — NumberEntity: fan auto-off timer, air fryer temperature/cook time/flip reminder/delay start
├── select.py        — SelectEntity: air fryer program
├── sensor.py        — SensorEntity (enum): air fryer status, error, flip food and lid alerts
├── services.yaml    — sync_devices service definition
├── strings.json     — UI strings (English, canonical)
├── switch.py        — SwitchEntity: kettle keep warm, fan key beep, air fryer cooking
├── translations/    — en.json, it.json, fr.json, es.json, de.json
└── water_heater.py  — WaterHeaterEntity: kettle boil on/off and temperatures
```

## Key Technical Details

- **Online/offline detection**: `/thing/properties/get` returns Alibaba Cloud's cached TSL shadow even when a bulb has no mains power. `AigostarCoordinator` polls `/uc/listBindingByAccount` every 30s to check real `status == 1` (online) and only queries `/thing/properties/get` for online bulbs; unpowered bulbs stay `unavailable` and `code=9201` (`device offline`) marks them unavailable immediately.
- **Token refresh**: iotToken expires (default 7200s). Refreshed automatically before expiry (30m margin) or reactively on 401/20050 via `refreshToken` with full re-login fallback. If the device list refuses the token a refresh has just issued (the refresh answered, but the cloud does not take its token), that poll fails; if the list refuses it again at the next poll, the coordinator logs in once, through the same token lock and 180 s failure cooldown, and retries the list once (at the first refresh, during setup, it logs in at once: a failed setup builds a new coordinator, which would only refresh again). A passing refusal therefore costs no login, the one call that can ask for a verification code. Whenever the device list refuses a login's token, whether the login followed a failed refresh or a refused refreshed token, the cooldown starts, so it never logs in at every poll. If a concurrent call renewed the token with a refresh in the meantime, the list tries that token and logs in if it is refused too: the cooldown only follows a login. Per-device calls (properties, commands, TSL) never escalate to a login: they can be refused while the session is good (issue #27).
- **Stored session**: the session (`const.STORED_SESSION_KEYS` plus `issuedAt`) is kept in the config entry under `session`, written by the config flow and by the coordinator on every renewal. The config flow adds `fromConfigFlow` (`SESSION_FROM_CONFIG_FLOW`, not a stored key): `stored_session()` takes it off and the coordinator stores the session again without it, so only the setup right after the flow sees it. Setup reuses it instead of a full login (which can trigger `UC/NEED_SECURITY_CODE`); a refused token goes through the renewal above. A login refused during the first refresh raises `ConfigEntryAuthFailed`, as a login refused at setup does. A session field needed after a restart is added to `STORED_SESSION_KEYS`.
- **Device sync**: New devices auto-detected every 30s by the coordinator. Immediate refresh via `aigostar.sync_devices` service.
- **Polling interval**: 30 seconds (`SCAN_INTERVAL_SECONDS` in const.py).
- **Region**: a session exists only in the region that created it (error 26101), so every IoT call (device list, properties, TSL, token refresh) goes to the account's gateway, `{region}.api-iot.aliyuncs.com`. `full_login_sync` derives it from the region id in the OA host and returns it as `apiBaseUrl`. It is stored with the session (`STORED_SESSION_KEYS`), so it survives refreshes (their answer carries none) and restarts, and the coordinator binds it to every call. A stored session without `apiBaseUrl` predates it and was created on eu-central-1, the default. When no region id can be read it falls back to eu-central-1 with a warning, as when region discovery fails; a failed discovery also marks the session `regionFallback`, and setup does not reuse a marked session, so the next start logs in again and retries the discovery. The one exception is the setup right after the config flow, which reuses the session the flow has just created even when it is marked (`fromConfigFlow`), instead of a second login right after the flow's; it stores the session still marked `regionFallback`, so the start after it logs in again. The region answer's `regionId` and `apiGatewayEndpoint` are only logged, at debug level. Diagnostics report the gateway host as `iot_gateway`.
- **OA login quirk**: `oauthPlateform` must be integer `23`, not string. Field name is intentionally misspelled (matches the API).

## Development Workflow

### Branches
- `main` — stable releases only (tagged `vX.Y.Z`)
- `dev` — active development; every push that changes the integration publishes a pre-release (tagged `vX.Y.Z-beta.N`)
- `beta` — no longer used: pre-releases come from `dev`

### Pre-releases (automated via CI)

`.github/workflows/prerelease.yml` publishes GitHub pre-releases, which HACS offers only to users who turn on the repository's "Pre-release" switch entity (README, "Beta versions"):
- A push to `dev` that touches `custom_components/` (or the workflow itself) gives `vX.Y.Z-beta.N`. A manual run (`gh workflow run prerelease.yml --ref <branch>`, possible once the workflow is on `main`) gives `vX.Y.Z-alpha.N` on any other branch and a beta on `dev`.
- `X.Y.Z` is the version the next stable release will get, with the same bump rules as `release.yml`; `N` follows the highest existing tag for that version and channel.
- The unit tests run first; no pre-release is published when they fail, or when `custom_components/` is the same as in the last stable tag (this covers the push to `dev` that follows each release).
- The tag points to a `chore(release): vX.Y.Z-beta.N` commit that only sets that version in `manifest.json` and is on no branch: `dev` keeps the stable version, and `release.yml` (which runs `git describe` on `main`) never sees pre-release tags.
- HACS takes the most recent release, pre-releases included when the switch is on: an alpha published after a beta replaces it on test instances until the next push to `dev`.

### Release Process (automated via CI)

Releases are fully automated by `.github/workflows/release.yml`. **Do NOT manually create tags, bump versions, or create GitHub releases.**

How it works:
1. Push/merge commits to `main` (use conventional commit messages: `feat:`, `fix:`, etc.)
2. The CI workflow automatically:
   - Analyzes commit messages since the last tag to determine the version bump (patch/minor/major)
   - Bumps the version in `manifest.json`
   - Creates a `chore(release): vX.Y.Z` commit + tag
   - Creates a GitHub Release with auto-generated changelog
   - Merges main back into `dev`
3. Commits starting with `chore(release):` are skipped by the CI to avoid infinite loops

Version bump rules (conventional commits):
- `fix:` → patch bump (e.g. 1.2.1 → 1.2.2)
- `feat:` → minor bump (e.g. 1.2.1 → 1.3.0)
- `feat!:` or `BREAKING CHANGE` → major bump (e.g. 1.2.1 → 2.0.0)

**Important**: When merging to main, ensure the last commit message is NOT `chore(release):` — otherwise the CI will skip the release.

### Unit tests

Tests run without Home Assistant installed: `tests/ha_stubs.py` stubs the HA modules and `tests/fake_cloud.py` fakes the Alibaba account (device list, TSL shadows, a log of set commands).

```bash
pytest -v                                    # as in CI
python3 -m unittest discover -s tests -t .  # without pytest
```

### Deploy to Home Assistant (dev/test)
```bash
# Set up SSH password file
python3 -c "f=open('/tmp/.sshpw','w'); f.write('YOUR_PASSWORD'); f.close()"

# Sync files to HA
sshpass -f /tmp/.sshpw rsync -av -e "ssh -o PreferredAuthentications=password -o StrictHostKeyChecking=no" \
  custom_components/aigostar/ USER@HA_IP:/config/custom_components/aigostar/

# Restart HA via API
curl -s -X POST -H "Authorization: Bearer YOUR_TOKEN" \
  http://HA_IP:8123/api/services/homeassistant/restart
```

### Testing commands via HA API
```bash
# Turn on with brightness and color temp
curl -X POST -H "Authorization: Bearer TOKEN" -H "Content-Type: application/json" \
  -d '{"entity_id": "light.ENTITY", "brightness": 128, "color_temp_kelvin": 3500}' \
  http://HA_IP:8123/api/services/light/turn_on

# Call sync service
curl -X POST -H "Authorization: Bearer TOKEN" -H "Content-Type: application/json" \
  -d '{}' http://HA_IP:8123/api/services/aigostar/sync_devices
```

## Language

- Code, comments, docstrings, log messages: **English**
- User communicates in **Italian** — respond in Italian
- All code, comments, docstrings, log messages, and CLI output must be in **English**
- UI translations exist in English (`strings.json` is canonical, mirrored by `translations/en.json`), Italian, French, Spanish and German. `tests/test_config_flow.py` checks that `strings.json` and every file in `translations/` have exactly the English keys and placeholders, so a new UI string must be added to all of them
