#include "xboom_ffi.h"

#include "xboom/atlas.hpp"
#include "xboom/classify.hpp"
#include "xboom/frame.hpp"
#include "xboom/platform/linux/rfcomm.hpp"
#include "xboom/runner.hpp"
#include "xboom/session.hpp"
#include "xboom/transport.hpp"
#include "xboom/types.hpp"

#include <algorithm>
#include <atomic>
#include <chrono>
#include <cstddef>
#include <cstdint>
#include <cstring>
#include <deque>
#include <map>
#include <memory>
#include <mutex>
#include <optional>
#include <stdexcept>
#include <string>
#include <string_view>
#include <utility>
#include <vector>

namespace {

using xboom::Byte;
using xboom::ByteSpan;
using xboom::Frame;
using xboom::IoResult;
using xboom::IoStatus;
using xboom::MutableByteSpan;

constexpr std::size_t kMaxQueuedEvents = 8192;
constexpr auto kDefaultConnectTimeout = std::chrono::milliseconds{8000};
constexpr auto kDefaultProbeTimeout = std::chrono::milliseconds{1500};

void copy_text_to(char* destination, std::size_t capacity,
                  std::string_view source) noexcept {
  if (destination == nullptr || capacity == 0) {
    return;
  }
  const std::size_t count = std::min(source.size(), capacity - 1);
  if (count != 0) {
    std::memcpy(destination, source.data(), count);
  }
  destination[count] = '\0';
}

template <std::size_t N>
void copy_text(char (&destination)[N], std::string_view source) noexcept {
  copy_text_to(destination, N, source);
}

void set_error(xb_error* error, int32_t code, std::string_view message,
               int system_error = 0) noexcept {
  if (error == nullptr) {
    return;
  }
  error->code = code;
  error->system_error = system_error;
  copy_text(error->message, message);
}

void clear_error(xb_error* error) noexcept {
  if (error == nullptr) {
    return;
  }
  error->code = 0;
  error->system_error = 0;
  error->message[0] = '\0';
}

xb_event make_event_base(int32_t kind, int32_t direction) noexcept {
  xb_event event{};
  event.struct_size = sizeof(xb_event);
  event.kind = kind;
  event.direction = direction;
  return event;
}

void fill_frame_event(xb_event& event, const Frame& frame,
                      xboom::Direction direction) {
  event = make_event_base(XB_EVENT_FRAME, direction == xboom::Direction::Inbound
                                              ? XB_INBOUND
                                              : XB_OUTBOUND);
  event.model = frame.model;
  event.cmd = frame.cmd;
  event.checksum_ok = frame.checksum_ok ? 1 : 0;

  const std::size_t payload_size =
      std::min(frame.payload.size(), std::size_t{XB_MAX_PAYLOAD});
  event.payload_len = static_cast<uint16_t>(payload_size);
  if (payload_size != 0) {
    std::memcpy(event.payload, frame.payload.data(), payload_size);
  }

  const std::size_t raw_size =
      std::min(frame.raw.size(), std::size_t{XB_MAX_FRAME});
  event.raw_len = static_cast<uint16_t>(raw_size);
  if (raw_size != 0) {
    std::memcpy(event.raw, frame.raw.data(), raw_size);
  }

  const xboom::FrameClassification info = xboom::classify(frame, direction);
  event.frame_kind = static_cast<int32_t>(info.kind);
  if (info.subtype.has_value()) {
    event.has_subtype = 1;
    event.subtype = static_cast<int32_t>(*info.subtype);
  }
  copy_text(event.label, info.label);
}

void fill_block(xb_block& block, const std::optional<std::vector<Byte>>& value,
                int32_t& has_value) noexcept {
  if (!value.has_value()) {
    return;
  }
  has_value = 1;
  const std::size_t count =
      std::min(value->size(), std::size_t{XB_MAX_PAYLOAD});
  block.len = static_cast<uint16_t>(count);
  if (count != 0) {
    std::memcpy(block.data, value->data(), count);
  }
}

int32_t fill_map(xb_map_entry* entries, int32_t& truncated,
                 const std::map<Byte, std::vector<Byte>>& value) noexcept {
  int32_t count = 0;
  truncated = 0;
  for (const auto& entry : value) {
    if (count >= static_cast<int32_t>(XB_MAX_MAP_ENTRIES)) {
      truncated = 1;
      break;
    }
    xb_map_entry& destination = entries[count];
    destination.key = entry.first;
    const std::size_t bytes =
        std::min(entry.second.size(), std::size_t{XB_MAX_PAYLOAD});
    destination.len = static_cast<uint16_t>(bytes);
    if (bytes != 0) {
      std::memcpy(destination.data, entry.second.data(), bytes);
    }
    ++count;
  }
  return count;
}

void fill_command_info(const xboom::CommandInfo& source,
                       xb_command_info* destination) {
  if (destination == nullptr) {
    return;
  }
  std::memset(destination, 0, sizeof(*destination));
  destination->cmd = source.cmd;
  destination->major_policy =
      source.major_policy == xboom::MajorPolicy::Fixed ? 1 : 0;
  destination->fixed_major = source.fixed_major;
  destination->evidence = source.evidence == xboom::Evidence::Observed ? 1 : 0;
  copy_text(destination->name, source.name);
  copy_text(destination->payload, source.payload);
  copy_text(destination->feature, source.feature);
  copy_text(destination->source, source.source);
  copy_text(destination->note, source.note);
}

void fill_inbound_info(const xboom::InboundInfo& source,
                       xb_inbound_info* destination) {
  if (destination == nullptr) {
    return;
  }
  std::memset(destination, 0, sizeof(*destination));
  destination->cmd = source.cmd;
  copy_text(destination->name, source.name);
  copy_text(destination->note, source.note);
}

const char* static_name(std::string_view value) {
  // The core returns string literals, but string_view does not promise a
  // terminator. Copying into a thread-local string keeps the C contract.
  thread_local std::string buffer;
  buffer.assign(value.data(), value.size());
  return buffer.c_str();
}

} // namespace

