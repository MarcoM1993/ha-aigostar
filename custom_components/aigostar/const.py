"""Constants for the Aigostar integration."""

DOMAIN = "aigostar"

# API credentials extracted from the AigoSmart Android APK (public, not user secrets)
APP_KEY    = "28770785"
APP_SECRET = "41fd4a1eb18fa7ace5e2abbbe3867f93"

# Config entry keys. Passwords are used only during login/reauth flows and are
# never persisted in ConfigEntry.data (v6+ uses refreshToken + UI reauth).
CONF_EMAIL       = "email"
CONF_PASSWORD    = "password"
CONF_DEVICE_ID   = "device_id"
CONF_SESSION     = "session"

# Legacy single-account unique_id used before v6 multi-account migration
LEGACY_UNIQUE_ID = "aigostar_account"

# Set by AigostarCloud.login, not a cloud field: the session's gateway is the
# eu-central-1 fallback because region discovery failed.
SESSION_REGION_FALLBACK = "regionFallback"

# Transient marker set by the config flow on a newly created session and
# cleared once the first coordinator refresh succeeds.
SESSION_FROM_CONFIG_FLOW = "fromConfigFlow"

# Session fields kept in the config entry, named as the cloud names them.
# apiBaseUrl is the IoT gateway the session was created on: the session exists
# only there (error 26101). A session stored without it was created on
# eu-central-1, the API client's default gateway.
STORED_SESSION_KEYS = (
    "iotToken", "refreshToken", "identityId", "iotTokenExpire", "apiBaseUrl",
    SESSION_REGION_FALLBACK,
)
# Kept with them, not a cloud field: when the iotToken was obtained (Unix time)
SESSION_ISSUED_AT = "issuedAt"

# TSL properties for Aigostar TG7100C (captured via /thing/tsl/get)
PROP_SWITCH     = "LightSwitch"       # bool  0=off 1=on
PROP_BRIGHTNESS = "Brightness"        # int   1-100 (percentage)
PROP_COLOR_TEMP = "ColorTemperature"  # int   0-100 (0=warm 2700K, 100=cool 6500K)
PROP_LIGHT_MODE = "LightMode"         # enum  0=white 1=color(RGB)
PROP_HSV_COLOR  = "HSVColor"          # struct {Hue:0-360, Saturation:0-100, Value:1-100}
PROP_LIGHT_TYPE = "LightType"         # enum  0=C 1=CW 2=RGB 3=RGBC 4=RGBCW (what the bulb is)

# The same roles in lower camelCase, used by Bluetooth Mesh lights behind the
# Smart Mesh Gw (netType NET_BT, e.g. the "Downlight RGB CCT" a1uh0UxUu3Z) and
# by some Wi-Fi bulbs (the "A60 RGB CCT" a1tgw5jbxTS). Same ranges as above.
PROP_SWITCH_LC     = "powerstate"        # bool  0=off 1=on
PROP_BRIGHTNESS_LC = "brightness"        # int   1-100 (the downlight declares step 25)
PROP_COLOR_TEMP_LC = "colorTemperature"  # int   0-100
NET_TYPE_BT        = "NET_BT"            # netType of a Bluetooth Mesh device

# Products that can do colour whatever they have reported so far.
COLOR_PRODUCT_KEYS = frozenset({"a1uh0UxUu3Z"})

# LightMode values
LIGHT_MODE_WHITE = 0
LIGHT_MODE_COLOR = 1

# LightType values, as named in the TSL.
LIGHT_TYPE_C     = 0
LIGHT_TYPE_CW    = 1
LIGHT_TYPE_RGB   = 2
LIGHT_TYPE_RGBC  = 3
LIGHT_TYPE_RGBCW = 4
LIGHT_TYPES = frozenset(
    {LIGHT_TYPE_C, LIGHT_TYPE_CW, LIGHT_TYPE_RGB, LIGHT_TYPE_RGBC, LIGHT_TYPE_RGBCW}
)
LIGHT_TYPES_WITH_COLOR = frozenset({LIGHT_TYPE_RGB, LIGHT_TYPE_RGBC, LIGHT_TYPE_RGBCW})

# HSVColor struct members and ranges (RGBCCT bulbs)
HSV_KEY_HUE        = "Hue"
HSV_KEY_SATURATION = "Saturation"
HSV_KEY_VALUE      = "Value"
AIGO_HUE_MAX = 360
AIGO_SAT_MAX = 100

# TSL properties for Aigostar smart kettles
PROP_KETTLE_HEATING   = "HeatingSwitch"       # bool  0/1 boil
PROP_KETTLE_TEMP      = "temperature"         # int   current water temperature (°C)
PROP_KETTLE_TARGET    = "Target_temperature"  # int   target temperature (°C)
PROP_KETTLE_KEEP_WARM = "heatpreservation"    # bool  0/1 keep warm
KETTLE_MIN_TEMP = 40
KETTLE_MAX_TEMP = 100

