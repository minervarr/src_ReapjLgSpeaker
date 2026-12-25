#ifndef XBOOM_C_API_H
#define XBOOM_C_API_H

/*
 * Portable C ABI of the xboom core.
 *
 * A small, versioned, app-facing surface that any front end can bind (Python
 * ctypes on Linux, JNI on Android, P/Invoke on Windows). It owns no protocol
 * logic: frames, atlas rows, classification, commands and session state come
 * from the C++ core. The facade adds:
 *
 *   - a fixed-layout snapshot and event record that FFIs can mirror;
 *   - a background SessionRunner started when a platform attaches a link;
 *   - a bounded event queue, so the reader never calls back into the host;
 *   - a send path that refuses firmware/factory-reset commands.
 *
 * Opening the byte link (RFCOMM, Android BluetoothSocket, Winsock) is the job
 * of each platform repository; they call xboom::capi::attach_link()
 * (xboom/c_api_link.hpp). This header has no operating-system dependency.
 *
 * All functions catch C++ exceptions. No exception crosses this boundary.
 * Strings in records are fixed arrays; no pointer stays valid after a call.
 */

#include <stddef.h>
#include <stdint.h>

#ifdef __cplusplus
extern "C" {
#endif

#define XB_FFI_VERSION 1u

#define XB_MAX_PAYLOAD 255u
#define XB_MAX_FRAME 261u
#define XB_MAX_LABEL 96u
#define XB_MAX_ERROR 256u
#define XB_MAX_MAP_ENTRIES 32u

/* Result codes returned by client operations. */
enum xb_error_code {
  XB_OK = 0,
  XB_ERR_INVALID_ARGUMENT = 1,
  XB_ERR_INVALID_ADDRESS = 2,
  XB_ERR_ALREADY_CONNECTED = 3,
  XB_ERR_NOT_CONNECTED = 4,
  XB_ERR_CONNECT = 5,
  XB_ERR_TRANSPORT = 6,
  XB_ERR_RISKY_COMMAND = 7,
  XB_ERR_INTERNAL = 8
};

/* Direction values for events and classification. */
enum xb_direction { XB_OUTBOUND = 0, XB_INBOUND = 1 };

/* Event kinds returned by xb_client_poll_event(). */
enum xb_event_kind {
  XB_EVENT_FRAME = 0,
  XB_EVENT_CLOSED = 1,
  XB_EVENT_ERROR = 2
};

typedef struct xb_error {
  int32_t code;
  int32_t system_error;
  char message[XB_MAX_ERROR];
} xb_error;

typedef struct xb_block {
  uint16_t len;
  uint8_t data[XB_MAX_PAYLOAD];
} xb_block;

typedef struct xb_map_entry {
  uint8_t key;
  uint16_t len;
  uint8_t data[XB_MAX_PAYLOAD];
} xb_map_entry;

/*
 * Snapshot of xboom::SessionState. Optional values use has_* flags; unknown
 * fields stay absent. Fixed arrays make this safe to copy across ctypes.
 */
typedef struct xb_state {
  uint32_t struct_size;

  uint8_t model;
  uint8_t volume_state;
  int32_t volume_max;

  int32_t has_peer_id;
  uint8_t peer_id;
  int32_t has_firmware;
  uint8_t firmware_major;
  uint8_t firmware_minor;

  int32_t has_last_volume;
  int32_t last_volume;
  int32_t has_reported_volume;
  int32_t reported_volume;

  int32_t has_eq_preset;
  uint8_t eq_preset;

  int32_t has_lighting_theme;
  uint8_t lighting_theme;
  int32_t has_lighting_mood;
  uint8_t lighting_mood;
  int32_t has_jellybean;
  uint8_t jellybean_speed;
  uint8_t jellybean_beat;
  uint8_t jellybean_color;
  int32_t has_mood_supported;
  int32_t mood_supported;

  uint64_t rx_count;
  uint64_t tx_count;

  int32_t has_state_block;
  xb_block state_block;
  int32_t has_eq_block;
  xb_block eq_block;
  int32_t has_dual_play_block;
  xb_block dual_play_block;
  int32_t has_lighting_supported;
  xb_block lighting_supported;
  int32_t has_mood_list;
  xb_block mood_list;

  int32_t lighting_block_count;
  int32_t lighting_blocks_truncated;
  xb_map_entry lighting_blocks[XB_MAX_MAP_ENTRIES];
  int32_t lighting_color_count;
  int32_t lighting_colors_truncated;
  xb_map_entry lighting_colors[XB_MAX_MAP_ENTRIES];
} xb_state;

/* A parsed frame, a link-closed notice, or a transport error. */
typedef struct xb_event {
  uint32_t struct_size;
  int32_t kind;      /* enum xb_event_kind */
  int32_t direction; /* enum xb_direction */
  uint8_t model;
  uint8_t cmd;
  uint8_t checksum_ok;
  int32_t frame_kind; /* xboom::FrameKind, for display/debug only */
  int32_t has_subtype;
  int32_t subtype;
  int32_t io_status; /* xboom::IoStatus for XB_EVENT_ERROR */
  int32_t system_error;
  uint16_t payload_len;
  uint8_t payload[XB_MAX_PAYLOAD];
  uint16_t raw_len;
  uint8_t raw[XB_MAX_FRAME];
  char label[XB_MAX_LABEL];
} xb_event;

typedef struct xb_command_info {
  uint8_t cmd;
  int32_t major_policy; /* 0 device, 1 fixed */
  uint8_t fixed_major;
  int32_t evidence; /* 0 static, 1 observed */
  char name[64];
  char payload[160];
  char feature[48];
  char source[160];
  char note[192];
} xb_command_info;

typedef struct xb_inbound_info {
  uint8_t cmd;
  char name[64];
  char note[192];
} xb_inbound_info;

typedef struct xb_classification {
  uint32_t struct_size;
  int32_t direction;
  int32_t kind; /* xboom::FrameKind */
  int32_t has_subtype;
  int32_t subtype;
  char label[XB_MAX_LABEL];
} xb_classification;

/* Opaque client. Create once, connect once, disconnect, free. */
typedef struct xb_client xb_client;

/* ---- ABI identity ----------------------------------------------------- */

uint32_t xb_ffi_version(void);
size_t xb_sizeof_state(void);
size_t xb_sizeof_event(void);
size_t xb_sizeof_command_info(void);
size_t xb_sizeof_inbound_info(void);
size_t xb_sizeof_classification(void);

/* ---- Pure helpers ----------------------------------------------------- */

/* Returns 1 and writes the canonical AA:BB:CC:DD:EE:FF form, or 0. */
int32_t xb_address_parse(const char* text, char* canonical, size_t capacity);

/* Builds one frame. Returns XB_OK or XB_ERR_INVALID_ARGUMENT. */
int32_t xb_frame_build(uint8_t model, uint8_t cmd, const uint8_t* payload,
                       size_t payload_len, uint8_t* out, size_t out_capacity,
                       size_t* out_len);

/*
 * Parses every complete frame in `data` into event records. `direction` is
 * XB_OUTBOUND or XB_INBOUND and is copied into each event. Returns XB_OK.
 */
int32_t xb_parse_frames(const uint8_t* data, size_t len, int32_t direction,
                        xb_event* out_events, size_t max_events,
                        size_t* out_count);

size_t xb_atlas_outbound_count(void);
int32_t xb_atlas_outbound_row(size_t index, xb_command_info* out);
int32_t xb_atlas_find_outbound(uint8_t cmd, int32_t fixed_major,
                               xb_command_info* out);
size_t xb_atlas_inbound_count(void);
int32_t xb_atlas_inbound_row(size_t index, xb_inbound_info* out);
int32_t xb_atlas_find_inbound(uint8_t cmd, xb_inbound_info* out);

/* Classifies the first complete frame in `frame_bytes`. Returns XB_OK. */
int32_t xb_classify(const uint8_t* frame_bytes, size_t len, int32_t direction,
                    xb_classification* out);

/* Returns 1 when the command is firmware/reset-risky, 0 otherwise. */
int32_t xb_risk(uint8_t cmd, const uint8_t* payload, size_t payload_len,
                char* reason, size_t reason_capacity);

/* Static names for atlas enums. Unknown values return "unknown". */
const char* xb_lighting_theme_name(uint8_t value);
const char* xb_lighting_mood_name(uint8_t value);
const char* xb_jellybean_color_name(uint8_t value);
const char* xb_mystyle_color_name(uint8_t value);

/* ---- Command builders ---------------------------------------------------- */

#define XB_MAX_ACTIONS 4u
#define XB_MAX_SETTING_OPTIONS 4u

typedef struct xb_action {
  uint8_t cmd;
  int32_t fixed_major; /* -1: use the learned device major */
  uint32_t payload_len;
  uint8_t payload[XB_MAX_PAYLOAD];
  char label[XB_MAX_LABEL];
} xb_action;

typedef struct xb_setting_option {
  int32_t value;
  char label[32];
} xb_setting_option;

enum xb_setting_kind { XB_SETTING_TOGGLE = 0, XB_SETTING_ENUM = 1, XB_SETTING_NUMBER = 2 };

typedef struct xb_setting_def {
  uint8_t cmd;
  int32_t kind;
  int32_t minimum;
  int32_t maximum;
  uint32_t option_count;
  char name[48];
  char group[32];
  char description[96];
  xb_setting_option options[XB_MAX_SETTING_OPTIONS];
} xb_setting_def;

size_t xb_sizeof_action(void);
size_t xb_sizeof_setting_def(void);

/*
 * Each builder fills up to `capacity` (>= XB_MAX_ACTIONS) actions, writes the
 * count to *out_count and returns XB_OK, or XB_ERR_INVALID_ARGUMENT when a
 * value does not fit one byte (the message goes to `error`, may be NULL).
 * beat: -1 omits the party beat frame, 0/1 appends it.
 */
int32_t xb_cmd_lighting_theme(int32_t theme, int32_t beat, xb_action* out,
                              size_t capacity, size_t* out_count,
                              xb_error* error);
int32_t xb_cmd_lighting_refresh(xb_action* out, size_t capacity,
                                size_t* out_count, xb_error* error);
int32_t xb_cmd_party_beat(int32_t enabled, xb_action* out, size_t capacity,
                          size_t* out_count, xb_error* error);
int32_t xb_cmd_jellybean(int32_t color, int32_t speed, int32_t beat,
                         xb_action* out, size_t capacity, size_t* out_count,
                         xb_error* error);
int32_t xb_cmd_eq_preset(int32_t preset, xb_action* out, size_t capacity,
                         size_t* out_count, xb_error* error);
int32_t xb_cmd_eq_status(xb_action* out, size_t capacity, size_t* out_count,
                         xb_error* error);
int32_t xb_cmd_eq_reset(xb_action* out, size_t capacity, size_t* out_count,
                        xb_error* error);
int32_t xb_cmd_sleep_timer(int32_t minutes, xb_action* out, size_t capacity,
                           size_t* out_count, xb_error* error);
int32_t xb_cmd_settings_toggle(int32_t cmd, int32_t enabled, xb_action* out,
                               size_t capacity, size_t* out_count,
                               xb_error* error);
int32_t xb_cmd_settings_enum(int32_t cmd, int32_t value, xb_action* out,
                             size_t capacity, size_t* out_count,
                             xb_error* error);
int32_t xb_cmd_settings_number(int32_t cmd, int32_t value, xb_action* out,
                               size_t capacity, size_t* out_count,
                               xb_error* error);

size_t xb_setting_count(void);
int32_t xb_setting_get(size_t index, xb_setting_def* out);

/* ---- Device classification ------------------------------------------------ */

typedef struct xb_device {
  char name[96];
  char alias[96];
  char icon[32];
  int32_t paired;
  int32_t trusted;
  int32_t connected;
  int32_t has_spp;
} xb_device;

size_t xb_sizeof_device(void);
/* 1 when the device name matches the original app's discovery filter. */
int32_t xb_device_is_target(const xb_device* device);
int32_t xb_device_is_lg(const xb_device* device);
/* Lower is better (0..8). */
int32_t xb_device_tier(const xb_device* device);
/* Higher is better; breaks ties inside a tier. */
int32_t xb_device_score(const xb_device* device);

/* ---- Client ----------------------------------------------------------- */

xb_client* xb_client_new(void);
void xb_client_free(xb_client* client);

void xb_client_disconnect(xb_client* client);
int32_t xb_client_connected(xb_client* client);
int32_t xb_client_channel(xb_client* client);

/* Safe to call while disconnected; fills defaults and has_* = 0. */
void xb_client_snapshot(xb_client* client, xb_state* out);

int32_t xb_client_send_volume(xb_client* client, int32_t level,
                              xb_error* out_error);

/*
 * fixed_major: -1 uses the learned device major, 0..255 selects a fixed
 * channel. Refuses commands for which xb_risk() is true.
 */
int32_t xb_client_send_command(xb_client* client, uint8_t cmd,
                               const uint8_t* payload, size_t payload_len,
                               int32_t fixed_major, xb_error* out_error);

int32_t xb_client_send_full_query(xb_client* client, xb_error* out_error);

/* Returns 1 and fills `out_event`, 0 when the queue is empty. */
int32_t xb_client_poll_event(xb_client* client, xb_event* out_event);
uint64_t xb_client_dropped_events(xb_client* client);

#ifdef __cplusplus
} /* extern "C" */
#endif

#endif /* XBOOM_C_API_H */