namespace xboom::ffi {

class Client;

// Logging wrapper: every successful write is one framed send from the
// runner. Parsing here means keepalives and App Connect acks appear in the
// monitor without turning them into protocol decisions.
class LoggingTransport final : public xboom::ITransport {
public:
  LoggingTransport(std::unique_ptr<xboom::ITransport> inner, Client* client)
      : inner_(std::move(inner)), client_(client) {}

  IoResult send_all(ByteSpan data) override;
  IoResult receive_some(MutableByteSpan buffer,
                        std::chrono::milliseconds timeout) override {
    return inner_->receive_some(buffer, timeout);
  }
  void close() noexcept override {
    inner_->close();
  }
  bool is_open() const noexcept override {
    return inner_->is_open();
  }

private:
  std::unique_ptr<xboom::ITransport> inner_;
  Client* client_;
};

class Client {
public:
  Client() = default;
  ~Client() {
    disconnect();
  }

  Client(const Client&) = delete;
  Client& operator=(const Client&) = delete;

  int32_t connect(const char* address, int32_t channel, int32_t scan_all,
                  int32_t connect_timeout_ms, int32_t probe_timeout_ms,
                  uint8_t model, uint8_t volume_state, int32_t volume_max,
                  int32_t keepalive_ms, xb_error* error);
  void disconnect();
  int32_t connected() const;
  int32_t channel() const;
  void snapshot(xb_state* out) const;
  int32_t send_volume(int32_t level, xb_error* error);
  int32_t send_command(uint8_t cmd, const uint8_t* payload,
                       std::size_t payload_len, int32_t fixed_major,
                       xb_error* error);
  int32_t send_full_query(xb_error* error);
  int32_t poll_event(xb_event* out);
  uint64_t dropped_events() const;

  void push_tx_bytes(ByteSpan data) noexcept;
  void push_frame(const Frame& frame, xboom::Direction direction) noexcept;
  void push_closed() noexcept;
  void push_io_error(const IoResult& result) noexcept;

private:
  void push_event(const xb_event& event) noexcept;
  std::unique_ptr<xboom::SessionRunner> take_runner();

  mutable std::mutex lifecycle_;
  mutable std::mutex events_mutex_;
  std::deque<xb_event> events_;
  std::unique_ptr<xboom::SessionRunner> runner_;
  xboom::SessionConfig config_;
  int channel_ = 0;
  bool connected_ = false;
  std::atomic<bool> closed_{false};
  uint64_t dropped_ = 0;
};

} // namespace xboom::ffi

namespace xboom::ffi {

IoResult LoggingTransport::send_all(ByteSpan data) {
  const IoResult result = inner_->send_all(data);
  if (result.ok()) {
    client_->push_tx_bytes(data);
  }
  return result;
}

} // namespace xboom::ffi