# TSL properties for Aigostar smart fans (productKey a1mZFNZz7pq, categoryKey "fan")
PROP_FAN_POWER     = "powerstate"              # bool  0=off 1=on
PROP_FAN_SPEED     = "windspeed"               # enum  1|2|3
PROP_FAN_MODE      = "mode"                    # enum  0=normal 1=natural 2=sleep
PROP_FAN_OSCILLATE = "angleAutoLROnOff"        # bool  left/right auto swing
PROP_FAN_TIMER     = "appointmentClosingTime"  # int   0-24 h auto-off
PROP_FAN_BUZZER    = "buzzerSwitch"            # bool  key beep
FAN_SPEEDS = [1, 2, 3]
FAN_PRESET_MODES = {0: "normal", 1: "natural", 2: "sleep"}
FAN_TIMER_MAX_HOURS = 24

# TSL properties for Aigostar air fryers (productKey a1MqVKrp9JA, categoryKey "Airfryer")
PROP_FRYER_POWER      = "K"  # enum  0=standby 1=setting 2=running
PROP_FRYER_PROGRAM    = "M"  # enum  1-11, see FRYER_PROGRAMS
PROP_FRYER_TEMP       = "W"  # int   80-200 °C, step 10
PROP_FRYER_TIME       = "T"  # int   1-60 min cook time
PROP_FRYER_FLIP_TIMER = "F"  # int   0-30 min flip reminder
PROP_FRYER_DELAY      = "Y"  # int   0-960 min delay start
PROP_FRYER_ERROR      = "E"  # enum  0=ok 225=NTC open 226=NTC short (read-only)
PROP_FRYER_FLIP_ALERT = "Z"  # bool  flip the food now (read-only)
PROP_FRYER_LID        = "G"  # bool  lid open alert
FRYER_POWER_STANDBY = 0
FRYER_POWER_SETTING = 1
FRYER_POWER_RUNNING = 2
FRYER_STATES = {
    FRYER_POWER_STANDBY: "standby",
    FRYER_POWER_SETTING: "setting",
    FRYER_POWER_RUNNING: "running",
}
FRYER_STATE_OTHER = "other"
FRYER_PROGRAMS = {
    1: "default",
    2: "cake",
    3: "fries",
    4: "shrimp",
    5: "chicken_leg",
    6: "steak",
    7: "pork_chop",
    8: "fish",
    9: "keep_warm",
    10: "preheat",
    11: "diy",
}
FRYER_ERRORS = {0: "ok", 225: "ntc_open", 226: "ntc_short"}
FRYER_ERROR_OTHER = "other"
FRYER_MIN_TEMP = 80
FRYER_MAX_TEMP = 200
FRYER_TEMP_STEP = 10
FRYER_MIN_TIME = 1
FRYER_MAX_TIME = 60
FRYER_MAX_FLIP_TIMER = 30
FRYER_MAX_DELAY = 960
FRYER_COOKING_SUFFIX = "cooking"

# Device types, decided per device by devices.resolve_device_type()
DEVICE_TYPE_LIGHT     = "light"
DEVICE_TYPE_KETTLE    = "kettle"
DEVICE_TYPE_FAN       = "fan"
DEVICE_TYPE_AIR_FRYER = "air_fryer"
DEVICE_TYPE_GATEWAY   = "gateway"

NODE_TYPE_GATEWAY = "GATEWAY"

# Fallback hints used only while a device has not reported its properties yet
CATEGORY_FAN       = "fan"
CATEGORY_AIR_FRYER = "airfryer"
KETTLE_NAME_HINTS  = ("kettle", "bouilloire")

# Kelvin <-> Aigostar percentage conversion
KELVIN_WARM = 2700   # ColorTemperature = 0
KELVIN_COOL = 6500   # ColorTemperature = 100

# HA brightness 1-255 <-> Aigostar 1-100
HA_BRIGHT_MAX   = 255
AIGO_BRIGHT_MIN = 1
AIGO_BRIGHT_MAX = 100

SCAN_INTERVAL_SECONDS = 30

# Grace period after a successful set command before trusting cloud shadow reads
COMMAND_SHADOW_GRACE_SECONDS = 4.0
FAN_COMMAND_GRACE_SECONDS = 12.0

# Alibaba Cloud IoT device status & error codes
DEVICE_STATUS_ONLINE     = 1
IOT_ERR_UNAUTHORIZED     = 401
IOT_ERR_DEVICE_OFFLINE   = 9201
IOT_ERR_REQUEST_REQUIRED = 20050