namespace xboom::ffi {

void Client::push_event(const xb_event& event) noexcept {
  try {
    std::lock_guard<std::mutex> lock(events_mutex_);
    if (events_.size() >= kMaxQueuedEvents) {
      events_.pop_front();
      ++dropped_;
    }
    events_.push_back(event);
  } catch (...) {
    // A full queue or an allocation failure must not unwind a runner thread.
  }
}

void Client::push_frame(const Frame& frame,
                        xboom::Direction direction) noexcept {
  xb_event event;
  fill_frame_event(event, frame, direction);
  push_event(event);
}

void Client::push_tx_bytes(ByteSpan data) noexcept {
  try {
    const xboom::ParseResult parsed = xboom::parse_stream(data);
    if (parsed.frames.empty()) {
      xb_event event = make_event_base(XB_EVENT_FRAME, XB_OUTBOUND);
      const std::size_t raw_size =
          std::min(data.size(), std::size_t{XB_MAX_FRAME});
      event.raw_len = static_cast<uint16_t>(raw_size);
      if (raw_size != 0) {
        std::memcpy(event.raw, data.data(), raw_size);
      }
      copy_text(event.label, "unparsed tx");
      push_event(event);
      return;
    }
    for (const Frame& frame : parsed.frames) {
      push_frame(frame, xboom::Direction::Outbound);
    }
  } catch (...) {
    // Transport logging is diagnostic; never fail a send because of it.
  }
}

void Client::push_closed() noexcept {
  closed_.store(true);
  xb_event event = make_event_base(XB_EVENT_CLOSED, XB_INBOUND);
  copy_text(event.label, "link closed");
  push_event(event);
}

void Client::push_io_error(const IoResult& result) noexcept {
  if (result.status == IoStatus::Closed) {
    closed_.store(true);
  }
  xb_event event = make_event_base(XB_EVENT_ERROR, XB_INBOUND);
  event.io_status = static_cast<int32_t>(result.status);
  event.system_error = result.system_error;
  copy_text(event.label, "transport error");
  push_event(event);
}

std::unique_ptr<xboom::SessionRunner> Client::take_runner() {
  std::lock_guard<std::mutex> lock(lifecycle_);
  connected_ = false;
  closed_.store(true);
  channel_ = 0;
  return std::move(runner_);
}

void Client::disconnect() {
  std::unique_ptr<xboom::SessionRunner> runner = take_runner();
  if (runner) {
    runner->stop();
  }
}

int32_t Client::connect(const char* address, int32_t channel, int32_t scan_all,
                        int32_t connect_timeout_ms, int32_t probe_timeout_ms,
                        uint8_t model, uint8_t volume_state, int32_t volume_max,
                        int32_t keepalive_ms, xb_error* error) {
  clear_error(error);

  if (address == nullptr || *address == '\0') {
    set_error(error, XB_ERR_INVALID_ADDRESS, "address is empty");
    return XB_ERR_INVALID_ADDRESS;
  }
  if (channel < 0 || channel > 30) {
    set_error(error, XB_ERR_INVALID_ARGUMENT, "channel must be 0..30");
    return XB_ERR_INVALID_ARGUMENT;
  }
  if (volume_max < 0 || volume_max > 255) {
    set_error(error, XB_ERR_INVALID_ARGUMENT, "volume_max must be 0..255");
    return XB_ERR_INVALID_ARGUMENT;
  }

  const std::optional<xboom::BluetoothAddress> parsed =
      xboom::BluetoothAddress::parse(address);
  if (!parsed.has_value()) {
    set_error(error, XB_ERR_INVALID_ADDRESS, "expected AA:BB:CC:DD:EE:FF");
    return XB_ERR_INVALID_ADDRESS;
  }

  std::lock_guard<std::mutex> lock(lifecycle_);
  if (runner_) {
    set_error(error, XB_ERR_ALREADY_CONNECTED, "already connected");
    return XB_ERR_ALREADY_CONNECTED;
  }

  xboom::SessionConfig config;
  config.model = model != 0 ? model : xboom::kDefaultModel;
  config.volume_state =
      volume_state != 0 ? volume_state : xboom::kDefaultVolumeState;
  config.volume_max = volume_max > 0 ? volume_max : xboom::kDefaultVolumeMax;
  config.keepalive_interval =
      std::chrono::milliseconds{keepalive_ms > 0 ? keepalive_ms : 3000};

  xboom::platform::linux_os::ConnectOptions options;
  options.address = *parsed;
  if (channel > 0) {
    options.channel = channel;
  }
  options.scan_all = scan_all != 0;
  options.connect_timeout = std::chrono::milliseconds{
      connect_timeout_ms > 0
          ? connect_timeout_ms
          : static_cast<int32_t>(kDefaultConnectTimeout.count())};
  options.probe_timeout = std::chrono::milliseconds{
      probe_timeout_ms > 0
          ? probe_timeout_ms
          : static_cast<int32_t>(kDefaultProbeTimeout.count())};

  xboom::platform::linux_os::ConnectedSpeaker speaker;
  try {
    speaker = xboom::platform::linux_os::connect_speaker(options);
  } catch (const xboom::platform::linux_os::RfcommError& failure) {
    set_error(error, XB_ERR_CONNECT, failure.what(), failure.system_error());
    return XB_ERR_CONNECT;
  } catch (const std::exception& failure) {
    set_error(error, XB_ERR_CONNECT, failure.what());
    return XB_ERR_CONNECT;
  }

  auto logging =
      std::make_unique<LoggingTransport>(std::move(speaker.transport), this);

  xboom::RunnerCallbacks callbacks;
  callbacks.on_frame = [this](const Frame& frame) {
    push_frame(frame, xboom::Direction::Inbound);
  };
  callbacks.on_closed = [this] { push_closed(); };
  callbacks.on_error = [this](const IoResult& result) {
    push_io_error(result);
  };

  auto runner = std::make_unique<xboom::SessionRunner>(
      std::move(logging), config, std::move(callbacks));

  std::vector<Frame> automatic;
  if (!speaker.initial_bytes.empty()) {
    const xboom::IngestResult ingested = runner->session().ingest(
        ByteSpan(speaker.initial_bytes), xboom::Clock::now());
    for (const Frame& frame : ingested.frames) {
      push_frame(frame, xboom::Direction::Inbound);
    }
    automatic = ingested.automatic_outbound;
  }

  try {
    runner->start();
  } catch (const std::exception& failure) {
    set_error(error, XB_ERR_TRANSPORT, failure.what());
    return XB_ERR_TRANSPORT;
  }

  auto send_or_fail = [&](const Frame& frame) -> bool {
    const IoResult result = runner->send(frame);
    if (result.ok()) {
      return true;
    }
    runner->stop();
    set_error(error, XB_ERR_TRANSPORT, "transport send failed",
              result.system_error);
    return false;
  };

  for (const Frame& frame : automatic) {
    if (!send_or_fail(frame)) {
      return XB_ERR_TRANSPORT;
    }
  }
  for (const Frame& frame : runner->session().build_full_query()) {
    if (!send_or_fail(frame)) {
      return XB_ERR_TRANSPORT;
    }
  }

  config_ = config;
  channel_ = speaker.channel;
  closed_.store(false);
  connected_ = true;
  runner_ = std::move(runner);
  return XB_OK;
}

int32_t Client::connected() const {
  std::lock_guard<std::mutex> lock(lifecycle_);
  return (runner_ && !closed_.load()) ? 1 : 0;
}

int32_t Client::channel() const {
  std::lock_guard<std::mutex> lock(lifecycle_);
  return channel_;
}

void Client::snapshot(xb_state* out) const {
  if (out == nullptr) {
    return;
  }
  std::memset(out, 0, sizeof(*out));
  out->struct_size = sizeof(xb_state);

  std::lock_guard<std::mutex> lock(lifecycle_);

  const bool has_session = static_cast<bool>(runner_);
  const xboom::SessionState state =
      has_session ? runner_->snapshot() : xboom::SessionState{};

  out->model = has_session ? state.model : config_.model;
  out->volume_state = has_session ? state.volume_state : config_.volume_state;
  out->volume_max = has_session ? state.volume_max : config_.volume_max;

  if (state.peer_id.has_value()) {
    out->has_peer_id = 1;
    out->peer_id = *state.peer_id;
  }
  if (state.firmware.has_value()) {
    out->has_firmware = 1;
    out->firmware_major = state.firmware->first;
    out->firmware_minor = state.firmware->second;
  }
  if (state.last_volume.has_value()) {
    out->has_last_volume = 1;
    out->last_volume = *state.last_volume;
  }
  if (state.reported_volume.has_value()) {
    out->has_reported_volume = 1;
    out->reported_volume = *state.reported_volume;
  }
  if (state.eq_preset.has_value()) {
    out->has_eq_preset = 1;
    out->eq_preset = *state.eq_preset;
  }
  if (state.lighting_theme.has_value()) {
    out->has_lighting_theme = 1;
    out->lighting_theme = *state.lighting_theme;
  }
  if (state.lighting_mood.has_value()) {
    out->has_lighting_mood = 1;
    out->lighting_mood = *state.lighting_mood;
  }
  if (state.lighting_jellybean.has_value()) {
    out->has_jellybean = 1;
    out->jellybean_speed = state.lighting_jellybean->speed;
    out->jellybean_beat = state.lighting_jellybean->beat;
    out->jellybean_color = state.lighting_jellybean->color;
  }
  if (state.mood_supported.has_value()) {
    out->has_mood_supported = 1;
    out->mood_supported = *state.mood_supported ? 1 : 0;
  }

  out->rx_count = state.rx_count;
  out->tx_count = state.tx_count;

  fill_block(out->state_block, state.state_block, out->has_state_block);
  fill_block(out->eq_block, state.eq_block, out->has_eq_block);
  fill_block(out->dual_play_block, state.dual_play_block,
             out->has_dual_play_block);
  fill_block(out->lighting_supported, state.lighting_supported,
             out->has_lighting_supported);
  fill_block(out->mood_list, state.mood_list, out->has_mood_list);

  out->lighting_block_count =
      fill_map(out->lighting_blocks, out->lighting_blocks_truncated,
               state.lighting_blocks);
  out->lighting_color_count =
      fill_map(out->lighting_colors, out->lighting_colors_truncated,
               state.lighting_colors);
}

int32_t Client::send_volume(int32_t level, xb_error* error) {
  clear_error(error);
  std::lock_guard<std::mutex> lock(lifecycle_);
  if (!runner_ || closed_.load()) {
    set_error(error, XB_ERR_NOT_CONNECTED, "not connected");
    return XB_ERR_NOT_CONNECTED;
  }
  const Frame frame = runner_->session().build_volume(level);
  const IoResult result = runner_->send(frame);
  if (!result.ok()) {
    set_error(error, XB_ERR_TRANSPORT, "transport send failed",
              result.system_error);
    return XB_ERR_TRANSPORT;
  }
  return XB_OK;
}

int32_t Client::send_command(uint8_t cmd, const uint8_t* payload,
                             std::size_t payload_len, int32_t fixed_major,
                             xb_error* error) {
  clear_error(error);
  if (payload_len > XB_MAX_PAYLOAD) {
    set_error(error, XB_ERR_INVALID_ARGUMENT, "payload is longer than 255");
    return XB_ERR_INVALID_ARGUMENT;
  }
  if (payload == nullptr && payload_len != 0) {
    set_error(error, XB_ERR_INVALID_ARGUMENT, "payload pointer is null");
    return XB_ERR_INVALID_ARGUMENT;
  }
  if (fixed_major < -1 || fixed_major > 255) {
    set_error(error, XB_ERR_INVALID_ARGUMENT,
              "fixed_major must be -1 or 0..255");
    return XB_ERR_INVALID_ARGUMENT;
  }

  const ByteSpan payload_span(payload, payload_len);
  const xboom::Risk risk = xboom::risk_of(cmd, payload_span);
  if (risk.risky) {
    set_error(error, XB_ERR_RISKY_COMMAND, risk.reason);
    return XB_ERR_RISKY_COMMAND;
  }

  std::lock_guard<std::mutex> lock(lifecycle_);
  if (!runner_ || closed_.load()) {
    set_error(error, XB_ERR_NOT_CONNECTED, "not connected");
    return XB_ERR_NOT_CONNECTED;
  }

  const std::optional<Byte> major =
      fixed_major >= 0 ? std::optional<Byte>(static_cast<Byte>(fixed_major))
                       : std::nullopt;
  const Frame frame =
      runner_->session().build_command(cmd, payload_span, major);
  const IoResult result = runner_->send(frame);
  if (!result.ok()) {
    set_error(error, XB_ERR_TRANSPORT, "transport send failed",
              result.system_error);
    return XB_ERR_TRANSPORT;
  }
  return XB_OK;
}

int32_t Client::send_full_query(xb_error* error) {
  clear_error(error);
  std::lock_guard<std::mutex> lock(lifecycle_);
  if (!runner_ || closed_.load()) {
    set_error(error, XB_ERR_NOT_CONNECTED, "not connected");
    return XB_ERR_NOT_CONNECTED;
  }
  for (const Frame& frame : runner_->session().build_full_query()) {
    const IoResult result = runner_->send(frame);
    if (!result.ok()) {
      set_error(error, XB_ERR_TRANSPORT, "transport send failed",
                result.system_error);
      return XB_ERR_TRANSPORT;
    }
  }
  return XB_OK;
}

int32_t Client::poll_event(xb_event* out) {
  if (out == nullptr) {
    return 0;
  }
  std::lock_guard<std::mutex> lock(events_mutex_);
  if (events_.empty()) {
    return 0;
  }
  *out = events_.front();
  events_.pop_front();
  return 1;
}

uint64_t Client::dropped_events() const {
  std::lock_guard<std::mutex> lock(events_mutex_);
  return dropped_;
}

} // namespace xboom::ffi

struct xb_client {
  xboom::ffi::Client client;
};

extern "C" {

uint32_t xb_ffi_version(void) {
  return XB_FFI_VERSION;
}

size_t xb_sizeof_state(void) {
  return sizeof(xb_state);
}

size_t xb_sizeof_event(void) {
  return sizeof(xb_event);
}

size_t xb_sizeof_command_info(void) {
  return sizeof(xb_command_info);
}

size_t xb_sizeof_inbound_info(void) {
  return sizeof(xb_inbound_info);
}

size_t xb_sizeof_classification(void) {
  return sizeof(xb_classification);
}

int32_t xb_address_parse(const char* text, char* canonical, size_t capacity) {
  if (text == nullptr || canonical == nullptr || capacity == 0) {
    return 0;
  }
  const std::optional<xboom::BluetoothAddress> address =
      xboom::BluetoothAddress::parse(text);
  if (!address.has_value()) {
    return 0;
  }
  const std::string formatted = address->to_string();
  copy_text_to(canonical, capacity, formatted);
  return 1;
}

int32_t xb_frame_build(uint8_t model, uint8_t cmd, const uint8_t* payload,
                       size_t payload_len, uint8_t* out, size_t out_capacity,
                       size_t* out_len) {
  if (out == nullptr || out_len == nullptr) {
    return XB_ERR_INVALID_ARGUMENT;
  }
  if (payload == nullptr && payload_len != 0) {
    return XB_ERR_INVALID_ARGUMENT;
  }
  if (payload_len > XB_MAX_PAYLOAD) {
    return XB_ERR_INVALID_ARGUMENT;
  }
  try {
    const std::vector<Byte> frame =
        xboom::build_frame(model, cmd, ByteSpan(payload, payload_len));
    if (frame.size() > out_capacity) {
      return XB_ERR_INVALID_ARGUMENT;
    }
    if (!frame.empty()) {
      std::memcpy(out, frame.data(), frame.size());
    }
    *out_len = frame.size();
    return XB_OK;
  } catch (const std::exception&) {
    return XB_ERR_INTERNAL;
  }
}

int32_t xb_parse_frames(const uint8_t* data, size_t len, int32_t direction,
                        xb_event* out_events, size_t max_events,
                        size_t* out_count) {
  if (out_count != nullptr) {
    *out_count = 0;
  }
  if (data == nullptr || out_events == nullptr || out_count == nullptr) {
    return XB_ERR_INVALID_ARGUMENT;
  }
  if (direction != XB_OUTBOUND && direction != XB_INBOUND) {
    return XB_ERR_INVALID_ARGUMENT;
  }
  try {
    const xboom::ParseResult parsed = xboom::parse_stream(ByteSpan(data, len));
    const xboom::Direction dir = direction == XB_INBOUND
                                     ? xboom::Direction::Inbound
                                     : xboom::Direction::Outbound;
    std::size_t written = 0;
    for (const Frame& frame : parsed.frames) {
      if (written >= max_events) {
        break;
      }
      fill_frame_event(out_events[written], frame, dir);
      ++written;
    }
    *out_count = written;
    return XB_OK;
  } catch (const std::exception&) {
    return XB_ERR_INTERNAL;
  }
}

size_t xb_atlas_outbound_count(void) {
  return xboom::outbound_commands().size();
}

int32_t xb_atlas_outbound_row(size_t index, xb_command_info* out) {
  if (out == nullptr) {
    return 0;
  }
  const xboom::CommandRange rows = xboom::outbound_commands();
  if (index >= rows.size()) {
    return 0;
  }
  fill_command_info(rows.data[index], out);
  return 1;
}

int32_t xb_atlas_find_outbound(uint8_t cmd, int32_t fixed_major,
                               xb_command_info* out) {
  if (out == nullptr || fixed_major < -1 || fixed_major > 255) {
    return 0;
  }
  const std::optional<Byte> major =
      fixed_major >= 0 ? std::optional<Byte>(static_cast<Byte>(fixed_major))
                       : std::nullopt;
  const xboom::CommandInfo* row = xboom::find_outbound(cmd, major);
  if (row == nullptr) {
    return 0;
  }
  fill_command_info(*row, out);
  return 1;
}

size_t xb_atlas_inbound_count(void) {
  return xboom::inbound_commands().size();
}

int32_t xb_atlas_inbound_row(size_t index, xb_inbound_info* out) {
  if (out == nullptr) {
    return 0;
  }
  const xboom::InboundRange rows = xboom::inbound_commands();
  if (index >= rows.size()) {
    return 0;
  }
  fill_inbound_info(rows.data[index], out);
  return 1;
}

int32_t xb_atlas_find_inbound(uint8_t cmd, xb_inbound_info* out) {
  if (out == nullptr) {
    return 0;
  }
  const xboom::InboundInfo* row = xboom::find_inbound(cmd);
  if (row == nullptr) {
    return 0;
  }
  fill_inbound_info(*row, out);
  return 1;
}

int32_t xb_classify(const uint8_t* frame_bytes, size_t len, int32_t direction,
                    xb_classification* out) {
  if (out == nullptr || frame_bytes == nullptr) {
    return XB_ERR_INVALID_ARGUMENT;
  }
  if (direction != XB_OUTBOUND && direction != XB_INBOUND) {
    return XB_ERR_INVALID_ARGUMENT;
  }
  try {
    const xboom::ParseResult parsed =
        xboom::parse_stream(ByteSpan(frame_bytes, len));
    if (parsed.frames.empty()) {
      return XB_ERR_INVALID_ARGUMENT;
    }
    const Frame& frame = parsed.frames.front();
    const xboom::Direction dir = direction == XB_INBOUND
                                     ? xboom::Direction::Inbound
                                     : xboom::Direction::Outbound;
    const xboom::FrameClassification info = xboom::classify(frame, dir);
    std::memset(out, 0, sizeof(*out));
    out->struct_size = sizeof(*out);
    out->direction = direction;
    out->kind = static_cast<int32_t>(info.kind);
    if (info.subtype.has_value()) {
      out->has_subtype = 1;
      out->subtype = static_cast<int32_t>(*info.subtype);
    }
    copy_text(out->label, info.label);
    return XB_OK;
  } catch (const std::exception&) {
    return XB_ERR_INTERNAL;
  }
}

int32_t xb_risk(uint8_t cmd, const uint8_t* payload, size_t payload_len,
                char* reason, size_t reason_capacity) {
  if (payload == nullptr && payload_len != 0) {
    return 0;
  }
  if (payload_len > XB_MAX_PAYLOAD) {
    return 0;
  }
  const xboom::Risk risk = xboom::risk_of(cmd, ByteSpan(payload, payload_len));
  copy_text_to(reason, reason_capacity, risk.reason);
  return risk.risky ? 1 : 0;
}

const char* xb_lighting_theme_name(uint8_t value) {
  return static_name(
      xboom::to_string(static_cast<xboom::LightingTheme>(value)));
}

const char* xb_lighting_mood_name(uint8_t value) {
  return static_name(xboom::to_string(static_cast<xboom::LightingMood>(value)));
}

const char* xb_jellybean_color_name(uint8_t value) {
  return static_name(
      xboom::to_string(static_cast<xboom::JellybeanColor>(value)));
}

const char* xb_mystyle_color_name(uint8_t value) {
  return static_name(xboom::to_string(static_cast<xboom::MyStyleColor>(value)));
}

xb_client* xb_client_new(void) {
  try {
    return new xb_client();
  } catch (...) {
    return nullptr;
  }
}

void xb_client_free(xb_client* client) {
  delete client;
}

int32_t xb_client_connect(xb_client* client, const char* address,
                          int32_t channel, int32_t scan_all,
                          int32_t connect_timeout_ms, int32_t probe_timeout_ms,
                          uint8_t model, uint8_t volume_state,
                          int32_t volume_max, int32_t keepalive_ms,
                          xb_error* out_error) {
  if (client == nullptr) {
    set_error(out_error, XB_ERR_INVALID_ARGUMENT, "client is null");
    return XB_ERR_INVALID_ARGUMENT;
  }
  try {
    return client->client.connect(
        address, channel, scan_all, connect_timeout_ms, probe_timeout_ms, model,
        volume_state, volume_max, keepalive_ms, out_error);
  } catch (const std::exception& failure) {
    set_error(out_error, XB_ERR_INTERNAL, failure.what());
    return XB_ERR_INTERNAL;
  } catch (...) {
    set_error(out_error, XB_ERR_INTERNAL, "unknown error");
    return XB_ERR_INTERNAL;
  }
}

void xb_client_disconnect(xb_client* client) {
  if (client == nullptr) {
    return;
  }
  try {
    client->client.disconnect();
  } catch (...) {
    // Destructors and stop() are noexcept in practice; never throw across C.
  }
}

int32_t xb_client_connected(xb_client* client) {
  if (client == nullptr) {
    return 0;
  }
  return client->client.connected();
}

int32_t xb_client_channel(xb_client* client) {
  if (client == nullptr) {
    return 0;
  }
  return client->client.channel();
}

void xb_client_snapshot(xb_client* client, xb_state* out) {
  if (out == nullptr) {
    return;
  }
  if (client == nullptr) {
    std::memset(out, 0, sizeof(*out));
    out->struct_size = sizeof(xb_state);
    return;
  }
  try {
    client->client.snapshot(out);
  } catch (...) {
    std::memset(out, 0, sizeof(*out));
    out->struct_size = sizeof(xb_state);
  }
}

int32_t xb_client_send_volume(xb_client* client, int32_t level,
                              xb_error* out_error) {
  if (client == nullptr) {
    set_error(out_error, XB_ERR_INVALID_ARGUMENT, "client is null");
    return XB_ERR_INVALID_ARGUMENT;
  }
  try {
    return client->client.send_volume(level, out_error);
  } catch (const std::exception& failure) {
    set_error(out_error, XB_ERR_INTERNAL, failure.what());
    return XB_ERR_INTERNAL;
  } catch (...) {
    set_error(out_error, XB_ERR_INTERNAL, "unknown error");
    return XB_ERR_INTERNAL;
  }
}

int32_t xb_client_send_command(xb_client* client, uint8_t cmd,
                               const uint8_t* payload, size_t payload_len,
                               int32_t fixed_major, xb_error* out_error) {
  if (client == nullptr) {
    set_error(out_error, XB_ERR_INVALID_ARGUMENT, "client is null");
    return XB_ERR_INVALID_ARGUMENT;
  }
  try {
    return client->client.send_command(cmd, payload, payload_len, fixed_major,
                                       out_error);
  } catch (const std::exception& failure) {
    set_error(out_error, XB_ERR_INTERNAL, failure.what());
    return XB_ERR_INTERNAL;
  } catch (...) {
    set_error(out_error, XB_ERR_INTERNAL, "unknown error");
    return XB_ERR_INTERNAL;
  }
}

int32_t xb_client_send_full_query(xb_client* client, xb_error* out_error) {
  if (client == nullptr) {
    set_error(out_error, XB_ERR_INVALID_ARGUMENT, "client is null");
    return XB_ERR_INVALID_ARGUMENT;
  }
  try {
    return client->client.send_full_query(out_error);
  } catch (const std::exception& failure) {
    set_error(out_error, XB_ERR_INTERNAL, failure.what());
    return XB_ERR_INTERNAL;
  } catch (...) {
    set_error(out_error, XB_ERR_INTERNAL, "unknown error");
    return XB_ERR_INTERNAL;
  }
}

int32_t xb_client_poll_event(xb_client* client, xb_event* out_event) {
  if (client == nullptr || out_event == nullptr) {
    return 0;
  }
  return client->client.poll_event(out_event);
}

uint64_t xb_client_dropped_events(xb_client* client) {
  if (client == nullptr) {
    return 0;
  }
  return client->client.dropped_events();
}

} // extern "C"
